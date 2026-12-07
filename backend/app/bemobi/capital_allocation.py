"""Read-only issuer-level summary of documented Bemobi distributions."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

CAPITAL_SQL = """
SELECT ca.id, ca.external_action_id, ca.action_type, ca.announcement_date,
       ca.ex_date, ca.payment_date, ca.component_group,
       COALESCE(ca.gross_total_amount, ca.total_amount) AS gross_total,
       COALESCE(ca.gross_amount_per_share, ca.amount_per_share) AS gross_per_share,
       sd.url AS source_url, s.code AS source_code
FROM corporate_actions ca
JOIN instruments i ON i.id=ca.issuer_instrument_id
JOIN source_documents sd ON sd.id=ca.source_document_id
JOIN sources s ON s.id=sd.source_id
WHERE i.symbol='BMOB3' AND ca.currency='BRL'
  AND ca.action_type IN ('DIVIDEND','JCP','DISTRIBUTION')
  AND ca.payment_date >= ?
  AND s.code IN ('CVM','BEMOBI_IR')
  AND ca.external_action_id IS NOT NULL
ORDER BY ca.payment_date DESC, ca.id DESC
"""


def amount(raw):
    try:
        result = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() and result >= 0 else None


def parse_date(raw):
    try:
        return date.fromisoformat(str(raw))
    except (ValueError, TypeError):
        return None


def _sum(items, field):
    if not items:
        return None
    values = [amount(row.get(field)) for row in items]
    return None if any(v is None for v in values) else sum(values, Decimal(0))


def _window(rows, start, end, market_price):
    items = [r for r in rows if start <= parse_date(r["payment_date"]) <= end]
    total = _sum(items, "gross_total")
    per_share = _sum(items, "gross_per_share")
    price = amount(market_price)
    groups = {}
    for kind in ("DIVIDEND", "JCP", "DISTRIBUTION"):
        selected = [r for r in items if r["action_type"] == kind]
        gross = _sum(selected, "gross_total")
        groups[kind] = {
            "count": len(selected),
            "gross_mbrl": float(gross / 1_000_000) if gross is not None else None,
        }
    return {
        "from": start.isoformat(), "to": end.isoformat(), "count": len(items),
        "by_type": groups,
        "gross_mbrl": float(total / 1_000_000) if total is not None else None,
        "gross_per_share_brl": float(per_share) if per_share is not None else None,
        "observed_yield_pct": float(per_share / price * 100) if per_share is not None and price and price > 0 else None,
        "amounts_complete_for_rows": bool(items) and total is not None and per_share is not None,
    }



def reported_buybacks(quarters, as_of, distributions, market_price):
    """Compare like-for-like windows ending at a reported quarter, never extend into Q4."""
    by_end = {}
    for q in quarters:
        end = parse_date(q.get("reported_share_buybacks_as_of_date"))
        if (end is not None and end <= as_of and q.get("reported_share_buybacks_quality") == "CVM_OFFICIAL_DFC_CON"
                and q.get("reported_share_buybacks_source_url")
                and amount(q.get("reported_share_buybacks_ytd_mbrl")) is not None):
            by_end[end] = q
    if not by_end:
        return {"status": "NOT_VERIFIED", "gross_mbrl": None}
    end = max(by_end)
    latest = by_end[end]
    ytd = amount(latest["reported_share_buybacks_ytd_mbrl"])
    previous_end = end.replace(year=end.year - 1)
    prior_ytd = by_end.get(previous_end)
    prior_fy = by_end.get(date(end.year - 1, 12, 31))
    ttm = None
    if end.month == 12:
        ttm = ytd
    elif prior_ytd and prior_fy:
        prior = amount(prior_ytd["reported_share_buybacks_ytd_mbrl"])
        fy = amount(prior_fy["reported_share_buybacks_ytd_mbrl"])
        if prior is not None and fy is not None and fy >= prior:
            ttm = ytd + fy - prior
    ytd_dist = _window(distributions, end.replace(month=1, day=1), end, market_price)
    ttm_dist = _window(distributions, previous_end + timedelta(days=1), end, market_price)
    def total(buyback, dist):
        gross = amount(dist["gross_mbrl"])
        return float(buyback + gross) if buyback is not None and gross is not None else None
    return {
        "status": "REPORTED_QUARTER", "gross_mbrl": float(ytd),
        "ttm_gross_mbrl": float(ttm) if ttm is not None else None,
        "as_of_date": end.isoformat(), "period": latest.get("period"),
        "source_url": latest["reported_share_buybacks_source_url"],
        "ytd_distributions_mbrl": ytd_dist["gross_mbrl"],
        "ttm_distributions_mbrl": ttm_dist["gross_mbrl"],
        "ytd_total_mbrl": total(ytd, ytd_dist),
        "ttm_total_mbrl": total(ttm, ttm_dist),
        "quarters": [
            {"period": q.get("period"), "date": d.isoformat(),
             "gross_mbrl": float(amount(q["reported_share_buybacks_mbrl"])) if amount(q.get("reported_share_buybacks_mbrl")) is not None else None,
             "ytd_mbrl": float(amount(q["reported_share_buybacks_ytd_mbrl"])),
             "source_url": q["reported_share_buybacks_source_url"]}
            for d, q in sorted(by_end.items(), reverse=True)
        ],
    }


def capital_allocation(rows, as_of_date, market_price, reported_ttm, quarters=()):
    as_of = parse_date(as_of_date)
    if as_of is None:
        return {"ready": False, "reason": "missing_date"}
    unique = {}
    for row in rows:
        key = row.get("external_action_id")
        if (not key or not row.get("source_url")
            or row.get("source_code") not in ("CVM", "BEMOBI_IR")
            or row.get("action_type") not in ("DIVIDEND", "JCP", "DISTRIBUTION")
            or parse_date(row.get("payment_date")) is None):
            continue
        announcement = parse_date(row.get("announcement_date"))
        if announcement is not None and announcement > as_of:
            continue
        unique.setdefault(key, row)
    # Mixed distributions may have been split into individually documented components.
    split_groups = {r.get("component_group") for r in unique.values()
                    if r.get("component_group") and r["action_type"] in ("DIVIDEND", "JCP")}
    clean = [r for r in unique.values()
             if not (r["action_type"] == "DISTRIBUTION" and r.get("component_group") in split_groups)]
    clean.sort(key=lambda r: (r["payment_date"], str(r["external_action_id"])), reverse=True)
    ytd = _window(clean, as_of.replace(month=1, day=1), as_of, market_price)
    try:
        previous_year = as_of.replace(year=as_of.year - 1)
    except ValueError:
        previous_year = as_of.replace(year=as_of.year - 1, day=28)
    start = previous_year + timedelta(days=1)
    ttm = _window(clean, start, as_of, market_price)
    earnings = amount(reported_ttm)
    total = amount(ttm["gross_mbrl"])
    ratio = float(total / earnings * 100) if total is not None and earnings and earnings > 0 else None
    events = []
    for row in clean:
        payment = parse_date(row["payment_date"])
        if payment < min(start, as_of.replace(month=1, day=1)):
            continue
        gross = amount(row.get("gross_total"))
        per_share = amount(row.get("gross_per_share"))
        events.append({
            "id": row["external_action_id"], "type": row["action_type"],
            "payment_date": row["payment_date"], "ex_date": row.get("ex_date"),
            "status": "PAYMENT_DATE_PASSED" if payment <= as_of else "SCHEDULED",
            "gross_mbrl": float(gross / 1_000_000) if gross is not None else None,
            "gross_per_share_brl": float(per_share) if per_share is not None else None,
            "source_url": row["source_url"], "source_code": row["source_code"],
        })
    return {
        "ready": True, "as_of_date": as_of.isoformat(), "ytd": ytd, "ttm": ttm,
        "observed_distribution_to_reported_ttm_pct": ratio,
        "reported_income_ttm_mbrl": float(earnings) if earnings is not None else None,
        "events": events, "coverage": "DOCUMENTED_ROWS_ONLY",
        "buybacks": reported_buybacks(quarters, as_of, clean, market_price),
    }
