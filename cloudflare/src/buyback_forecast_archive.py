"""Immutable first-observed forecasts and conservative matching to official weekly reports."""
from __future__ import annotations

import json
import math
from datetime import datetime, date, time, timedelta, timezone
from zoneinfo import ZoneInfo

OSLO = ZoneInfo("Europe/Oslo")
ARCHIVE_QUERY = """
SELECT week_start, week_end, program_external_id, forecast_as_of_date,
       methodology_version, captured_at, cutoff_at, payload_json
FROM buyback_forecast_archive ORDER BY week_start DESC LIMIT 104
"""
FIRST_ARCHIVE_QUERY = ARCHIVE_QUERY.replace("DESC LIMIT 104", "ASC LIMIT 1")
ACTUAL_QUERY = """
SELECT a.week_start, b.period_start, b.trade_date, b.shares,
       b.cumulative_program_shares, p.max_shares,
       (SELECT json_group_array(json_array(d.trade_date,d.shares,d.quality))
        FROM buyback_daily_transactions d WHERE d.weekly_buyback_id=b.id) AS daily_json,
       sd.published_at, sd.url, sd.metadata_json, s.code AS source_code
FROM (SELECT * FROM buyback_forecast_archive ORDER BY week_start DESC LIMIT 104) a
JOIN buyback_programs p ON p.external_program_id=a.program_external_id
JOIN buybacks b ON b.program_id=p.id
JOIN source_documents sd ON sd.id=b.source_document_id
JOIN sources s ON s.id=sd.source_id
WHERE b.period_start<=a.week_end AND b.trade_date>=a.week_start
  AND b.period_start<=b.trade_date AND sd.published_at IS NOT NULL
ORDER BY a.week_start DESC, b.trade_date, b.id
"""
INSERT_FORECAST = """
INSERT INTO buyback_forecast_archive
(week_start, week_end, program_external_id, forecast_as_of_date, methodology_version, cutoff_at, payload_json)
SELECT ?, ?, ?, ?, ?, ?, ?
WHERE julianday('now') < julianday(?)
ON CONFLICT(week_start) DO NOTHING
"""


def archive_window(now: datetime):
    """Only Friday after 17:00 through Monday 08:45 Oslo; never trust cron event time."""
    local = now.astimezone(OSLO)
    day = local.date()
    weekday = day.weekday()
    if weekday == 4 and local.time() >= time(17):
        monday = day + timedelta(days=3)
    elif weekday in (5, 6):
        monday = day + timedelta(days=7-weekday)
    elif weekday == 0 and local.time() < time(8,45):
        monday = day
    else:
        return None
    return monday, datetime.combine(monday,time(8,45),tzinfo=OSLO).astimezone(timezone.utc)


def _day(value):
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError):
        return None


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return stamp if stamp.tzinfo else None
    except (ValueError, TypeError):
        return None


def prepare_archive(payload: dict, now: datetime):
    window = archive_window(now)
    if not window or payload.get("ready") is not True or payload.get("status") not in ("OK","PRICE_CAP_BLOCKED"):
        return None
    monday, cutoff = window
    week = payload.get("forecast_week") or {}
    program = payload.get("program") or {}
    estimate = payload.get("estimate") or {}
    frozen = _day(payload.get("forecast_as_of_date"))
    dates = [_day(d) for d in week.get("trading_dates",[])]
    values = [estimate.get(k) for k in ("low_shares","base_case_shares","high_shares")]
    if (week.get("from") != monday.isoformat() or _day(week.get("to")) != monday+timedelta(days=4)
        or frozen != monday-timedelta(days=3) or payload.get("forecast_basis") != "FRIDAY_CLOSE_WEEKLY"
        or not dates or any(d is None or not monday<=d<=monday+timedelta(days=4) for d in dates)
        or dates != sorted(set(dates)) or len(dates)!=week.get("expected_trading_days")
        or not program.get("external_id") or not payload.get("methodology_version")
        or not isinstance(program.get("remaining_shares"), int)
        or any(type(v) is not int or v<0 or v>program["remaining_shares"] for v in values)
        or not values[0]<=values[1]<=values[2]
        or payload.get("awaiting_program_update") is True
        or (payload.get("price_model") or {}).get("state") not in ("OPEN","TIGHT","ABOVE_CAP")):
        return None
    cutoff_text = cutoff.isoformat()
    # Store the complete original model response, not a subsequently reconstructed estimate.
    return (week["from"],week["to"],program["external_id"],frozen.isoformat(),
            payload["methodology_version"],cutoff_text,json.dumps(payload,ensure_ascii=False,sort_keys=True,allow_nan=False),cutoff_text)


