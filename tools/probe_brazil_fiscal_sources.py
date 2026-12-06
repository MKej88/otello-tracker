"""Read-only qualification of official BCB fiscal series (#1161)."""
from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CODES = {"gross_debt": 13762, "primary_financing_need": 5793}
BASE = "https://api.bcb.gov.br/dados/serie/bcdata.sgs."
MAX_BYTES = 65536


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def source_url(key, day):
    code = CODES[key]
    start = day - timedelta(days=820)
    params = urllib.parse.urlencode({
        "formato": "json",
        "dataInicial": start.strftime("%d/%m/%Y"),
        "dataFinal": day.strftime("%d/%m/%Y"),
    })
    return f"{BASE}{code}/dados?{params}"


def parse_months(payload, day, key):
    if key not in CODES or not isinstance(payload, list) or not 24 <= len(payload) <= 30:
        raise ValueError("invalid monthly coverage")
    values = {}
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("data"), str) or not isinstance(item.get("valor"), str):
            raise ValueError("invalid fiscal row")
        observed = datetime.strptime(item["data"], "%d/%m/%Y").date()
        if observed > day or observed < day - timedelta(days=850):
            raise ValueError("observation outside window")
        value = float(item["valor"].replace(",", "."))
        if not math.isfinite(value) or (key == "gross_debt" and value <= 0):
            raise ValueError("invalid fiscal value")
        month = observed.year * 12 + observed.month
        if month in values:
            raise ValueError("duplicate observation month")
        values[month] = (observed, value)
    ordered = sorted(values)
    if ordered != list(range(ordered[0], ordered[-1]+1)):
        raise ValueError("gap in monthly series")
    if (day - values[ordered[-1]][0]).days > 95:
        raise ValueError("stale fiscal history")
    return [values[month] for month in ordered]


def fetch(key, day, *, opener=None):
    opener = opener or urllib.request.build_opener(NoRedirect()).open
    req = urllib.request.Request(source_url(key, day), headers={
        "Accept": "application/json", "User-Agent": "otello-tracker/1.0",
    })
    with opener(req, timeout=15) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("unexpected response")
        raw = response.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise ValueError("response too large")
    return parse_months(json.loads(raw.decode("utf-8-sig")), day, key)


def main():
    day = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    failed = False
    for key, code in CODES.items():
        try:
            rows = fetch(key, day)
            old, latest = rows[-13], rows[-1]
            print(json.dumps({"series": key, "sgs": code, "status": "OK", "months": len(rows),
                              "first_date": rows[0][0].isoformat(), "last_date": latest[0].isoformat(),
                              "latest_pct_gdp": latest[1], "change_12m_pp": round(latest[1]-old[1], 6)}))
        except urllib.error.HTTPError as exc:
            print(json.dumps({"series": key, "sgs": code, "status": "HTTP_ERROR", "http_status": exc.code}))
            failed = True
        except (OSError, ValueError, TypeError, OverflowError):
            print(json.dumps({"series": key, "sgs": code, "status": "UNAVAILABLE_OR_INVALID"}))
            failed = True
    print("Cloudflare transport and fiscal sign interpretation require separate verification.")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
