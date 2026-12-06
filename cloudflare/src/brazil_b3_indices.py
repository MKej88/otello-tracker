"""Optional B3 D-1 index history. Independent of NAV and Brazil macro readiness."""
from __future__ import annotations

import asyncio
import base64
import json
import math
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from bounded_response import read_response_bytes

BASE = "https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/"
CODES = ("IBOV", "SMLL")
STATE_KEY = "brazil_b3_index_history_v1"
MAX_BYTES = 128 * 1024
MAX_CACHE_BYTES = 128 * 1024
NUMBER = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+),[0-9]{2}")


def cutoff_date(now=None):
    return (now or datetime.now(UTC)).astimezone(ZoneInfo("America/Sao_Paulo")).date() - timedelta(days=1)


def source_url(code, year):
    if code not in CODES or type(year) is not int or not 2000 <= year <= 2100:
        raise ValueError("Invalid B3 index request")
    raw = json.dumps({"language": "pt-br", "index": code, "year": str(year)}, separators=(",", ":"))
    return BASE + base64.b64encode(raw.encode()).decode()


def parse_matrix(payload, year, cutoff):
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) != 31:
        raise ValueError("Invalid B3 matrix")
    days, points = set(), {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid B3 row")
        day = row.get("day")
        if type(day) is not int or not 1 <= day <= 31 or day in days:
            raise ValueError("Invalid B3 day")
        days.add(day)
        for month in range(1, 13):
            field = f"rateValue{month}"
            if field not in row:
                raise ValueError("Missing B3 field")
            value = row[field]
            if value in (None, ""):
                continue
            if not isinstance(value, str) or not NUMBER.fullmatch(value):
                raise ValueError("Invalid B3 number")
            level = Decimal(value.replace(".", "").replace(",", "."))
            if not level.is_finite() or level <= 0:
                raise ValueError("Invalid B3 level")
            stamp = date(year, month, day)
            if stamp > cutoff:
                if stamp == cutoff + timedelta(days=1):
                    continue  # Always D-1, even if today's level is already returned.
                raise ValueError("Future B3 observation")
            if stamp.weekday() >= 5:
                raise ValueError("Weekend B3 observation")
            numeric = float(level)
            if not math.isfinite(numeric):
                raise ValueError("Invalid numeric level")
            points[stamp.isoformat()] = numeric
    return dict(sorted(points.items()))


async def fetch_year(code, year, cutoff, *, fetcher=None):
    if fetcher is None:
        from workers import fetch as fetcher
    response = await asyncio.wait_for(fetcher(
        source_url(code, year),
        headers={"Accept": "application/json", "User-Agent": "OtelloTracker/1.0"},
        redirect="manual",
    ), timeout=15)
    if getattr(response, "status", None) != 200:
        raise ValueError("B3 HTTP failure")
    headers = getattr(response, "headers", None)
    mime = str(headers.get("content-type") or "").split(";", 1)[0].strip().lower() if headers is not None else ""
    if mime != "application/json":
        raise ValueError("B3 response is not JSON")
    raw = await asyncio.wait_for(read_response_bytes(response, max_bytes=MAX_BYTES, label="B3 index JSON"), timeout=15)
    return parse_matrix(json.loads(raw), year, cutoff)


def validate_snapshot(payload, cutoff):
    """Return actual matched dates; invalid/partial snapshots never replace last-good."""
    if not isinstance(payload, dict) or payload.get("schema") != 1 or payload.get("source") != "B3":
        raise ValueError("Invalid B3 snapshot")
    as_of = date.fromisoformat(payload["as_of_date"])
    stamp = datetime.fromisoformat(payload["fetched_at"])
    if stamp.tzinfo is None or as_of > cutoff or as_of < cutoff - timedelta(days=7):
        raise ValueError("Invalid B3 snapshot date")
    series = payload["series"]
    if not isinstance(series, dict) or set(series) != set(CODES):
        raise ValueError("Invalid B3 series")
    dates = {}
    for code in CODES:
        values = series[code]
        if not isinstance(values, dict) or not 450 <= len(values) <= 800:
            raise ValueError("Incomplete B3 history")
        dates[code] = set()
        for day, value in values.items():
            parsed = date.fromisoformat(day)
            if day != parsed.isoformat() or parsed > as_of or parsed.weekday() >= 5 or parsed.year < as_of.year - 2:
                raise ValueError("Invalid B3 date")
            if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
                raise ValueError("Invalid B3 level")
            dates[code].add(day)
        for year in (as_of.year - 2, as_of.year - 1):
            if sum(day.startswith(str(year) + "-") for day in dates[code]) < 180:
                raise ValueError("Incomplete B3 full year")
    common = sorted(dates["IBOV"] & dates["SMLL"])
    if dates["IBOV"] != dates["SMLL"] or len(common) < 450:
        raise ValueError("B3 index dates differ")
    if (as_of - date.fromisoformat(common[-1])).days > 7:
        raise ValueError("Stale B3 history")
    return common


async def collect_snapshot(*, now=None, fetcher=None):
    now = now or datetime.now(UTC)
    cutoff = cutoff_date(now)
    series = {}
    # Sequential bounded requests; this function is NOT called by the dashboard
    # or any production scheduler until runtime access has been qualified.
    for code in CODES:
        points = {}
        for year in range(cutoff.year - 2, cutoff.year + 1):
            points.update(await fetch_year(code, year, cutoff, fetcher=fetcher))
        series[code] = points
    snapshot = {"schema": 1, "source": "B3", "as_of_date": cutoff.isoformat(),
                "fetched_at": now.isoformat(), "series": series}
    validate_snapshot(snapshot, cutoff)
    return snapshot


async def load_snapshot(repository, *, now=None):
    now = now or datetime.now(UTC)
    try:
        row = await repository.first(
            "SELECT value FROM runtime_state WHERE key=? AND length(CAST(value AS BLOB))<=?",
            (STATE_KEY, MAX_CACHE_BYTES),
        )
        if not row:
            return None
        payload = json.loads(row["value"])
        if datetime.fromisoformat(payload["fetched_at"]) > now:
            return None
        validate_snapshot(payload, cutoff_date(now))
        return payload
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


async def save_snapshot(repository, payload, *, now=None):
    now = now or datetime.now(UTC)
    dates = validate_snapshot(payload, cutoff_date(now))
    if datetime.fromisoformat(payload["fetched_at"]) > now:
        raise ValueError("Future B3 fetch time")
    stored = {**payload, "last_trade_date": dates[-1]}
    raw = json.dumps(stored, separators=(",", ":"), allow_nan=False)
    if len(raw.encode()) > MAX_CACHE_BYTES:
        raise ValueError("B3 cache exceeds size limit")
    await repository.run(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
           WHERE julianday(excluded.updated_at) > julianday(runtime_state.updated_at)
             AND json_extract(excluded.value,'$.last_trade_date') >=
                 COALESCE(json_extract(runtime_state.value,'$.last_trade_date'),'')""",
        (STATE_KEY, raw, payload["fetched_at"]),
    )


def compare_returns(snapshot, bmob3, fx, start, end):
    """Exact endpoint dates only; BMOB3 price return vs B3 total-return indices."""
    if start >= end:
        raise ValueError("Invalid return period")

    def change(series):
        a, b = series.get(start), series.get(end)
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in (a, b)):
            return None
        return (b / a - 1) * 100

    result = {code: change(snapshot["series"][code]) for code in CODES}
    result["BMOB3"] = change(bmob3)
    result["BRL_NOK"] = change(fx)
    b, f = result["BMOB3"], result["BRL_NOK"]
    result["BMOB3_NOK"] = ((1 + b / 100) * (1 + f / 100) - 1) * 100 if b is not None and f is not None else None
    for code in CODES:
        result[f"BMOB3_minus_{code}_pp"] = b - result[code] if b is not None and result[code] is not None else None
    return result


def refresh_slot(now):
    # Reuse the existing half-hour cron, with a single later retry if needed.
    return now.minute == 0 and now.hour in (12, 16)


async def refresh_optional(repository, *, now=None, fetcher=None):
    now = now or datetime.now(UTC)
    if not refresh_slot(now):
        return {"status": "skipped"}
    try:
        previous = await load_snapshot(repository, now=now)
        if previous and previous["as_of_date"] == cutoff_date(now).isoformat():
            return {"status": "already_current", "last_trade_date": previous["last_trade_date"]}
        payload = await asyncio.wait_for(collect_snapshot(now=now, fetcher=fetcher), timeout=45)
        await save_snapshot(repository, payload, now=now)
        return {"status": "ok", "last_trade_date": max(payload["series"]["IBOV"])}
    except Exception:
        # Do not expose upstream exception bodies or change core refresh status.
        return {"status": "unavailable"}


def period_starts(dates):
    if not dates:
        return {}
    end = date.fromisoformat(dates[-1])
    starts = {f"{n}d": dates[-n-1] for n in (1, 5, 20) if len(dates) > n}
    year_start = date(end.year, 1, 1).isoformat()
    previous_year = [d for d in dates if d < year_start]
    if previous_year:
        starts["ytd"] = previous_year[-1]
    try:
        anniversary = end.replace(year=end.year - 1)
    except ValueError:
        anniversary = end.replace(year=end.year - 1, day=28)
    before = [d for d in dates if d <= anniversary.isoformat()]
    if before and (anniversary - date.fromisoformat(before[-1])).days <= 7:
        starts["1y"] = before[-1]
    return starts


def _price_map(rows, key):
    result = {}
    for row in rows:
        try:
            day = str(row["day"])
            value = float(row[key])
            if math.isfinite(value) and value > 0 and day not in result:
                result[day] = value
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return result


async def market_summary(repository, *, now=None):
    """Public read model: only bounded D1 reads, never upstream requests."""
    now = now or datetime.now(UTC)
    snapshot = await load_snapshot(repository, now=now)
    if snapshot is None:
        return {"ready": False, "reason": "missing_or_expired_index_history"}
    dates = validate_snapshot(snapshot, cutoff_date(now))
    end = dates[-1]
    starts = period_starts(dates)
    earliest = min(starts.values(), default=end)
    prices = await repository.all(
        """SELECT mp.trading_date AS day, mp.price
           FROM market_prices mp JOIN instruments i ON i.id=mp.instrument_id
           JOIN sources s ON s.id=mp.source_id
           WHERE i.symbol='BMOB3' AND s.code='B3' AND mp.price_type='CLOSE'
             AND mp.trading_date BETWEEN ? AND ?
           ORDER BY mp.trading_date, mp.observed_at DESC, mp.id DESC""", (earliest, end))
    rates = await repository.all(
        """SELECT substr(fr.observed_at,1,10) AS day, fr.rate
           FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
           WHERE fr.base_currency='BRL' AND fr.quote_currency='NOK'
             AND s.code IN ('NORGES_BANK','ECB')
             AND substr(fr.observed_at,1,10) BETWEEN ? AND ?
           ORDER BY day, CASE s.code WHEN 'NORGES_BANK' THEN 0 ELSE 1 END,
                    fr.observed_at DESC, fr.id DESC""", (earliest, end))
    bmob3, fx = _price_map(prices, "price"), _price_map(rates, "rate")
    return {
        "ready": True, "end_date": end, "fetched_at": snapshot["fetched_at"],
        "source": "B3", "as_of_date": snapshot["as_of_date"],
        "stale": snapshot["as_of_date"] != cutoff_date(now).isoformat(),
        "periods": {key: {"start_date": start, **compare_returns(snapshot, bmob3, fx, start, end)}
                    for key, start in starts.items()},
    }
