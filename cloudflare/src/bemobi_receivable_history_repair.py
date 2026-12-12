"""Bounded replay of stale historical BMOB3 receivables and FULL NAV.

Use the same source-backed entitlement and dated FX as the ordinary NAV model.
Existing net receivables can become stale when historical FX is updated, just
as zero/gross receivables can become stale after late issuer notices.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

from bemobi_distribution_reconciliation import LOOKBACK_DAYS, near, receivable_errors
from estimated_nav_history import ESTIMATED_NAV_CALCULATION_VERSION, _estimated_point
from estimated_nav_history_materialization import _write_point_and_remove_retry
from nav_refresh import (
    FULL_CALCULATION_VERSION,
    _receivable_actions,
    _receivable_for_day,
    refresh_full_nav_if_dirty,
    refresh_other_net_assets_if_dirty,
)

MAX_REPLAY_DAYS = 10


def _mismatches(row, expectation, action_ids):
    try:
        errors = receivable_errors(row, expectation, action_ids)
        if not near(row["full_ona_nok"], row["ona_nok"]):
            errors.append("full_ona_mismatch")
        if row.get("composition_json") is not None:
            details = next((c["details"] for c in json.loads(row["composition_json"])
                            if c["key"] == "ona"), {})
            if not near(Decimal(str(details["reported_ona_mnok"])) * 1000000, row["ona_nok"]):
                errors.append("materialized_ona_mismatch")
        return errors
    except (ValueError, ArithmeticError, TypeError, KeyError):
        return ["invalid_stored_receivable"]


async def repair_late_bemobi_receivable_history(repository, *, target_date: str) -> dict:
    """Replay changed existing date layers under the full-refresh writer lease."""
    start = (date.fromisoformat(target_date) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    actions = await _receivable_actions(repository)
    eligible = [a for a in actions if a.get("source_document_id") is not None
                and a.get("ex_date") and a.get("payment_date")
                and a["payment_date"] >= start]
    if not eligible:
        return {"status": "ok", "repaired": [], "attempted": 0, "skipped": 0}
    action_ids = {a["id"] for a in eligible}
    existing = await repository.all(
        """SELECT o.estimate_date,o.associated_receivable_nok,o.receivable_quality,
                  o.receivable_components_json,o.amount_nok AS ona_nok,
                  n.other_net_assets_nok AS full_ona_nok,p.composition_json
           FROM other_net_assets_daily_estimates o
           JOIN nav_snapshots n ON substr(n.as_of_at,1,10)=o.estimate_date
             AND n.nav_scope='FULL' AND n.calculation_version=?
           LEFT JOIN estimated_nav_history_points p ON p.date=o.estimate_date
             AND p.calculation_version=?
           WHERE o.estimate_date BETWEEN ? AND ?
             AND n.id=(SELECT x.id FROM nav_snapshots x WHERE x.nav_scope='FULL'
                AND x.calculation_version=n.calculation_version
                AND substr(x.as_of_at,1,10)=o.estimate_date
                ORDER BY x.as_of_at DESC,x.id DESC LIMIT 1)
           ORDER BY o.estimate_date""",
        (FULL_CALCULATION_VERSION, ESTIMATED_NAV_CALCULATION_VERSION, start, target_date),
    )
    candidates, errors, repaired = [], [], []
    for row in existing:
        day = str(row["estimate_date"])
        expectation = await _receivable_for_day(repository, day, actions)
        if expectation is None:
            errors.append({"date": day, "reason": "missing_brl_nok"})
            continue
        mismatches = _mismatches(row, expectation, action_ids)
        if mismatches:
            candidates.append((day, expectation, mismatches, row['associated_receivable_nok']))

    for day, expectation, mismatches, previous in candidates[:MAX_REPLAY_DAYS]:
        ona = await refresh_other_net_assets_if_dirty(repository, day)
        if ona.get("status") != "ok":
            errors.append({"date": day, "reason": "ona_not_ready",
                           "detail": str(ona.get("reason") or "")[:120]})
            continue
        verified = await repository.first(
            """SELECT associated_receivable_nok,receivable_quality,receivable_components_json
               FROM other_net_assets_daily_estimates WHERE estimate_date=? LIMIT 1""", (day,))
        try:
            still_wrong = receivable_errors(verified or {}, expectation, action_ids)
        except (ValueError, ArithmeticError, TypeError, KeyError):
            still_wrong = ["invalid_stored_receivable"]
        if still_wrong:
            errors.append({"date": day, "reason": "ona_receivable_mismatch",
                           "checks": still_wrong})
            continue
        full = await refresh_full_nav_if_dirty(repository, day)
        if full.get("status") != "ok":
            errors.append({"date": day, "reason": "full_nav_not_ready",
                           "detail": str(full.get("reason") or "")[:120]})
            continue
        point = await _estimated_point(repository, day)
        if not point.get("ready"):
            errors.append({"date": day, "reason": "estimated_history_not_ready",
                           "detail": str(point.get("reason") or "")[:120]})
            continue
        await _write_point_and_remove_retry(repository, day, point)
        amount, quality, components = expectation
        repaired.append({"date": day, "receivable_nok": format(amount, "f"),
                         "quality": quality, "action_ids": sorted(c["corporate_action_id"]
                                                                   for c in components),
                         "original_mismatches": mismatches, "previous_receivable_nok": previous,
                         "full_nav_status": full["status"], "materialized_history": True})
    remaining = max(0, len(candidates) - MAX_REPLAY_DAYS)
    return {"status": "partial" if errors or remaining else "ok",
            "lookback_start": start, "target_date": target_date,
            "attempted": len(candidates), "remaining": remaining,
            "repaired": repaired, "errors": errors}
