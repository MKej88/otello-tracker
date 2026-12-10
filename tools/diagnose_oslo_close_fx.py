#!/usr/bin/env python3
"""Bounded read-only D1 diagnostics for the latest completed Oslo session."""
from __future__ import annotations

import argparse
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from oslo_calendar import closing_auction, is_oslo_bors_trading_day

BASE = "https://api.cloudflare.com/client/v4"
OSLO = ZoneInfo("Europe/Oslo")
ALLOWED = {
    "ok", "skipped", "missing", "error", "already_captured",
    "awaiting_closer_reference", "observation_not_near_oslo_close",
    "fx_disabled_or_not_approved", "upstream_error", "provider_error",
    "missing_sanity_reference", "deviation_from_official_rate",
    "recovered_from_stored_quote", "no_valid_stored_reference",
    "capture_exception", "reference_already_captured", "outside_reference_window",
    "not_b3_trading_day", "historical_reference_unavailable", "no_valid_historical_reference",
    "awaiting_reference_window", "feature_disabled", "license_not_approved",
    "observation_not_newer", "provider_unavailable_or_invalid",
}


def iso(dt):
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def latest_close(now):
    day = now.astimezone(OSLO).date()
    for _ in range(15):
        close = closing_auction(day)
        if is_oslo_bors_trading_day(day) and close <= now:
            return close
        day -= timedelta(days=1)
    raise ValueError("missing Oslo close")


