"""Read-only production acceptance for the optional Brazil market card."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

URL = "https://otellotracker.com/api/brazil/market"
PERIODS = ("1d", "5d", "20d", "ytd", "1y")
VALUES = ("BMOB3", "IBOV", "SMLL", "BRL_NOK", "BMOB3_NOK", "BMOB3_minus_IBOV_pp", "BMOB3_minus_SMLL_pp")


def strict_day(value):
    if not isinstance(value, str):
        raise ValueError("invalid date")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("invalid date")
    return parsed


def summarize(payload, now=None):
    now = now or datetime.now(UTC)
    cutoff = now.astimezone(ZoneInfo("America/Sao_Paulo")).date() - timedelta(days=1)
    if not isinstance(payload, dict) or type(payload.get("ready")) is not bool:
        raise ValueError("invalid response")
    if not payload["ready"]:
        return {"status": "PENDING", "reason": "validated market data unavailable"}
    if payload.get("source") != "B3" or type(payload.get("stale")) is not bool:
        raise ValueError("invalid source")
    end, as_of = strict_day(payload["end_date"]), strict_day(payload["as_of_date"])
    fetched = datetime.fromisoformat(payload["fetched_at"])
    if fetched.tzinfo is None or fetched > now or not end <= as_of <= cutoff or end.weekday() >= 5:
        raise ValueError("invalid dates")
    periods = payload.get("periods")
    if not isinstance(periods, dict) or not set(periods) <= set(PERIODS):
        raise ValueError("invalid periods")
    missing = {}
    for key in PERIODS:
        if key not in periods:
            missing[key] = list(VALUES)
            continue
        period = periods[key]
        start = strict_day(period["start_date"])
        if start >= end or start.weekday() >= 5:
            raise ValueError("invalid endpoints")
        for field in VALUES:
            if field not in period:
                raise ValueError("missing field")
            value = period[field]
            if value is not None and (type(value) not in (float, int) or not math.isfinite(value)):
                raise ValueError("invalid return")
        if period["IBOV"] is None or period["SMLL"] is None:
            raise ValueError("index return missing")
        b, fx = period["BMOB3"], period["BRL_NOK"]
        expected = None if b is None or fx is None else ((1+b/100)*(1+fx/100)-1)*100
        for field, value in (("BMOB3_NOK", expected),
                             ("BMOB3_minus_IBOV_pp", None if b is None else b-period["IBOV"]),
                             ("BMOB3_minus_SMLL_pp", None if b is None else b-period["SMLL"])):
            actual = period[field]
            if (value is None) != (actual is None) or (value is not None and not math.isclose(actual, value, abs_tol=1e-8)):
                raise ValueError("inconsistent return")
        absent = [field for field in VALUES if period[field] is None]
        if absent:
            missing[key] = absent
    stale = payload["stale"] or as_of != cutoff or (cutoff-end).days > 7
    return {"status": "PARTIAL" if missing or stale else "OK", "end_date": end.isoformat(),
            "as_of_date": as_of.isoformat(), "stale": stale, "missing": missing}


def main():
    try:
        result = subprocess.run(
            ["curl", "-q", "--silent", "--show-error", "--fail", "--max-time", "20",
             "--max-filesize", "65536", "--proto", "=https", "--header", "Accept: application/json",
             "--header", "Cache-Control: no-cache", "--url", URL],
            capture_output=True, timeout=25, check=False)
        if result.returncode or len(result.stdout) > 65536:
            raise ValueError("public GET failed")
        report = summarize(json.loads(result.stdout))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, subprocess.SubprocessError):
        print("Brasil marked: HTTP eller validering feilet; ingen produksjonsdata bekreftet.")
        return 1
    print(json.dumps(report, sort_keys=True))
    if report["status"] != "OK":
        print("Produksjonskontroll ikke komplett; behold #1160 åpen.")
        return 1 if "--require-ready" in sys.argv else 0
    print("Produksjonskontroll bestått: alle fem perioder og beregninger.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