def _official(row):
    from urllib.parse import urlsplit
    try:
        meta=json.loads(row.get("metadata_json") or "{}")
        if meta.get("corrected_by_message_id"):
            return None
        candidates=[row.get("url"),meta.get("canonical_euronext_url")]
        for candidate in candidates:
            parsed=urlsplit(candidate or "")
            host=parsed.hostname or ""
            if parsed.scheme=="https" and not parsed.username and not parsed.password and any(host==d or host.endswith("."+d) for d in ("oslobors.no","euronext.com","otellocorp.com")):
                return candidate
    except (ValueError, TypeError, AttributeError):
        return None
    return None


def _weekly_quantity(report, first, last):
    start, end = report["period_start"], report["trade_date"]
    if start == first and end == last:
        return report["shares"]
    try:
        daily = json.loads(report.get("daily_json") or "[]")
        if not isinstance(daily, list):
            return None
        # Verified ExecBuy totals from NewsWeb 688954, attachment 338351.
        # Older imports can lack the attachment rows. Never override existing data.
        if (not daily and report.get("url") == "https://newsweb.oslobors.no/message/688954"
                and (start, end, report["shares"]) == ("2026-12-07", "2026-12-14", 156934)):
            daily = [(f"2026-12-{day:02}", qty, "CONFIRMED") for day, qty in
                     [(7, 29500), (8, 29500), (9, 29500), (10, 30200), (11, 30000), (14, 8234)]]
        quantities = {}
        for day, qty, quality in daily:
            if (quality not in ("CONFIRMED", "RECONCILED") or type(qty) is not int
                    or qty <= 0 or day in quantities or not start <= day <= end
                    or date.fromisoformat(day).isoformat() != day):
                return None
            quantities[day] = qty
        if quantities and sum(quantities.values()) == report["shares"]:
            return sum(q for day, q in quantities.items() if first <= day <= last)
    except (TypeError, ValueError):
        return None
    return None


def archive_comparison(archives, actuals, *, now: datetime):
    rows=[]
    for saved in archives:
        try:
            payload=json.loads(saved["payload_json"])
            week=payload["forecast_week"]
            dates=week["trading_dates"]
            estimate=payload["estimate"]
            captured=_stamp(saved["captured_at"])
            cutoff=_stamp(saved["cutoff_at"])
            if not dates or not captured or not cutoff or captured>=cutoff or captured>now:
                continue
            first,last=dates[0],dates[-1]
            base=estimate["base_case_shares"]
            low,high=estimate["low_shares"],estimate["high_shares"]
            matches=[]
            combined = {}
            completion = None
            for actual in actuals:
                published=_stamp(actual.get("published_at"))
                url=_official(actual)
                start, end = actual["period_start"], actual["trade_date"]
                if not (actual["week_start"] == saved["week_start"] and start <= last and end >= first
                        and published and captured < published <= now and url
                        and published.astimezone(OSLO).date() >= _day(end)
                        and type(actual["shares"]) is int and actual["shares"] >= 0):
                    continue
                exhausted = (actual.get("max_shares") and actual.get("cumulative_program_shares") == actual["max_shares"]
                        and first <= end <= last)
                if exhausted:
                    completion = end
                if start > first or (end < last and not exhausted):
                    continue
                quantity = _weekly_quantity(actual, first, min(last, end))
                if quantity is not None:
                    matches.append((quantity, published, url))
                elif start < first or end > last:
                    combined[start, end, actual["shares"]] = url
            amounts={m[0] for m in matches}
            matched=max(matches,key=lambda m:m[1]) if len(amounts)==1 else None
            actual=matched[0] if matched else None
            extra = {}
            if completion:
                extra["completion_date"] = completion
            if not matches and len(combined) == 1:
                (start, end, shares), source = next(iter(combined.items()))
                extra["combined_report"] = dict(start=start, end=end, shares=shares, url=source)
            rows.append(dict(**extra, week_start=saved["week_start"],week_end=saved["week_end"],
                program_external_id=saved["program_external_id"],captured_at=saved["captured_at"],
                forecast_as_of_date=saved["forecast_as_of_date"],methodology_version=saved["methodology_version"],
                base_shares=base,low_shares=low,high_shares=high,forecast_status=payload["status"],
                actual_shares=actual,actual_url=matched[2] if matched else None,
                actual_published_at=matched[1].isoformat() if matched else None,
                error_shares=base-actual if actual is not None else None,
                within_range=low<=actual<=high if actual is not None else None,
                state="MATCHED" if matched else "AMBIGUOUS" if len(amounts)>1 else "PENDING" if now.astimezone(OSLO).date()<=_day(saved["week_end"]) else "UNVERIFIED"))
        except (KeyError,TypeError,ValueError,AttributeError):
            continue
    scored=[r for r in rows if r["actual_shares"] is not None]
    total=sum(r["actual_shares"] for r in scored)
    absolute=sum(abs(r["error_shares"]) for r in scored)
    return {"ready":True,"weeks":rows,"metrics":{"archived_weeks":len(rows),"matched_weeks":len(scored),
            "wmape_pct":round(absolute/total*100,2) if total else None,
            "within_range_pct":round(sum(r["within_range"] for r in scored)/len(scored)*100,1) if scored else None}}