def safe_time(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return iso(dt) if dt.tzinfo else None
    except ValueError:
        return None


def safe_attempt(row):
    try:
        value = json.loads(row["value"])
    except (KeyError, TypeError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    return {
        "checked_at": safe_time(row.get("updated_at")),
        "status": value.get("status") if value.get("status") in ALLOWED else None,
        "reason": value.get("reason") if value.get("reason") in ALLOWED else None,
        "observed_at": safe_time(value.get("observed_at")),
        "error_type": safe_error_type(value.get("error_type")),
    }


def safe_error_type(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", value) else None


def schedule_summary(result, expected):
    rows = result.get("schedules") if isinstance(result, dict) else None
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("invalid schedules")
    actual = set()
    for row in rows:
        cron = row.get("cron") if isinstance(row, dict) else None
        if not isinstance(cron, str) or not re.fullmatch(r"[A-Za-z0-9*?,/# -]{1,100}", cron):
            raise ValueError("invalid cron")
        actual.add(" ".join(cron.lower().split()))
    expected = {cron.lower() for cron in expected}
    return {"status": "ok" if actual == expected else "mismatch",
            "active": sorted(actual), "missing": sorted(expected-actual),
            "unexpected": sorted(actual-expected)}


def safe_job(row):
    return {
        "job_name": row.get("job_name") if row.get("job_name") in {
            "cloudflare_bemobi_oslo_reference", "cloudflare_after_oslo_close_refresh",
        } else None,
        "started_at": safe_time(row.get("started_at")),
        "finished_at": safe_time(row.get("finished_at")),
        "status": row.get("status") if row.get("status") in {
            "RUNNING", "SUCCESS", "PARTIAL", "FAILED", "SKIPPED",
        } else None,
        "result": safe_attempt({"value": row.get("metadata_json")}),
    }


def safe_post_close(row):
    try:
        value = json.loads(row["value"])
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    steps = value.get("steps")
    return {
        "checked_at": safe_time(value.get("checked_at")),
        "card_status": value.get("card_status") if value.get("card_status") in {
            "ready", "waiting_reference", "missing_reference", "waiting_quote", "error",
        } else None,
        "fx_ready": value.get("fx_ready") is True,
        "steps": {
            name: safe_attempt({"value": json.dumps(steps[name])})
            for name in ("bemobi_reference", "fx_reference", "bemobi_quote", "fx_quote")
            if isinstance(steps, dict) and isinstance(steps.get(name), dict)
        },
    }


def scheduled_history(token, account, worker, close):
    """Best-effort bounded GraphQL read; never log raw API errors or credentials."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", worker):
        raise ValueError("invalid worker name")
    # Variables keep identifiers and timestamps out of the query syntax.
    query = """query($account: string!, $worker: string!, $start: Time!, $end: Time!) {
      viewer { accounts(filter: {accountTag: $account}) {
        workersInvocationsScheduled(limit: 100, filter: {
          scriptName: $worker, datetime_geq: $start, datetime_leq: $end
        }) { cron datetime scheduledDatetime status }
      } }
    }"""
    payload = {"query": query, "variables": {
        "account": account, "worker": worker,
        "start": iso(close-timedelta(minutes=10)),
        "end": iso(min(close+timedelta(minutes=90), datetime.now(UTC))),
    }}
    req = Request(BASE + "/graphql", data=json.dumps(payload).encode(),
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urlopen(req, timeout=20) as response:
        body = response.read(262145)
    if len(body) > 262144:
        raise ValueError("GraphQL response too large")
    data = json.loads(body)
    if data.get("errors"):
        raise RuntimeError("GraphQL query unavailable")
    accounts = data["data"]["viewer"]["accounts"]
    if len(accounts) != 1:
        raise ValueError("account not uniquely resolved")
    rows = accounts[0]["workersInvocationsScheduled"]
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("invalid scheduled history")
    return {"status": "ok", "events": [
        {"cron": row["cron"] if isinstance(row.get("cron"), str)
         and re.fullmatch(r"[A-Za-z0-9*?,/# -]{1,100}", row["cron"]) else None,
         "invoked_at": safe_time(row.get("datetime")),
         "scheduled_at": safe_time(row.get("scheduledDatetime")),
         "outcome": safe_error_type(row.get("status"))}
        for row in rows if isinstance(row, dict)
    ]}


def diagnostic_close(now, session_date=None):
    if session_date is None:
        return latest_close(now)
    day = date.fromisoformat(session_date)
    if day.isoformat() != session_date or not is_oslo_bors_trading_day(day):
        raise ValueError("invalid trading date")
    close = closing_auction(day)
    if close > now or now - close > timedelta(days=31):
        raise ValueError("session outside bounded diagnostic history")
    return close


def main():
    parser = argparse.ArgumentParser(description="Read-only Oslo close diagnostics")
    parser.add_argument("--session-date", help="Completed Oslo trading date, maximum 31 days old")
    args = parser.parse_args()
    close = diagnostic_close(datetime.now(UTC), args.session_date)
    token = os.environ["CLOUDFLARE_API_TOKEN"]
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    name = os.environ["D1_DATABASE_NAME"]
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", account):
        raise ValueError("missing or invalid read-only configuration")

    def request(path, payload=None):
        req = Request(BASE + path, data=json.dumps(payload).encode() if payload else None,
                      headers={"Authorization": "Bearer " + token,
                               "Content-Type": "application/json"})
        with urlopen(req, timeout=20) as response:
            body = response.read(262145)
        if len(body) > 262144:
            raise ValueError("D1 response too large")
        data = json.loads(body)
        if not data.get("success"):
            raise RuntimeError("D1 request failed")
        return data["result"]

    prefix = f"/accounts/{account}/d1/database"
    databases = request(prefix + "?" + urlencode({"name": name, "per_page": 50}))
    ids = [row["uuid"] for row in databases if row.get("name") == name]
    if len(ids) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]+", ids[0]):
        raise ValueError("D1 database not uniquely resolved")

    def select(sql, params):
        result = request(prefix + "/" + ids[0] + "/query", {"sql": sql, "params": params})
        if len(result) != 1 or not result[0].get("success"):
            raise RuntimeError("D1 select failed")
        return result[0]["results"]

    # Read-only Workers schedule API; D1 diagnostics continue if permission is missing.
    schedules = {"status": "unavailable"}
    try:
        worker = os.environ.get("CLOUDFLARE_WORKER_NAME", "otello-tracker")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", worker):
            raise ValueError("invalid worker name")
        config_path = Path(__file__).resolve().parents[1] / "cloudflare" / "wrangler.jsonc"
        expected = json.loads(config_path.read_text(encoding="utf-8"))["triggers"]["crons"]
        schedules = schedule_summary(
            request(f"/accounts/{account}/workers/scripts/{worker}/schedules"), expected,
        )
    except Exception as exc:
        schedules["error_type"] = type(exc).__name__

    day = close.astimezone(OSLO).date().isoformat()
    try:
        history = scheduled_history(token, account, worker, close)
    except Exception as exc:
        history = {"status": "unavailable", "error_type": type(exc).__name__}
    quotes = select(
        """SELECT fr.observed_at FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
           WHERE s.code='EXCHANGERATE_DEV' AND fr.base_currency='BRL'
             AND fr.quote_currency='NOK'
             AND julianday(fr.observed_at) BETWEEN julianday(?) AND julianday(?)
           ORDER BY julianday(fr.observed_at) LIMIT 100""",
        [iso(close-timedelta(minutes=10)), iso(close+timedelta(minutes=60))],
    )
    attempts = select(
        """SELECT key,value,updated_at FROM runtime_state
           WHERE key LIKE ? OR (key='brlnok_oslo_capture_last_result'
             AND julianday(updated_at) BETWEEN julianday(?) AND julianday(?))
           ORDER BY updated_at LIMIT 30""",
        ["brlnok_oslo_capture_attempt:" + day + ":%", iso(close), iso(close+timedelta(hours=1))],
    )
    ref = select("SELECT value,updated_at FROM runtime_state WHERE key=?",
                 ["brlnok_oslo_reference_v1:" + day])
    bemobi_ref = select("SELECT value,updated_at FROM runtime_state WHERE key=?",
                        ["bemobi_oslo_reference_v1:" + day])
    post_close = select("SELECT value,updated_at FROM runtime_state WHERE key=?",
                        ["bemobi_oslo_post_close_status_v1:" + day])
    jobs = select(
        """SELECT job_name,started_at,finished_at,status,metadata_json FROM job_runs
           WHERE job_name IN ('cloudflare_bemobi_oslo_reference','cloudflare_after_oslo_close_refresh')
             AND julianday(started_at) BETWEEN julianday(?) AND julianday(?)
           ORDER BY julianday(started_at) LIMIT 50""",
        [iso(close), iso(close+timedelta(hours=2))],
    )
    print(json.dumps({
        "oslo_close": iso(close),
        "worker_schedules": schedules,
        "worker_scheduled_history": history,
        "bemobi_reference_exists": bool(bemobi_ref),
        "bemobi_reference": safe_attempt(bemobi_ref[0]) if bemobi_ref else None,
        "post_close_refresh": safe_post_close(post_close[0]) if post_close else None,
        "reference_jobs": [safe_job(row) for row in jobs],
        "reference_exists": bool(ref),
        "stored_observations": [safe_time(row.get("observed_at")) for row in quotes],
        "capture_attempts": [safe_attempt(row) for row in attempts],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Never log provider bodies, secrets or authenticated request URLs.
        print("D1-diagnose feilet: " + type(exc).__name__)
        raise SystemExit(1)
