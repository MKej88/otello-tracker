"""Date-gated indicative Bemobi valuation history, not archived point-in-time snapshots."""
from datetime import date, timedelta
from math import isfinite
from statistics import median


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if isfinite(result) else None


def day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def quarter(value):
    text = str(value or "")
    if len(text) != 4 or text[0] not in "1234" or text[1] != "Q" or not text[2:].isdigit():
        return None
    return int(text[2:]) * 4 + int(text[0]) - 1


def total(rows, field):
    numbers = [number(row.get(field)) for row in rows]
    return sum(numbers) if all(value is not None for value in numbers) else None


PRICE_SQL = """
    SELECT mp.trading_date, mp.price
    FROM market_prices mp JOIN instruments i ON i.id=mp.instrument_id
    JOIN sources s ON s.id=mp.source_id
    WHERE i.symbol='BMOB3' AND mp.price_type='CLOSE' AND s.code='B3'
      AND mp.trading_date BETWEEN ? AND ?
    ORDER BY mp.trading_date, mp.observed_at, mp.id
"""


def valuation_history(prices, quarters, ownership, anchors, end_date):
    end = day(end_date)
    if end is None:
        return {"points": [], "reason": "missing_price_date"}
    start = end - timedelta(days=365)
    # Strictly after publication/observation day: avoid look-ahead when time is absent.
    by_date = {}
    for row in prices:
        observed = day(row.get("trading_date"))
        price = number(row.get("price"))
        if observed is not None and start <= observed <= end and price is not None and price > 0:
            by_date[observed] = price

    points = []
    for observed, price in sorted(by_date.items()):
        available = {
            quarter(row.get("period")): row
            for row in quarters
            if quarter(row.get("period")) is not None and row.get("_source_url")
            and day(row.get("_published_date")) is not None
            and day(row.get("_published_date")) < observed
            and day(row.get("_as_of_date")) is not None
            and day(row.get("_as_of_date")) <= day(row.get("_published_date"))
        }
        latest = max(available, default=None)
        ttm = [available.get(index) for index in range(latest - 3, latest + 1)] if latest is not None else []
        eligible_shares = [
            row for row in ownership
            if row.get("_source_url") and day(row.get("_as_of_date")) is not None
            and day(row.get("_as_of_date")) < observed
            and (day(row.get("_published_date")) is None or day(row.get("_published_date")) < observed)
        ]
        holding = max(eligible_shares, key=lambda row: day(row.get("_as_of_date")), default=None)
        shares = number(holding.get("bemobi_total_shares")) if holding else None
        if holding and (observed - day(holding.get("_as_of_date"))).days > 180:
            shares = None
        cap = price * shares / 1_000_000 if shares is not None and shares > 0 else None
        pe = ev_ebitda = fcf_yield = None
        period = None
        if len(ttm) == 4 and all(row is not None for row in ttm) and cap is not None:
            period = ttm[-1]["period"]
            profit = total(ttm, "adjusted_net_income_mbrl")
            ebitda = total(ttm, "adjusted_ebitda_mbrl")
            cash = total(ttm, "adjusted_cash_generation_mbrl")
            pe = cap / profit if profit is not None and profit > 0 else None
            fcf_yield = 100 * cash / cap if cash is not None else None
            eligible_anchors = [
                row for row in anchors
                if row.get("period") == period and row.get("_source_url")
                and day(row.get("_published_date")) is not None
                and day(row.get("_published_date")) < observed
                and day(row.get("_as_of_date")) is not None
                and day(row.get("_as_of_date")) <= day(row.get("_published_date"))
            ]
            anchor = max(eligible_anchors, key=lambda row: day(row.get("_published_date")), default=None)
            debt = number(anchor.get("net_debt_mbrl")) if anchor else None
            ev_ebitda = (cap + debt) / ebitda if debt is not None and cap + debt > 0 and ebitda is not None and ebitda > 0 else None
        points.append({"date": observed.isoformat(), "period": period, "pe": pe, "ev_ebitda": ev_ebitda, "fcf_yield": fcf_yield})

    stats = {}
    for field in ("pe", "ev_ebitda", "fcf_yield"):
        valid = [row for row in points if row[field] is not None]
        stats[field] = {
            "count": len(valid),
            "first_date": valid[0]["date"] if valid else None,
            "last_date": valid[-1]["date"] if valid else None,
            "latest": valid[-1][field] if valid else None,
            "median": median(row[field] for row in valid) if valid else None,
        }
    return {"points": points, "stats": stats, "requested_from": start.isoformat(), "requested_to": end.isoformat()}
