#!/usr/bin/env python3
"""Bounded read-only SEC PPD sample, not a CDS quote or publication pipeline."""
import csv
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

DATES = ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11")
BASE = "https://pddata.dtcc.com/ppd/api/report/cumulative/sec/"
MAX_ZIP = 5_000_000
MAX_CSV = 15_000_000
IDENTITY = ("Underlying Asset Name", "UPI Underlier Name", "Product name", "UPI FISN",
            "Underlier ID-Leg 1", "Underlier ID-Leg 2")
BRAZIL = re.compile(r"\b(?:BRAZIL|BRASIL)\b", re.I)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Exact names are provisional identity candidates, not an authoritative UPI mapping.
SOVEREIGN_NAMES = {"BRAZIL", "BRAZIL (FEDERATIVE REPUBLIC OF)",
                   "FEDERATIVE REPUBLIC OF BRAZIL", "REPUBLIC OF BRAZIL",
                   "BRAZIL, FEDERATIVE REPUBLIC OF"}
NAME_FIELDS = ("Underlying Asset Name", "UPI Underlier Name")
FALSE_FLAGS = {"FALSE", "N", "0"}


def screen_candidate(row, report_date):
    """Conservative sequential funnel; no price or identifier leaves memory."""
    def field(key):
        return (row.get(key) or "").strip().upper()

    if not any(field(k) in SOVEREIGN_NAMES for k in NAME_FIELDS):
        return "identity_unconfirmed"
    product = field("Product name") + " " + field("UPI FISN")
    if not ("CDS" in product or "CREDIT DEFAULT SWAP" in product):
        return "product_unconfirmed"
    if any(k in product for k in ("INDEX", "BASKET", "OPTION", "TRANCHE")):
        return "product_unconfirmed"
    if field("Action type") != "NEWT" or field("Event type") != "TRAD":
        return "not_new_trade"
    if field("Package indicator") not in FALSE_FLAGS:
        return "package_or_unknown"
    if field("Non-standardized term indicator") not in FALSE_FLAGS:
        return "nonstandard_or_unknown"
    try:
        executed = datetime.fromisoformat(field("Execution Timestamp").replace("Z", "+00:00"))
        if executed.tzinfo is None or executed.astimezone(timezone.utc).date().isoformat() != report_date:
            return "execution_date_mismatch"
    except ValueError:
        return "execution_date_mismatch"
    # Only a single, explicitly rate-denominated spread. No inference from
    # fixed coupons, currency amounts, price or upfront.
    spreads = []
    for leg in ("1", "2"):
        value = field("Spread-Leg " + leg)
        if not value:
            continue
        notation = field("Spread notation-Leg " + leg)
        if notation not in {"3", "4"}:
            return "spread_notation_unqualified"
        try:
            bp = Decimal(value) * (10000 if notation == "3" else 1)
            if not bp.is_finite() or not Decimal("1") <= bp <= Decimal("5000"):
                return "spread_outside_screen"
        except (InvalidOperation, ValueError):
            return "spread_outside_screen"
        spreads.append(bp)
    return "rate_spread_candidate" if len(spreads) == 1 else "missing_or_ambiguous_spread"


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
    if (not fields.intersection(IDENTITY)
            or not {"Effective Date", "Expiration Date"}.issubset(fields)
            or not fields.intersection({"Notional currency-Leg 1", "Notional currency-Leg 2"})):
        raise ValueError("unexpected_schema")
    counts = dict(rows=0, brazil_text_candidates=0, usd_candidates=0,
                  approximate_five_year_candidates=0, candidate_spread_fields=0,
                  candidate_price_fields=0, candidate_fixed_rate_fields=0)
    funnel = {}
    report_date = expected_name.removeprefix("SEC_CUMULATIVE_CREDITS_").removesuffix(".csv").replace("_", "-")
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
        reason = screen_candidate(row, report_date)
        funnel[reason] = funnel.get(reason, 0) + 1
        for name, columns in (
            ("candidate_spread_fields", ("Spread-Leg 1", "Spread-Leg 2")),
            ("candidate_price_fields", ("Price",)),
            ("candidate_fixed_rate_fields", ("Fixed rate-Leg 1", "Fixed rate-Leg 2")),
        ):
            if any((row.get(column) or "").strip() for column in columns):
                counts[name] += 1
    return {**counts, "contract_screen": funnel}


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
    print("Coverage screen only: exact-name matches are not authoritative UPI confirmation; tenor is approximate; lifecycle revisions across files are not resolved; no prices or spreads published.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
