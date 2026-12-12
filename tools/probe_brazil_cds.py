#!/usr/bin/env python3
"""Bounded read-only SEC PPD sample, not a CDS quote or publication pipeline."""
import csv
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime, timedelta, timezone
from time import sleep
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

DATES = tuple((date(2026, 9, 13) + timedelta(days=i)).isoformat() for i in range(90))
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


def expected_on_run_expiry(day):
    """ISDA semiannual single-name convention; calendar roll, not a quote."""
    if day >= date(day.year, 9, 20):
        return date(day.year + 5, 12, 20)
    if day >= date(day.year, 3, 20):
        return date(day.year + 5, 6, 20)
    return date(day.year + 4, 12, 20)


def price_evidence(row):
    """Classify spread/coupon/upfront coexistence, never infer conventional spread."""
    spreads = []
    coupons = []
    for leg in ("1", "2"):
        raw = (row.get("Spread-Leg " + leg) or "").strip()
        notation = (row.get("Spread notation-Leg " + leg) or "").strip()
        if raw and notation in {"3", "4"}:
            spreads.append(Decimal(raw) * (10000 if notation == "3" else 1))
        fixed = (row.get("Fixed rate-Leg " + leg) or "").strip()
        if fixed:
            try:
                value = Decimal(fixed) * 10000
                if value.is_finite():
                    coupons.append(value)
            except InvalidOperation:
                pass
    payment_columns = [k for k in row if k and k.lower().startswith("other payment type")]
    upfront = any((row.get(k) or "").strip().upper() == "UFRO" for k in payment_columns)
    if len(spreads) != 1:
        return "ambiguous_spread", upfront
    if not coupons:
        return "no_usable_coupon", upfront
    return ("equals_coupon" if spreads[0] in coupons else "differs_from_coupon"), upfront


class LineageScreen:
    """Conservative sample-wide exclusions; no identifiers or prices emitted."""
    def __init__(self):
        self.ids = Counter()
        self.linked = set()
        self.candidates = []
        self.complete_schema = True

    def observe(self, row):
        identity = (row.get("Dissemination Identifier") or "").strip()
        original = (row.get("Original Dissemination Identifier") or "").strip()
        if identity:
            self.ids[identity] += 1
        if original:
            # Do not try to replace corrected prices or resolve chains in a
            # bounded sample. Exclude even benign linked events conservatively.
            self.linked.add(original)

    def candidate(self, row, day):
        self.candidates.append((
            day, (row.get("Dissemination Identifier") or "").strip(),
            (row.get("Original Dissemination Identifier") or "").strip(),
            (row.get("Unique Product Identifier") or "").strip(),
            row["Expiration Date"], price_evidence(row),
        ))

    def summary(self, expected_days):
        groups = defaultdict(Counter)
        excluded = Counter()
        standard_dates = 0
        roll_groups = defaultdict(lambda: defaultdict(Counter))
        price_counts = Counter()
        for day, identity, original, upi, expiry, evidence in self.candidates:
            if not self.complete_schema or not identity or original:
                excluded["missing_or_linked_identity"] += 1
                continue
            if self.ids[identity] != 1:
                excluded["duplicate_dissemination_id"] += 1
                continue
            if identity in self.linked:
                excluded["referenced_by_later_or_linked_event"] += 1
                continue
            if not upi:
                excluded["missing_upi"] += 1
                continue
            groups[(upi, expiry)][day] += 1
            end = date.fromisoformat(expiry)
            if end.day == 20 and end.month in (6, 12):
                standard_dates += 1
            if end == expected_on_run_expiry(date.fromisoformat(day)):
                roll_groups[expiry][upi][day] += 1
                price_counts[evidence[0]] += 1
                if evidence[1]:
                    price_counts["upfront_type_present"] += 1
        # Count distinct exact contracts and coverage without disclosing UPI.
        # Never combine different maturities or UPIs into one candidate series.
        best = max(groups.values(), key=lambda x: (len(x), sum(x.values()),
                   sum(v >= 2 for v in x.values())), default=Counter())
        roll_summary = []
        for expiry in sorted({expected_on_run_expiry(date.fromisoformat(day)).isoformat() for day in expected_days}):
            possible = [day for day in expected_days if date.fromisoformat(day).weekday() < 5
                        and expected_on_run_expiry(date.fromisoformat(day)).isoformat() == expiry]
            products = roll_groups.get(expiry, {})
            best_roll = max(products.values(), key=lambda x: (len(x), sum(x.values())), default=Counter())
            roll_summary.append({"expected_expiry": expiry, "weekday_dates": len(possible),
                                 "distinct_upis": len(products),
                                 "best_contract_weekdays": sum(day in best_roll for day in possible),
                                 "best_contract_weekdays_ge2": sum(best_roll[day] >= 2 for day in possible),
                                 "best_contract_observations": sum(best_roll.values())})
        return {
            "on_run_screen": roll_summary,
            "on_run_price_evidence": dict(price_counts),
            "schema_complete": self.complete_schema,
            "sample_days": len(expected_days),
            "screened_candidates": len(self.candidates),
            "excluded": dict(excluded),
            "remaining_candidates": sum(sum(x.values()) for x in groups.values()),
            "exact_upi_expiry_groups": len(groups),
            "june_december_20_candidates": standard_dates,
            "best_single_contract_days": len(best),
            "best_single_contract_days_ge2": sum(v >= 2 for v in best.values()),
            "best_single_contract_days_ge3": sum(v >= 3 for v in best.values()),
            "best_single_contract_observations": sum(best.values()),
        }


