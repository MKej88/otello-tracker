"""Read-only lifecycle control for recent, officially ingested Bemobi distributions."""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

from cash_history_repair import _expected_cumulative
from nav_refresh import FULL_CALCULATION_VERSION, _receivable_actions, _receivable_for_day

LOOKBACK_DAYS = 35
CENT = Decimal("0.01")


def number(value):
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("nonfinite amount")
    return result


def near(a, b, tolerance=CENT):
    return abs(number(a) - number(b)) <= tolerance


def terms(action):
    announcement, record, ex, paid = (date.fromisoformat(action[k]) for k in
        ("announcement_date", "record_date", "ex_date", "payment_date"))
    gross = number(action["gross"])
    net = number(action["net_amount_per_share"])
    shares = number(action["holding_shares"])
    if not (announcement <= record < ex <= paid and
            gross > 0 and 0 < net <= gross and shares > 0 and
            shares == shares.to_integral_value() and action["currency"] == "BRL" and
            action.get("source_code") in {"BEMOBI_IR", "CVM"} and
            action.get("source_document_id") and action.get("source_sha256")):
        raise ValueError("invalid source, dates, holding or entitlement")
    if action["action_type"] == "JCP":
        rate = number(action["withholding_rate"])
        if not (0 < rate < 1 and action["tax_treatment"] == "PUBLISHED_NET"
                and near(net, gross * (1 - rate), Decimal("0.0000001"))):
            raise ValueError("unverified withholding")
    elif action["action_type"] == "DIVIDEND":
        if net != gross or action.get("withholding_rate") not in (None, "0", 0):
            raise ValueError("unsupported dividend withholding")
    else:
        raise ValueError("unsupported distribution type")
    return gross * shares, net * shares


def payment_errors(action, movements, target):
    gross, net = terms(action)
    paid = action["payment_date"]
    tax_id = "bemobi-withholding:" + action["external_action_id"]
    receipt = [m for m in movements if m["corporate_action_id"] == action["id"]]
    tax = [m for m in movements if m["external_movement_id"] == tax_id]
    errors = []
    if any(m["movement_date"] < paid for m in movements):
        errors.append("early_cash")
    # Historical reruns must not mistake later, correctly dated rows for premature cash.
    if target < paid:
        return errors
    if len(receipt) != 1 or len(tax) != int(net != gross) or len(movements) != 1 + int(net != gross):
        return errors + ["missing_duplicate_or_unlinked_payment"]
    try:
        fx = number(action["fx_rate"])
        if fx <= 0 or not (date.fromisoformat(paid) - timedelta(days=7)
                           <= date.fromisoformat(action["fx_date"]) <= date.fromisoformat(paid)):
            raise ValueError("invalid payment FX")
        expected = [(receipt[0], gross, "BEMOBI_" + action["action_type"])]
        if tax:
            expected.append((tax[0], net - gross, "TAX"))
        for row, amount, kind in expected:
            if not (row["movement_date"] == paid and row["movement_type"] == kind
                    and row["currency"] == "BRL" and row["source_document_id"] == action["source_document_id"]
                    and near(row["amount_original"], amount, Decimal("0.000001"))
                    and number(row["fx_rate_to_nok"]) == fx
                    and near(row["amount_nok"], amount * fx)):
                errors.append("payment_amount_or_provenance:" + kind)
    except (ValueError, ArithmeticError, TypeError, KeyError):
        errors.append("missing_or_invalid_payment_fx")
    return errors


def receivable_errors(row, expected, action_ids):
    if expected is None or row.get("receivable_components_json") is None:
        return ["receivable_evidence_missing"]
    amount, quality, components = expected
    actual = json.loads(row["receivable_components_json"])
    errors = []
    if not near(row["associated_receivable_nok"], amount) or row["receivable_quality"] != quality:
        errors.append("receivable_total_or_quality")
    if not near(sum((number(c["amount_nok"]) for c in actual), Decimal("0")), amount):
        errors.append("receivable_component_sum")
    for aid in action_ids:
        got = [c for c in actual if c["corporate_action_id"] == aid]
        want = [c for c in components if c["corporate_action_id"] == aid]
        if len(got) != len(want):
            errors.append(f"receivable_presence:{aid}")
        elif want:
            a, b = got[0], want[0]
            if not (near(a["amount_nok"], b["amount_nok"]) and
                    all(a.get(k) == b.get(k) for k in ("holding_shares", "brl_nok_date", "quality"))
                    and near(a["brl_nok"], b["brl_nok"], Decimal("0.00000001"))):
                errors.append(f"receivable_amount_or_fx:{aid}")
    return errors


