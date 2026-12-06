"""Read-only B3 historical index source probe. No market values are logged or stored."""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

BASE = "https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/"
CODES = ("IBOV", "SMLL")
MAX_BYTES = 128 * 1024
NUMBER = re.compile(r"(?:[0-9]{1,3}(?:\.[0-9]{3})+|[0-9]+),[0-9]{2}")

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

def source_url(code, year):
    if code not in CODES or type(year) is not int or not 2000 <= year <= 2100:
        raise ValueError("invalid request")
    payload = json.dumps({"language": "pt-br", "index": code, "year": str(year)}, separators=(",", ":"))
    return BASE + base64.b64encode(payload.encode()).decode()

def dates_from_payload(payload, year, cutoff):
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("invalid matrix")
    rows = payload["results"]
    if len(rows) != 31:
        raise ValueError("invalid row count")
    seen = set()
    observations = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid row")
        day = row.get("day")
        if type(day) is not int or not 1 <= day <= 31 or day in seen:
            raise ValueError("invalid day")
        seen.add(day)
        for month in range(1, 13):
            key = f"rateValue{month}"
            if key not in row:
                raise ValueError("missing field")
            value = row[key]
            if value is None or value == "":
                continue
            if not isinstance(value, str) or not NUMBER.fullmatch(value):
                raise ValueError("invalid number")
            level = Decimal(value.replace(".", "").replace(",", "."))
            if not level.is_finite() or level <= 0:
                raise ValueError("nonpositive number")
            stamp = date(year, month, day)
            if stamp > cutoff:
                # D0 is intentionally excluded for a potential D-1 publication.
                if stamp == cutoff + timedelta(days=1):
                    continue
                raise ValueError("future observation")
            if stamp.weekday() >= 5:
                raise ValueError("weekend observation")
            observations.add(stamp)
    if not observations:
        raise ValueError("empty year")
    return observations

def fetch(code, year, cutoff):
    request = urllib.request.Request(source_url(code, year), headers={"Accept": "application/json", "User-Agent": "OtelloTracker-source-qualification/1.0"})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("unexpected response")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    return dates_from_payload(json.loads(raw), year, cutoff)

def main():
    today = datetime.now(timezone.utc).astimezone(ZoneInfo("America/Sao_Paulo")).date()
    cutoff = today - timedelta(days=1)
    years = range(cutoff.year - 2, cutoff.year + 1)
    series = {code: set() for code in CODES}
    failures = 0
    for code in CODES:
        for year in years:
            try:
                dates = fetch(code, year, cutoff)
                series[code].update(dates)
                print(f"{code} {year}: HTTP 200, valid JSON; {len(dates)} observations; {min(dates)} to {max(dates)}")
                if year < cutoff.year and len(dates) < 180:
                    failures += 1
                    print("Insufficient full-year coverage")
            except urllib.error.HTTPError as exc:
                failures += 1
                print(f"{code} {year}: HTTP {exc.code}")
            except (OSError, ValueError, TypeError, ArithmeticError):
                failures += 1
                print(f"{code} {year}: transport or validation failure")
    common = series["IBOV"] & series["SMLL"]
    print(f"Common trading dates: {len(common)}; date mismatches: {len(series['IBOV'] ^ series['SMLL'])}")
    if common:
        print(f"Common date range: {min(common)} to {max(common)}")
    if failures or len(common) < 450 or (common and (cutoff - max(common)).days > 7):
        print("Qualification: incomplete. No production activation.")
        return 1
    print("Qualification: GitHub transport and basic coverage verified. Worker transport and publication rights remain unverified.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
