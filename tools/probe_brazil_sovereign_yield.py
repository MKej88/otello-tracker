"""Read-only coverage qualification for official Brazilian Treasury retail bond data.

No yield values are published or retained. This is not an ANBIMA curve or CDS.
"""
from __future__ import annotations

import csv
import io
import json
import math
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

URL = ("https://www.tesourotransparente.gov.br/ckan/dataset/"
       "df56aa42-484a-4a59-8184-7676580c81e3/resource/"
       "796d2059-14e9-44e3-80c9-2d9e30b405c1/download/precotaxatesourodireto.csv")
MAX_BYTES = 32 * 1024 * 1024
FAMILIES = ("tesouro prefixado", "tesouro prefixado com juros semestrais")
FIELDS = ("tipo titulo", "data vencimento", "data base", "taxa compra manha", "taxa venda manha")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def normal(value):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", value.lower())
                            if not unicodedata.combining(c)).split())


def parse_points(raw, as_of):
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    fields = {normal(x): x for x in reader.fieldnames or []}
    if not all(key in fields for key in FIELDS):
        raise ValueError("Unexpected CSV schema")
    floor = as_of - timedelta(days=760)
    points = {}
    for row in reader:
        family = normal(row[fields["tipo titulo"]])
        if family not in FAMILIES:
            continue
        observed = datetime.strptime(row[fields["data base"]], "%d/%m/%Y").date()
        if observed > as_of:
            raise ValueError("Future observation")
        if observed < floor:
            continue
        maturity = datetime.strptime(row[fields["data vencimento"]], "%d/%m/%Y").date()
        if maturity <= observed:
            continue
        rates = tuple(float(row[fields[key]].replace(",", ".")) for key in FIELDS[-2:])
        if any(not math.isfinite(rate) or not 0 < rate < 100 for rate in rates):
            continue
        if observed.weekday() >= 5:
            raise ValueError("Unexpected weekend quote")
        key = (observed, family, maturity)
        if key in points and points[key] != rates:
            raise ValueError("Conflicting quote")
        points[key] = rates
    if not points:
        raise ValueError("No nominal bond observations")
    return points


def parse(raw, as_of):
    points = parse_points(raw, as_of)
    by_date = {}
    for observed, family, maturity in points:
        by_date.setdefault(observed, {}).setdefault(family, []).append(maturity)
    report = {}
    for family in FAMILIES:
        available, bracket, near = [], [], []
        for observed, groups in sorted(by_date.items()):
            if family not in groups:
                continue
            maturities = groups[family]
            available.append(observed)
            try:
                target = observed.replace(year=observed.year+10)
            except ValueError:
                target = observed.replace(year=observed.year+10, day=28)
            # Same-family quotes only. Limit each side to +/- two calendar years.
            gaps = [(m-target).days for m in maturities]
            if any(abs(gap)<=731 for gap in gaps):
                near.append(observed)
            if any(-731<=gap<=0 for gap in gaps) and any(0<=gap<=731 for gap in gaps):
                bracket.append(observed)
        report[family] = {
            "quote_days": len(available), "near_10y_days":len(near), "bracket_10y_days":len(bracket),
            "latest_quote":available[-1].isoformat() if available else None,
            "latest_bracket":bracket[-1].isoformat() if bracket else None,
            "brackets_last_30_calendar_days":sum(d>=as_of-timedelta(days=30) for d in bracket),
        }
    return {"first_date":min(by_date).isoformat(),"latest_date":max(by_date).isoformat(),
            "quote_days":len(by_date),"families":report}


def main():
    as_of = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    try:
        request = urllib.request.Request(URL, headers={"Accept":"text/csv,application/octet-stream,*/*;q=0.1",
                                                       "User-Agent":"otello-tracker/1.0"})
        with urllib.request.build_opener(NoRedirect()).open(request,timeout=60) as response:
            if response.status != 200:
                raise ValueError("Unexpected HTTP status")
            raw = response.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:
            raise ValueError("CSV size limit")
        report = parse(raw,as_of)
        print(json.dumps(report,sort_keys=True))
        latest = datetime.fromisoformat(report["latest_date"]).date()
        if (as_of-latest).days>7 or report["quote_days"]<200:
            print("Source coverage incomplete; no production activation.")
            return 1
        qualified = any(f["bracket_10y_days"]>=200 and f["brackets_last_30_calendar_days"]>=15
                        and f["latest_bracket"] and (as_of-datetime.fromisoformat(f["latest_bracket"]).date()).days<=7
                        for f in report["families"].values())
        print("Source access verified; 10-year same-family coverage: " + ("CANDIDATE" if qualified else "INSUFFICIENT"))
        print("No official constant-maturity series established. No CDS source or publication enabled.")
        return 0
    except urllib.error.HTTPError as exc:
        print("Treasury HTTP status: "+str(exc.code))
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, OverflowError, csv.Error):
        print("Treasury source unavailable or invalid.")
    return 1


if __name__=="__main__":
    raise SystemExit(main())
