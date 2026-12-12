"""Bounded replay of existing cash/NAV history after late source-backed movements."""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

from estimated_nav_history import ESTIMATED_NAV_CALCULATION_VERSION, _estimated_point
from estimated_nav_history_materialization import _write_point_and_remove_retry
from nav_refresh import (
    CORE_CALCULATION_VERSION, FULL_CALCULATION_VERSION, _BUYBACK_PERIOD_RE,
    refresh_daily_cash_if_dirty, refresh_core_nav_if_dirty, refresh_full_nav_if_dirty,
)

LOOKBACK_DAYS = 35
MAX_REPLAY_DAYS = 10
CENT = Decimal("0.01")


def _near(left, right):
    return left is not None and right is not None and abs(
        Decimal(str(left)) - Decimal(str(right))) <= CENT


def _expected_cumulative(movements, anchor, day):
    total = Decimal("0")
    for row in movements:
        movement_date = str(row["movement_date"])
        if not anchor < movement_date <= day:
            continue
        if row["movement_type"] == "OTELLO_BUYBACK":
            match = _BUYBACK_PERIOD_RE.search(str(row.get("description") or ""))
            if match and match.group(1) <= anchor < movement_date:
                continue
        total += Decimal(str(row["amount_nok"]))
    return total


def _point_cash(raw):
    for item in json.loads(raw):
        if item.get("key") == "cash":
            return Decimal(str(item["details"]["reported_cash_mnok"])) * 1000000
    raise ValueError("Missing materialized cash component")


def _needs_replay(row, movements):
    expected = _expected_cumulative(movements, row["period_start_date"], row["estimate_date"])
    cash = row["cash_nok"]
    if not _near(row["cumulative_known_movements_nok"], expected):
        return True
    if not _near(row["core_cash_nok"], cash) or not _near(row["full_cash_nok"], cash):
        return True
    raw = row.get("composition_json")
    if raw is not None:
        try:
            return not _near(_point_cash(raw), cash)
        except (ValueError, KeyError, TypeError, ArithmeticError):
            return True
    return False


async def repair_late_cash_history(repository, *, target_date: str):
    """Repair existing dated layers under the full-refresh writer lease only."""
    start = (date.fromisoformat(target_date) - timedelta(days=LOOKBACK_DAYS)).isoformat()
    existing = await repository.all(
        """SELECT c.estimate_date,c.period_start_date,c.cash_nok,c.cumulative_known_movements_nok,
          (SELECT n.cash_estimate_nok FROM nav_snapshots n
           WHERE n.nav_scope='CORE' AND n.calculation_version=?
           AND substr(n.as_of_at,1,10)=c.estimate_date ORDER BY n.as_of_at DESC,n.id DESC LIMIT 1) AS core_cash_nok,
          (SELECT n.cash_estimate_nok FROM nav_snapshots n
           WHERE n.nav_scope='FULL' AND n.calculation_version=?
           AND substr(n.as_of_at,1,10)=c.estimate_date ORDER BY n.as_of_at DESC,n.id DESC LIMIT 1) AS full_cash_nok,
          p.composition_json
          FROM cash_daily_estimates c
          LEFT JOIN estimated_nav_history_points p ON p.date=c.estimate_date AND p.calculation_version=?
          WHERE c.estimate_date BETWEEN ? AND ? AND c.quality='FORECAST_PARTIAL'
          AND c.period_start_date IS NOT NULL
          AND EXISTS (SELECT 1 FROM nav_snapshots n WHERE n.nav_scope='FULL'
              AND n.calculation_version=? AND substr(n.as_of_at,1,10)=c.estimate_date)
          ORDER BY c.estimate_date""",
        (CORE_CALCULATION_VERSION, FULL_CALCULATION_VERSION, ESTIMATED_NAV_CALCULATION_VERSION,
         start, target_date, FULL_CALCULATION_VERSION))
    if not existing:
        return {"status": "ok", "repaired": [], "candidate_count": 0}
    movements = await repository.all(
        """SELECT movement_date,movement_type,amount_nok,description FROM cash_movements
        WHERE movement_date>? AND movement_date<=? ORDER BY movement_date,id LIMIT 2001""",
        (min(row["period_start_date"] for row in existing), target_date))
    if len(movements) > 2000:
        return {"status": "partial", "reason": "movement_scan_limit", "repaired": []}
    candidates = [row["estimate_date"] for row in existing if _needs_replay(row, movements)]
    repaired, errors = [], []
    for day in candidates[:MAX_REPLAY_DAYS]:
        for name, refresh in (
            ("cash", refresh_daily_cash_if_dirty),
            ("core", refresh_core_nav_if_dirty),
            ("full", refresh_full_nav_if_dirty),
        ):
            result = await refresh(repository, day)
            if result.get("status") != "ok":
                errors.append({"date": day, "reason": name + "_not_ready"})
                break
        else:
            point = await _estimated_point(repository, day)
            if not point.get("ready"):
                errors.append({"date": day, "reason": "estimated_history_not_ready"})
                continue
            await _write_point_and_remove_retry(repository, day, point)
            repaired.append(day)
    return {"status": "partial" if errors or len(candidates) > MAX_REPLAY_DAYS else "ok",
            "candidate_count": len(candidates), "repaired": repaired, "errors": errors,
            "remaining": max(0, len(candidates) - MAX_REPLAY_DAYS)}
