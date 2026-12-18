#!/usr/bin/env python3
"""Read-only production probe of post-close BMOB3, BRL/NOK and OTEC cards.

Runs in GitHub Actions near 17:15 Europe/Oslo (13:55 on the Easter half-day).
Never invents missing close benchmarks and never prints provider payloads.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from diagnose_oslo_close_fx import latest_close
from oslo_calendar import next_oslo_open_after

def should_verify(now: datetime) -> bool:
    # The public cards remain valid until the next trading-day opening,
    # including weekends and holidays. The API deliberately hides the cards
    # while Oslo is open, so never treat that period as a failed capture.
    close = latest_close(now)
    return close + timedelta(minutes=38) <= now < next_oslo_open_after(close)


def evaluate(payload: dict, *, require_fx: bool = True) -> list[str]:
    problems: list[str] = []
    status = payload.get("status")
    if payload.get("ready") is not True or status != "ready":
        problems.append("bemobi:" + str(status or "missing"))
    fx = payload.get("fx_movement")
    if require_fx and (not isinstance(fx, dict) or fx.get("ready") is not True):
        problems.append("brlnok:" + str((fx or {}).get("reason", "missing")))
    effect = payload.get("otec_effect")
    if not isinstance(effect, dict) or effect.get("ready") is not True:
        problems.append("otec:missing_effect")
    return problems


def fetch_json(url: str) -> dict:
    delays = (2, 5, 10)
    for attempt in range(len(delays) + 1):
        try:
            req = Request(url, headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "User-Agent": "OtelloTracker-OsloClose/1.0 (+https://otellotracker.com/)",
            })
            with urlopen(req, timeout=12) as response:
                if response.status != 200:
                    raise ValueError("unexpected_http_status")
                body = response.read(131073)
                if len(body) > 131072:
                    raise ValueError("api_response_too_large")
                payload = json.loads(body)
                if not isinstance(payload, dict):
                    raise ValueError("response_not_object")
                return payload
        except HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == len(delays):
                raise
            print(f"Market API retry: HTTP {exc.code}", flush=True)
        except (URLError, TimeoutError, ConnectionError) as exc:
            if attempt == len(delays):
                raise
            print(f"Market API retry: {type(exc).__name__}", flush=True)
        time.sleep(delays[attempt])
    raise RuntimeError("unreachable")


def http_failure_evidence(exc: HTTPError) -> dict:
    """Distinguish access failure from invalid data; never log response bodies."""
    headers = exc.headers or {}
    ray = headers.get("CF-Ray", "")
    mitigation = headers.get("cf-mitigated", "")
    return {
        "http_status": exc.code,
        "category": "access_denied" if exc.code in (401, 403) else "http_unavailable",
        "cloudflare_challenge": str(mitigation).lower() == "challenge",
        "cf_ray": ray if isinstance(ray, str) and re.fullmatch(r"[0-9a-fA-F]{8,32}-[A-Z]{3}", ray) else None,
        "public_data_verified": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Oslo-close production check")
    parser.add_argument("--url", default="https://otellotracker.com/api/market/bemobi-after-oslo")
    parser.add_argument("--no-fx", action="store_true", help="Only if FX feed intentionally disabled")
    parser.add_argument("--force", action="store_true", help="Run outside regular time window")
    args = parser.parse_args()

    now = datetime.now(UTC)
    close = latest_close(now)
    expected_close = close.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    next_open = next_oslo_open_after(close)
    print("Target Oslo close: " + expected_close + "; next opening: " + next_open.isoformat())
    if now >= next_open:
        if args.force:
            print("FAILURE: public cards no longer expose this session; use read-only D1 diagnostics")
            return 1
        print("SKIPPED: Oslo has reopened; public data not verified; historical D1 diagnostics required")
        return 0
    if not args.force and not should_verify(now):
        print("SKIPPED: awaiting post-close capture window; public data not verified")
        return 0
    try:
        response = fetch_json(args.url)
    except Exception as exc:
        detail = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
        print("FAILURE: market API unavailable (" + detail + "); public data not verified")
        if isinstance(exc, HTTPError):
            print(json.dumps({"public_api_failure": http_failure_evidence(exc)}, sort_keys=True))
        return 1

    issues = evaluate(response, require_fx=not args.no_fx)
    if response.get("oslo_close_at") != expected_close:
        issues.append("session:wrong_close_date")
    if issues:
        print("FAILURE: " + ", ".join(issues))
        fx = response.get("fx_movement") or {}
        if isinstance(fx, dict):
            cause = fx.get("capture_reason")
            observed = fx.get("capture_observed_at")
            print("BRL/NOK capture: reason=" + str(cause or "not_recorded") +
                  ", observed_at=" + str(observed or "-"))
        diagnostics = response.get("refresh_diagnostics") or {}
        if isinstance(diagnostics, dict):
            for name in ("bemobi_reference", "bemobi_quote", "fx_reference", "fx_quote"):
                item = diagnostics.get(name) or {}
                if isinstance(item, dict):
                    print(name + ": status=" + str(item.get("status", "-")) +
                          ", reason=" + str(item.get("reason", "-")) +
                          ", error_type=" + str(item.get("error_type", "-")))
        return 1
    print("OK: current Oslo close, Bemobi and BRL/NOK movement, and OTEC effect verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