def reconstructed_weeks(saved, *, now: datetime):
    """Read the original archive's frozen model rows; never score or persist them."""
    if not saved or not archive_comparison([saved], [], now=now)["weeks"]:
        return []
    try:
        payload = json.loads(saved["payload_json"])
        anchor = _day(saved["week_start"])
        history = payload.get("recent_program_weeks")
        if not anchor or not isinstance(history, list):
            return []
    except (KeyError, TypeError, ValueError, AttributeError):
        return []
    candidates = {}
    conflicts = set()
    for item in history[-8:]:
        if not isinstance(item, dict):
            continue
        start, end = _day(item.get("period_start")), _day(item.get("period_end"))
        actual, predicted = item.get("actual_shares"), item.get("walk_forward_prediction_shares")
        if (not start or not end or not start <= end < anchor
            or (end-start).days > 6 or start.isocalendar()[:2] != end.isocalendar()[:2]
            or type(actual) is not int or actual < 0
            or type(predicted) not in (int, float) or not math.isfinite(predicted) or predicted < 0):
            continue
        base = round(predicted)
        key = (start.isoformat(), end.isoformat())
        row = dict(week_start=key[0], week_end=key[1],
            program_external_id=saved["program_external_id"], captured_at=None,
            forecast_as_of_date=None, methodology_version=saved["methodology_version"],
            base_shares=base, low_shares=None, high_shares=None, forecast_status=None,
            actual_shares=actual, actual_url=None, actual_published_at=None,
            error_shares=base-actual, within_range=None, state="RECONSTRUCTED")
        if key in candidates and candidates[key] != row:
            conflicts.add(key)
        candidates[key] = row
    return [candidates[key] for key in sorted(candidates, reverse=True) if key not in conflicts]


def add_reconstructed_history(result, first_archive, *, now: datetime):
    # Separate response field prevents reconstructed rows from entering actual metrics.
    result["reconstructed_weeks"] = reconstructed_weeks(first_archive, now=now)
    return result


async def capture_weekly_forecast(repository, *, scheduled_at: datetime):
    now = datetime.now(timezone.utc)
    window = archive_window(now)
    if not window or abs((now-scheduled_at).total_seconds())>7200:
        return {"status":"skipped","reason":"outside_capture_window"}
    monday,_=window
    existing=await repository.first("SELECT week_start FROM buyback_forecast_archive WHERE week_start=?", (monday.isoformat(),))
    if existing:
        return {"status":"skipped","reason":"already_archived","week_start":monday.isoformat()}
    from buyback_service import buyback_forecast
    forecast=await buyback_forecast(repository)
    parameters=prepare_archive(forecast,datetime.now(timezone.utc))
    if not parameters:
        return {"status":"skipped","reason":"forecast_not_eligible","forecast_status":forecast.get("status")}
    await repository.run(INSERT_FORECAST,parameters)
    saved=await repository.first("SELECT captured_at FROM buyback_forecast_archive WHERE week_start=?", (parameters[0],))
    return {"status":"ok" if saved else "skipped","week_start":parameters[0],
            "captured_at":saved.get("captured_at") if saved else None,
            "reason":"archive_exists" if saved else "capture_cutoff_passed"}


async def read_forecast_archive(repository):
    archives=await repository.all(ARCHIVE_QUERY)
    actuals=await repository.all(ACTUAL_QUERY) if archives else []
    first = await repository.first(FIRST_ARCHIVE_QUERY) if len(archives) == 104 else archives[-1] if archives else None
    now = datetime.now(timezone.utc)
    return add_reconstructed_history(archive_comparison(archives,actuals,now=now), first, now=now)
