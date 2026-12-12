#!/usr/bin/env python3
"""Bounded read-only SEC PPD sample, not a CDS quote or publication pipeline."""
import csv
import io
import json
import re
import sys
import zipfile
from datetime import date
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

DATES = ("2026-12-08", "2026-12-09", "2026-12-10")
BASE = "https://pddata.dtcc.com/ppd/api/report/cumulative/sec/"
MAX_ZIP = 5_000_000
MAX_CSV = 15_000_000
IDENTITY = ("Underlying Asset Name", "UPI Underlier Name", "Product name", "UPI FISN",
            "Underlier ID-Leg 1", "Underlier ID-Leg 2")
BRAZIL = re.compile(r"\b(?:BRAZIL|BRASIL)\b", re.I)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def assess(raw, expected_name):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
        if (len(entries) != 1 or entries[0].filename != expected_name
                or entries[0].file_size > MAX_CSV):
            raise ValueError("unexpected_archive")
        with archive.open(entries[0]) as handle:
            body = handle.read(MAX_CSV + 1)
    if len(body) > MAX_CSV:
        raise ValueError("csv_size")
    reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    fields = set(reader.fieldnames or [])
    if not fields.intersection(IDENTITY) or not {"Effective Date", "Expiration Date"}.issubset(fields):
        raise ValueError("unexpected_schema")
    counts = dict(rows=0, brazil_text_candidates=0, usd_candidates=0,
                  approximate_five_year_candidates=0, candidate_spread_fields=0,
                  candidate_price_fields=0, candidate_fixed_rate_fields=0)
    for row in reader:
        counts["rows"] += 1
        if counts["rows"] > 50_000 or None in row:
            raise ValueError("row_limit_or_shape")
        if not any(BRAZIL.search(row.get(field) or "") for field in IDENTITY):
            continue
        counts["brazil_text_candidates"] += 1
        if not any((row.get("Notional currency-Leg " + leg) or "").strip().upper() == "USD"
                   for leg in ("1", "2")):
            continue
        counts["usd_candidates"] += 1
        try:
            days = (date.fromisoformat(row["Expiration Date"]) -
                    date.fromisoformat(row["Effective Date"])).days
        except (ValueError, TypeError):
            continue
        if not 1700 <= days <= 1950:
            continue
        counts["approximate_five_year_candidates"] += 1
        for name, prefixes in (("candidate_spread_fields", ("spread-leg ", "spread notation-leg ")),
                               ("candidate_price_fields", ("price",)),
                               ("candidate_fixed_rate_fields", ("fixed rate-leg ",))):
            if any(k.lower() in {"price"} if name == "candidate_price_fields"
                   else any(k.lower().startswith(p) for p in prefixes)
                   for k, v in row.items() if v and v.strip()):
                counts[name] += 1
    return counts


def main():
    opener = build_opener(NoRedirect())
    failures = 0
    for day in DATES:
        stem = "SEC_CUMULATIVE_CREDITS_" + day.replace("-", "_")
        try:
            with opener.open(Request(BASE + stem + ".zip", headers={"Accept": "application/zip, application/octet-stream"}), timeout=15) as response:
                if response.status != 200:
                    raise ValueError("unexpected_http_status")
                data = response.read(MAX_ZIP + 1)
            if len(data) > MAX_ZIP:
                raise ValueError("zip_size")
            result = assess(data, stem + ".csv")
            print(json.dumps({"date": day, "status": "sample_read", **result}, sort_keys=True))
        except Exception as exc:
            failures += 1
            result = {"date": day, "status": "unavailable", "error_type": type(exc).__name__}
            if isinstance(exc, HTTPError):
                result["http_status"] = exc.code
            print(json.dumps(result, sort_keys=True))
            if isinstance(exc, HTTPError) and exc.code in (401, 403, 429):
                break
    print("Coverage screen only: text matches are not confirmed sovereign entities; tenor is approximate; no prices or spreads published.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
