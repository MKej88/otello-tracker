#!/usr/bin/env python3
"""Read-only feasibility probe; no credentials, no D1/R2 writes, no raw price logging."""
from __future__ import annotations

import argparse
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

from oslo_calendar import closing_auction, is_oslo_bors_trading_day

PAIRS = ("BRLNOK", "NOKBRL", "USDNOK", "NOKUSD", "USDBRL")
MAX_BYTES = 524288
ONE_MINUTE = timedelta(minutes=1)
PILOT_START = date(2026, 11, 30)
PILOT_END = date(2026, 12, 11)
OSLO = ZoneInfo("Europe/Oslo")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_json(url):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "OtelloTracker-read-only-FX-probe/1.0"})
    with build_opener(NoRedirect()).open(request, timeout=12) as response:
        if response.status != 200 or response.geturl() != url:
            raise ValueError("unexpected_response")
        raw = response.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response_too_large")
    return json.loads(raw)


def iso(value):
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def price(value):
    result = Decimal(str(value))
    if not result.is_finite() or result <= 0:
        raise ValueError("invalid_price")
    return result


def utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("missing_timezone")
    return parsed.astimezone(UTC)


def biquote_points(payload, pair):
    if (not isinstance(payload, dict) or payload.get("symbol") != pair
            or payload.get("interval") != "1m" or not isinstance(payload.get("bars"), list)
            or len(payload["bars"]) > 1000):
        raise ValueError("unexpected_bars")
    points = {}
    for row in payload["bars"]:
        try:
            if row.get("isOpen") is not False:
                continue
            start = utc(row["openTime"])
            if start.second or start.microsecond:
                continue
            # Use only completed bars; the time is the bar END, not an exact tick.
            points[start+ONE_MINUTE] = price(row["close"])
        except (ValueError, TypeError, KeyError, InvalidOperation, AttributeError):
            continue
    return points


def awesome_points(payload, pair):
    if not isinstance(payload, list) or not payload or len(payload) > 100:
        raise ValueError("unexpected_history")
    first = payload[0]
    if first.get("code") != pair[:3] or first.get("codein") != pair[3:]:
        raise ValueError("unverified_pair")
    points = {}
    for row in payload:
        try:
            if row.get("code", pair[:3]) != pair[:3] or row.get("codein", pair[3:]) != pair[3:]:
                continue
            stamp = int(row["timestamp"])
            # Historical minute endpoint documents Unix seconds, not milliseconds.
            if not 1_000_000_000 <= stamp <= 4_102_444_800:
                continue
            bid, ask = price(row["bid"]), price(row["ask"])
            if bid > ask:
                continue
            points[datetime.fromtimestamp(stamp, UTC)] = (bid+ask)/2
        except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError, AttributeError):
            continue
    return points


def candidates(series, start, end, *, max_skew=0):
    def eligible(pair):
        return [(t, v) for t, v in series.get(pair, {}).items() if start <= t <= end]

    out = []
    for pair, inverse in (("BRLNOK", False), ("NOKBRL", True)):
        out.extend((t, t, "direct" if not inverse else "inverse", 1/v if inverse else v)
                   for t, v in eligible(pair))
    # Cross must use the same provider; never join unrelated providers or stale legs.
    for pair, inverse in (("USDNOK", False), ("NOKUSD", True)):
        for nok_time, nok in eligible(pair):
            for brl_time, brl in eligible("USDBRL"):
                if abs((nok_time-brl_time).total_seconds()) <= max_skew:
                    out.append((min(nok_time, brl_time), max(nok_time, brl_time),
                                "cross_"+pair, (1/nok if inverse else nok)/brl))
    # Prefer a direct observation, otherwise the closest pair to end.
    return sorted(out, key=lambda p: (p[2] not in ("direct", "inverse"), -p[0].timestamp(),
                                      (p[1]-p[0]).total_seconds(), p[2]))


def summarize(points, start, end):
    times = sorted(points)
    return {"observations": len(times),
            "first_at": iso(times[0]) if times else None,
            "last_at": iso(times[-1]) if times else None,
            "in_window": sum(start <= t <= end for t in times)}


def probe(provider, start, end, day):
    results = {}
    series = {}
    for pair in PAIRS:
        try:
            if provider == "biquote":
                query = urlencode({"interval": "1m", "limit": 300,
                                   "from": iso(start-ONE_MINUTE), "to": iso(end)})
                payload = get_json("https://biquote.io/api/"+pair+"/ohlc?"+query)
                points = biquote_points(payload, pair)
            else:
                query = urlencode({"start_date": day.strftime("%Y%m%d"), "end_date": day.strftime("%Y%m%d")})
                payload = get_json("https://economia.awesomeapi.com.br/"+pair[:3]+"-"+pair[3:]+"/100?"+query)
                points = awesome_points(payload, pair)
            series[pair] = points
            results[pair] = summarize(points, start, end)
        except HTTPError as exc:
            results[pair] = {"http_status": exc.code}
        except Exception as exc:
            results[pair] = {"error_type": type(exc).__name__}
    return series, results