async def reconcile_bemobi_distributions(repository, *, target_date: str, nav_date: str | None):
    """Check each recent official action; future milestones are not failures.

    Legacy actions without strict ingestion provenance are excluded from the action
    audit, but remain in aggregate receivable and cash bridge calculations.
    """
    start = (date.fromisoformat(target_date) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    actions = await repository.all(
        """SELECT ca.*, COALESCE(ca.gross_amount_per_share,ca.amount_per_share) AS gross,
          s.code AS source_code,d.content_sha256 AS source_sha256,
          h.shares AS holding_shares,fr.rate AS fx_rate,substr(fr.observed_at,1,10) AS fx_date
          FROM corporate_actions ca JOIN instruments i ON i.id=ca.issuer_instrument_id
          LEFT JOIN source_documents d ON d.id=ca.source_document_id LEFT JOIN sources s ON s.id=d.source_id
          LEFT JOIN bemobi_holdings h ON h.id=(SELECT x.id FROM bemobi_holdings x
            WHERE x.effective_from<=ca.ex_date AND (x.effective_to IS NULL OR x.effective_to>=ca.ex_date)
            ORDER BY x.effective_from DESC,x.id DESC LIMIT 1)
          LEFT JOIN fx_rates fr ON fr.id=(SELECT x.id FROM fx_rates x JOIN sources xs ON xs.id=x.source_id
            WHERE x.base_currency='BRL' AND x.quote_currency='NOK'
            AND substr(x.observed_at,1,10) BETWEEN date(ca.payment_date,'-7 days') AND ca.payment_date
            ORDER BY substr(x.observed_at,1,10) DESC,CASE xs.code WHEN 'NORGES_BANK' THEN 0 WHEN 'ECB' THEN 1 ELSE 5 END,
            x.observed_at DESC,x.id DESC LIMIT 1)
          WHERE i.symbol='BMOB3' AND ca.action_type IN ('JCP','DIVIDEND')
            AND (ca.announcement_date IS NULL OR ca.announcement_date<=?)
            AND (ca.payment_date IS NULL OR ca.payment_date>=?) ORDER BY ca.id LIMIT 101""",
        (target_date, start))
    if len(actions) > 100:
        return {"status": "partial", "reason": "action_scan_limit", "actions": []}
    selected = [a for a in actions if str(a.get("external_action_id") or "").startswith("bemobi-ir-distribution:")]
    counts = Counter((a["action_type"], a["ex_date"], a["payment_date"]) for a in actions)
    ids = Counter(a.get("external_action_id") for a in actions)
    failures, reports = [], []
    for a in selected:
        aid = a["id"]
        report = {"id": aid, "type": a["action_type"], "ex_date": a["ex_date"],
                  "payment_date": a["payment_date"], "source_document_id": a["source_document_id"]}
        try:
            gross, net = terms(a)
            report.update(gross_brl=str(gross), net_brl=str(net))
            if counts[(a["action_type"], a["ex_date"], a["payment_date"])] != 1 or ids[a["external_action_id"]] != 1:
                failures.append({"id": aid, "reason": "duplicate_action"})
            movements = await repository.all(
                """SELECT id,corporate_action_id,external_movement_id,movement_date,movement_type,
                          amount_original,amount_nok,currency,fx_rate_to_nok,source_document_id
                   FROM cash_movements WHERE corporate_action_id=? OR external_movement_id=?
                   OR (source_document_id=? AND movement_type IN ('BEMOBI_JCP','BEMOBI_DIVIDEND','TAX'))
                   ORDER BY id LIMIT 21""",
                (aid, "bemobi-withholding:" + a["external_action_id"], a["source_document_id"]))
            for reason in payment_errors(a, movements, target_date):
                failures.append({"id": aid, "reason": reason})
            report["stage"] = ("announced" if target_date < a["ex_date"] else
                               "receivable" if target_date < a["payment_date"] else "settlement_due")
            report["payment_fx_date"] = a["fx_date"] if target_date >= a["payment_date"] else None
        except (ValueError, ArithmeticError, TypeError, KeyError):
            failures.append({"id": aid, "reason": "invalid_or_missing_terms"})
        reports.append(report)

    checked_days = []
    if selected:
        if not nav_date:
            failures.append({"reason": "nav_date_missing"})
        else:
            days = await repository.all(
                """SELECT substr(n.as_of_at,1,10) AS day,n.cash_estimate_nok,n.other_net_assets_nok,
                    n.bemobi_value_nok,n.nav_total_nok,o.associated_receivable_nok,o.receivable_quality,
                    o.receivable_components_json,o.amount_nok AS ona_nok,
                    c.cash_nok,c.period_start_date,c.cumulative_known_movements_nok
                   FROM nav_snapshots n
                   LEFT JOIN other_net_assets_daily_estimates o ON o.estimate_date=substr(n.as_of_at,1,10)
                   LEFT JOIN cash_daily_estimates c ON c.estimate_date=substr(n.as_of_at,1,10)
                   WHERE n.nav_scope='FULL' AND n.calculation_version=?
                     AND substr(n.as_of_at,1,10) BETWEEN ? AND ?
                     AND n.id=(SELECT x.id FROM nav_snapshots x WHERE x.nav_scope='FULL'
                      AND x.calculation_version=n.calculation_version
                      AND substr(x.as_of_at,1,10)=substr(n.as_of_at,1,10)
                      ORDER BY x.as_of_at DESC,x.id DESC LIMIT 1)
                   ORDER BY day LIMIT 40""", (FULL_CALCULATION_VERSION, start, nav_date))
            if not any(r["day"] == nav_date for r in days):
                failures.append({"date": nav_date, "reason": "latest_full_nav_missing"})
            prepared = await _receivable_actions(repository)
            anchors = [r["period_start_date"] for r in days if r.get("period_start_date")]
            movements = await repository.all(
                """SELECT movement_date,movement_type,amount_nok,description FROM cash_movements
                   WHERE movement_date>? AND movement_date<=? ORDER BY movement_date,id LIMIT 2001""",
                (min(anchors), nav_date)) if anchors else []
            if len(movements) > 2000:
                failures.append({"reason": "cash_scan_limit"})
            else:
                action_ids = {a["id"] for a in selected}
                for row in days:
                    day = row["day"]
                    # Only dates from first recent announcement through latest NAV.
                    if not any(a.get("announcement_date") and a["announcement_date"] <= day for a in selected):
                        continue
                    checked_days.append(day)
                    try:
                        errors = receivable_errors(row, await _receivable_for_day(repository, day, prepared), action_ids)
                        if not near(row["cumulative_known_movements_nok"],
                                    _expected_cumulative(movements, row["period_start_date"], day)):
                            errors.append("cash_cumulative")
                        if not (near(row["cash_estimate_nok"], row["cash_nok"]) and
                                near(row["other_net_assets_nok"], row["ona_nok"]) and
                                near(row["nav_total_nok"], number(row["cash_nok"]) +
                                     number(row["ona_nok"]) + number(row["bemobi_value_nok"]))):
                            errors.append("full_nav_components")
                        failures.extend({"date": day, "reason": reason} for reason in errors)
                    except (ArithmeticError, ValueError, TypeError, KeyError):
                        failures.append({"date": day, "reason": "missing_or_invalid_nav_evidence"})
    return {"status": "partial" if failures else "ok", "target_date": target_date,
            "nav_date": nav_date, "actions": reports, "checked_days": checked_days,
            "legacy_actions_excluded": len(actions)-len(selected), "failure_count": len(failures),
            "failures": failures[:50], "policy": "modeled_entitlement_not_bank_confirmation"}
