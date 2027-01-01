"""Read-only reconciliation of a single dashboard snapshot, without I/O."""
from decimal import Decimal, InvalidOperation


def _number(row, key):
    value = Decimal(str(row[key]))
    if not value.is_finite() or abs(value) > 10**16 or value.as_tuple().exponent < -100:
        raise ValueError(key)
    return value


def _count(row, key):
    value = _number(row, key)
    if value < 0 or value != int(value):
        raise ValueError(key)
    return value


def check_nav(snapshot):
    failed = []
    missing = []

    def check(name, predicate):
        try:
            if not predicate():
                failed.append(name)
        except (KeyError, TypeError, ValueError, InvalidOperation, ZeroDivisionError):
            missing.append(name)

    summary = snapshot.get("summary")
    nav = snapshot.get("economic")
    if not isinstance(summary, dict) or not isinstance(nav, dict):
        return {"status": "incomplete", "failed": [], "missing": ["snapshot"]}
    if not summary.get("ready") or not nav.get("ready"):
        return {"status": "incomplete", "failed": [], "missing": ["snapshot"]}

    shares = summary.get("share_count")
    option = nav.get("option")
    million = Decimal(1000000)
    cent = Decimal("0.01")

    def outstanding():
        count = _count(nav, "shares_outstanding")
        if not count:
            raise ValueError("shares")
        return count

    def share_check():
        return (outstanding() == _count(summary, "shares_outstanding")
                == _count(shares, "outstanding_shares")
                == _count(shares, "total_shares") - _count(shares, "treasury_shares"))

    def holding_check():
        value = (_count(summary, "bemobi_shares") * _number(summary, "bmob3_price")
                 * _number(summary, "brl_nok"))
        return value > 0 and abs(value - million * _number(summary, "bemobi_value_mnok")) <= 1

    def settlement_check():
        after = _number(nav, "nav_per_share")
        before = _number(option, "nav_before_option_per_share_nok")
        payment = _count(option, "option_count") * max(0, after - _number(option, "strike_nok"))
        return (abs(payment - million * _number(option, "settlement_mnok")) <= 1
                and abs(before - payment / outstanding() - after) <= cent)

    def discount_check():
        price = _number(nav, "otec_price")
        per_share = _number(nav, "nav_per_share")
        if price <= 0 or per_share <= 0:
            raise ValueError("discount")
        return abs(100 * (1 - price / per_share) - _number(nav, "discount_pct")) <= cent

    check("date", lambda: bool(summary["as_of_date"]) and summary["as_of_date"] == nav["as_of_date"])
    check("shares", share_check)
    check("bemobi", holding_check)
    check("nav_per_share", lambda: abs(million * _number(nav, "nav_total_mnok") / outstanding()
                                       - _number(nav, "nav_per_share")) <= cent)
    check("option", settlement_check)
    check("discount", discount_check)
    return {"status": "mismatch" if failed else "incomplete" if missing else "ok",
            "failed": failed, "missing": missing}