def report(provider, series, results, start, end):
    # Closed Biquote bars use equal minute boundaries, not exact tick timestamps.
    # AwesomeAPI uses actual observation timestamps, at most 30 seconds apart.
    choices = candidates(series, start, end, max_skew=0 if provider == "biquote" else 30)
    best = choices[0] if choices else None
    print(json.dumps({"provider": provider, "window_start": iso(start), "window_end": iso(end),
                      "pairs": results, "candidate_count": len(choices),
                      "best_candidate": {"method": best[2], "first_at": iso(best[0]),
                                         "last_at": iso(best[1]),
                                         "skew_seconds": (best[1]-best[0]).total_seconds()}
                      if best else None,
                      "timestamp_basis": "closed_minute_bar_end" if provider == "biquote" else "provider_observation"},
                     sort_keys=True))
    return best


def pilot_date(now):
    """Bounded ten-session pilot; ignore early, stale or weekend scheduled runs."""
    day = now.astimezone(OSLO).date()
    if not PILOT_START <= day <= PILOT_END or not is_oslo_bors_trading_day(day):
        return None
    elapsed = now-closing_auction(day).astimezone(UTC)
    return day if timedelta(minutes=38) <= elapsed <= timedelta(minutes=150) else None


def close_benchmark(public, close):
    """Accept only the matching published EXR reference, not a later spot."""
    try:
        movement = public["fx_movement"]
        if utc(public["oslo_close_at"]) != close or movement.get("reference_source") != "EXCHANGERATE_DEV":
            return None
        observed = utc(movement["reference_at"])
        if close-timedelta(minutes=5) <= observed <= close+timedelta(seconds=5):
            return observed, price(movement["reference_rate"])
    except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
        pass
    return None


def compare_close_reference(series, close, benchmark):
    if benchmark is None:
        return {"close_comparison": "no_exr_reference"}
    observed, rate = benchmark
    # Compare with the minute containing the EXR timestamp, but never use
    # a Biquote bar ending after close. Use only matched closed bar ends.
    boundary = observed.replace(second=0, microsecond=0)
    if observed != boundary:
        boundary += ONE_MINUTE
    boundary = min(boundary, close)
    choices = candidates(series, boundary, boundary)
    best = choices[0] if choices else None
    return {"close_comparison": "approximate_same_minute" if best else "no_matching_bar",
            "exr_reference_at": iso(observed),
            "candidate_at": iso(best[1]) if best else None,
            "candidate_method": best[2] if best else None,
            "difference_pct": round(float((best[3]/rate-1)*100), 4) if best else None}


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--date", type=date.fromisoformat)
    group.add_argument("--pilot", action="store_true")
    parser.add_argument("--provider", choices=("biquote", "awesomeapi", "both"), default="both")
    args = parser.parse_args()
    day = pilot_date(datetime.now(UTC)) if args.pilot else args.date
    if day is None:
        print("HOPPET OVER: utenfor avgrenset pilotperiode eller målevindu.")
        return 0
    if not is_oslo_bors_trading_day(day):
        raise ValueError("not_trading_day")
    close = closing_auction(day).astimezone(UTC)
    start = close-timedelta(minutes=5)
    if close > datetime.now(UTC):
        raise ValueError("future_close")
    # Public EXR comparison: only when the published close session and actual
    # observation are compatible; never compare Friday close with later spot.
    benchmark = None
    reference = None
    try:
        public = get_json("https://otellotracker.com/api/market/bemobi-after-oslo")
        reference = close_benchmark(public, close)
        movement = public["fx_movement"]
        if (utc(public["oslo_close_at"]) == close
                and movement.get("latest_source") == "EXCHANGERATE_DEV"):
            t = utc(movement["latest_at"])
            if close < t <= close+timedelta(days=4):
                benchmark = (t, price(movement["latest_rate"]))
    except Exception:
        pass
    providers = ("biquote",) if args.pilot else ("biquote", "awesomeapi") if args.provider == "both" else (args.provider,)
    print(json.dumps({"session_date": day.isoformat(), "pilot": args.pilot}, sort_keys=True))
    for provider in providers:
        series, results = probe(provider, start, close, day)
        best_close = report(provider, series, results, start, close)
        if provider == "biquote":
            comparison = compare_close_reference(series, close, reference)
            print(json.dumps({"provider": provider, "session_date": day.isoformat(),
                              "close_candidate_available": best_close is not None,
                              **comparison}, sort_keys=True))
        if benchmark is None:
            print(json.dumps({"provider": provider, "exr_comparison": "unavailable"}))
            continue
        t, value = benchmark
        # Biquote closed-bar end is an interval boundary, not an exact tick.
        # Report only an approximate same-minute comparison, not a validation.
        end = t.replace(second=0, microsecond=0)+ONE_MINUTE if provider == "biquote" else t+timedelta(seconds=30)
        begin = t.replace(second=0, microsecond=0) if provider == "biquote" else t-timedelta(seconds=30)
        if provider == "biquote":
            series, _ = probe(provider, begin, end, day)
        matches = candidates(series, begin, end, max_skew=0 if provider == "biquote" else 30)
        best = matches[0] if matches else None
        print(json.dumps({"provider": provider, "exr_at": iso(t),
                          "exr_comparison": "approximate_same_minute" if best else "no_matching_observation",
                          "candidate_method": best[2] if best else None,
                          "candidate_at": iso(best[1]) if best else None,
                          "difference_pct": round(float((best[3]/value-1)*100), 4) if best else None},
                         sort_keys=True))
    print("Diagnose fullført. Ingen produksjonsdata eller råkurser publisert; ingen kilde godkjent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
