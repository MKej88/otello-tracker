"""Independently collected, bounded official BCB observations. Never mark them as direct Worker fetches."""
from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from typing import Any

STATE_KEY = "brazil_official_bcb_mirror_v1"
SOURCE = "BCB_GITHUB_MIRROR"
MAX_AGE = timedelta(hours=36)
MAX_BYTES = 96 * 1024
SERIES = {"selic":432, "ipca_12m":13522, "ibc_br":24364, "ibc_services":29606}
FOCUS_KEYS = ("selic", "ipca", "gdp", "usd_brl")


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Missing timezone")
    return result


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def valid_metric(key, metric, day):
    try:
        series = metric["series"]
        dates = [date.fromisoformat(row["date"]) for row in series]
        return (metric["key"] == key and metric["source"] == "Banco Central do Brasil / SGS"
                and metric["source_url"].startswith(f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{SERIES[key]}/dados?")
                and 2 <= len(series) <= 18 and dates == sorted(set(dates))
                and dates[-1].isoformat() == metric["date"] and dates[-1] <= day
                and all(finite(row["value"]) for row in series)
                and finite(metric["value"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def valid_focus(payload, day, year):
    try:
        meta = payload["focus_meta"]
        ref = date.fromisoformat(meta["ref_date"])
        values = payload["values"]
        return (payload["ready"] is True and meta["current_year"] == year
                and timedelta(0) <= day-ref <= timedelta(days=21)
                and all(finite(values[key][str(y)]["median"])
                        and values[key][str(y)]["survey_date"] == ref.isoformat()
                        for key in FOCUS_KEYS for y in (year, year+1)))
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def validate(payload, *, now, as_of_date):
    try:
        if not isinstance(payload, dict) or payload.get("schema") != 1:
            return None
        fetched = timestamp(payload["fetched_at"])
        collected_day = date.fromisoformat(payload["as_of_date"])
        target = date.fromisoformat(as_of_date)
        if not timedelta(0) <= now-fetched <= MAX_AGE:
            return None
        if not timedelta(0) <= target-collected_day <= timedelta(days=1) or collected_day.year != target.year:
            return None
        metrics = payload["metrics"]
        focus = payload["focus"]
        if set(metrics) != set(SERIES) or not all(valid_metric(k, metrics[k], collected_day) for k in SERIES):
            return None
        if not valid_focus(focus, collected_day, target.year):
            return None
        history = payload["history"]
        ref = date.fromisoformat(focus["focus_meta"]["ref_date"])
        expected = {(ref-timedelta(days=n)).isoformat() for n in (7,30)}
        if set(history) != expected or not all(valid_focus(v,date.fromisoformat(k),target.year) for k,v in history.items()):
            return None
        return payload
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return None


async def load(repository, *, as_of_date, now=None):
    try:
        row = await repository.first("SELECT value FROM runtime_state WHERE key = ?", (STATE_KEY,))
        raw = row["value"] if row else ""
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_BYTES:
            return None
        return validate(json.loads(raw), now=now or datetime.now(UTC), as_of_date=as_of_date)
    except Exception:
        return None


def apply_metrics(metrics, statuses, mirror):
    if not mirror:
        return
    for key, metric in mirror["metrics"].items():
        status = statuses.get(key, {})
        # Direct success wins. Compare observation date and acquisition time with the
        # existing last-good cache, so the alternate channel never regresses a metric.
        if status.get("live_ready", status.get("ready")):
            continue
        old = metrics.get(key, {})
        if str(old.get("date") or "") > metric["date"]:
            continue
        try:
            if (old.get("date") == metric["date"] and old.get("last_success_at")
                    and timestamp(old["last_success_at"]) > timestamp(mirror["fetched_at"])):
                continue
        except (TypeError, ValueError, AttributeError):
            continue
        metrics[key] = {**metric, "fallback_cached": True, "last_success_at": mirror["fetched_at"],
                        "fallback_source": SOURCE}
        statuses[key] = {**status, "ready": True, "live_ready": False, "fallback": True,
                         "fallback_source": SOURCE, "date": metric["date"],
                         "last_success_at": mirror["fetched_at"]}