def assess(raw, expected_name, lineage=None):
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
    if lineage is not None:
        lineage.complete_schema &= {"Dissemination Identifier", "Original Dissemination Identifier",
                                    "Unique Product Identifier"}.issubset(fields)
    counts = dict(rows=0, brazil_text_candidates=0, usd_candidates=0,
                  approximate_five_year_candidates=0, candidate_spread_fields=0,
                  candidate_price_fields=0, candidate_fixed_rate_fields=0)
    funnel = {}
    report_date = expected_name.removeprefix("SEC_CUMULATIVE_CREDITS_").removesuffix(".csv").replace("_", "-")
    for row in reader:
        counts["rows"] += 1
        if counts["rows"] > 50_000 or None in row:
            raise ValueError("row_limit_or_shape")
        if lineage is not None:
            lineage.observe(row)
            if len(lineage.ids) > 1_000_000 or len(lineage.linked) > 1_000_000:
                raise ValueError("sample_identity_limit")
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
        if lineage is not None and reason == "rate_spread_candidate":
            lineage.candidate(row, report_date)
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
    lineage = LineageScreen()
    completed = []
    missing_weekends = []
    for index, day in enumerate(DATES):
        if index:
            sleep(1)
        stem = "SEC_CUMULATIVE_CREDITS_" + day.replace("-", "_")
        try:
            with opener.open(Request(BASE + stem + ".zip", headers={"Accept": "application/zip, application/octet-stream"}), timeout=15) as response:
                if response.status != 200:
                    raise ValueError("unexpected_http_status")
                data = response.read(MAX_ZIP + 1)
            if len(data) > MAX_ZIP:
                raise ValueError("zip_size")
            result = assess(data, stem + ".csv", lineage)
            completed.append(day)
            print(json.dumps({"date": day, "status": "sample_read", **result}, sort_keys=True))
        except Exception as exc:
            if isinstance(exc, HTTPError) and exc.code == 404 and date.fromisoformat(day).weekday() >= 5:
                missing_weekends.append(day)
                print(json.dumps({"date": day, "status": "weekend_archive_missing"}))
                continue
            failures += 1
            result = {"date": day, "status": "unavailable", "error_type": type(exc).__name__}
            if isinstance(exc, HTTPError):
                result["http_status"] = exc.code
            print(json.dumps(result, sort_keys=True))
            if isinstance(exc, HTTPError) and exc.code in (401, 403, 429):
                break
    if len(completed) + len(missing_weekends) == len(DATES):
        print(json.dumps({"sample_lineage": lineage.summary(DATES), "archives_read": len(completed),
                          "missing_weekend_archives": len(missing_weekends)}, sort_keys=True))
    else:
        print(json.dumps({"sample_lineage": "incomplete", "completed_days": len(completed)}))
    print("Coverage screen only: exact-name matches are not authoritative UPI confirmation; tenor is approximate; linked records are excluded within available archives only; reported spread semantics are not confirmed; no prices or spreads published.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
