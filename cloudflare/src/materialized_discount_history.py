from __future__ import annotations

import asyncio
import json
from datetime import date
from time import perf_counter
from typing import Any

try:
    from .discount_history import discount_history
    from .estimated_nav_history import ESTIMATED_NAV_CALCULATION_VERSION
    from .historical_investment_attribution import apply_historical_life360_change_split
    from .life360_nav import life360_market_value
except ImportError:
    from discount_history import discount_history
    from estimated_nav_history import ESTIMATED_NAV_CALCULATION_VERSION
    from historical_investment_attribution import apply_historical_life360_change_split
    from life360_nav import life360_market_value

PERIOD_CACHE_VERSION = f"{ESTIMATED_NAV_CALCULATION_VERSION}:NAV_PERIODS_V4"
PERIOD_CACHE_KEY_PREFIX = "materialized_discount_period"
PERIOD_MAX_POINTS = 72
_FIXED_PERIOD_DAYS = {
    "1m": 31,
    "3m": 92,
    "6m": 183,
    "1y": 365,
    "3y": 1095,
}
PERIOD_KEYS = ("1m", "3m", "6m", "ytd", "1y", "3y")


def _cache_key(period_key: str) -> str:
    return f"{PERIOD_CACHE_KEY_PREFIX}:{PERIOD_CACHE_VERSION}:{period_key}"


def _period_key(*, days: int, max_points: int, year_to_date: bool) -> str | None:
    if int(max_points) != PERIOD_MAX_POINTS:
        return None
    if year_to_date:
        return "ytd"
    normalized_days = int(days)
    for key, period_days in _FIXED_PERIOD_DAYS.items():
        if normalized_days == period_days:
            return key
    return None


_LATEST_HISTORY_SQL = """
    SELECT MAX(date) AS max_date
    FROM estimated_nav_history_points
    WHERE calculation_version=? AND quality='VALID'
"""


def _history_date(row: dict[str, Any] | None) -> str | None:
    return str((row or {}).get("max_date") or "").strip() or None


async def _latest_history_date(repository) -> str | None:
    row = await repository.first(_LATEST_HISTORY_SQL, (ESTIMATED_NAV_CALCULATION_VERSION,))
    return _history_date(row)


def _ytd_days(latest_history_date: str) -> int:
    current = date.fromisoformat(latest_history_date)
    return max(30, (current - date(current.year, 1, 1)).days + 1)


def _period_specs(latest_history_date: str) -> tuple[tuple[str, int, bool], ...]:
    return (
        ("1m", 31, False),
        ("3m", 92, False),
        ("6m", 183, False),
        ("ytd", _ytd_days(latest_history_date), True),
        ("1y", 365, False),
        ("3y", 1095, False),
    )


async def _enrich_life360_period(repository, payload: dict[str, Any]) -> dict[str, Any]:
    """Make source-backed Life360 net effect available for every investor preset."""
    estimated = payload.get("estimated") if isinstance(payload, dict) else None
    change = estimated.get("change") if isinstance(estimated, dict) else None
    if not isinstance(change, dict) or not change.get("ready"):
        return payload

    start_date = str(change.get("resolved_start") or "").strip()
    current_date = str(change.get("current_date") or "").strip()
    if not start_date or not current_date:
        return payload

    start_state, current_state = await asyncio.gather(
        life360_market_value(repository, as_of_date=start_date),
        life360_market_value(repository, as_of_date=current_date),
    )
    if not apply_historical_life360_change_split(change, start_state, current_state):
        change["life360_period_attribution_status"] = {
            "ready": False,
            "start_reason": start_state.get("reason"),
            "current_reason": current_state.get("reason"),
        }
    else:
        change["life360_period_attribution_status"] = {
            "ready": True,
            "start_date": start_state.get("as_of_date"),
            "current_date": current_state.get("as_of_date"),
        }
    return payload


def _decode_entry(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    try:
        entry = json.loads(str(row.get("value") or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(entry, dict):
        return None
    payload = entry.get("payload")
    if not isinstance(payload, dict):
        return None
    entry["updated_at"] = row.get("updated_at")
    return entry


async def _load_period_snapshot(
    repository, period_key: str
) -> tuple[str | None, dict[str, Any] | None]:
    # Read both values in one D1 snapshot. Keep the date even on a cache miss.
    row = await repository.first(
        f"""SELECT history.max_date, state.value, state.updated_at
            FROM ({_LATEST_HISTORY_SQL}) AS history
            LEFT JOIN runtime_state AS state ON state.key=?""",
        (ESTIMATED_NAV_CALCULATION_VERSION, _cache_key(period_key)),
    )
    return _history_date(row), _decode_entry(row)


async def _load_entries(repository) -> dict[str, dict[str, Any]]:
    cache_keys = tuple(_cache_key(period_key) for period_key in PERIOD_KEYS)
    placeholders = ",".join("?" for _ in cache_keys)
    rows = await repository.all(
        f"SELECT key, value, updated_at FROM runtime_state WHERE key IN ({placeholders})",
        cache_keys,
    )

    entries: dict[str, dict[str, Any]] = {}
    period_by_cache_key = dict(zip(cache_keys, PERIOD_KEYS, strict=True))
    for row in rows:
        period_key = period_by_cache_key.get(str(row.get("key") or ""))
        entry = _decode_entry(row)
        if period_key is not None and entry is not None:
            entries[period_key] = entry
    return entries


async def _write_entry(
    repository,
    *,
    period_key: str,
    days: int,
    year_to_date: bool,
    source_date: str,
    payload: dict[str, Any],
) -> None:
    value = json.dumps(
        {
            "period_key": period_key,
            "days": int(days),
            "year_to_date": bool(year_to_date),
            "max_points": PERIOD_MAX_POINTS,
            "source_date": source_date,
            "calculation_version": PERIOD_CACHE_VERSION,
            "payload": payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    await repository.run(
        """INSERT INTO runtime_state(key, value, updated_at)
           VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
           ON CONFLICT(key) DO UPDATE SET
               value=excluded.value,
               updated_at=excluded.updated_at""",
        (_cache_key(period_key), value),
    )


async def materialize_discount_periods(
    repository, *, period_keys: tuple[str, ...] = PERIOD_KEYS,
    shared_economic_reference: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Precompute selected periods using the unchanged period-specific calculation."""
    if not period_keys or len(set(period_keys)) != len(period_keys) or any(
        key not in PERIOD_KEYS for key in period_keys
    ):
        raise ValueError("Invalid NAV period selection")
    latest_history_date = await _latest_history_date(repository)
    if latest_history_date is None:
        return {
            "status": "skipped",
            "reason": "materialized_history_not_ready",
            "written": 0,
            "periods": [],
            "failures": [],
        }

    written: list[str] = []
    failures: list[dict[str, Any]] = []
    period_timings: dict[str, float] = {}
    reference = (shared_economic_reference or {}).get("reference")
    can_reuse = (
        (shared_economic_reference or {}).get("source_date") == latest_history_date
        and isinstance(reference, dict)
        and reference.get("ready") is True
    )
    reused_periods: list[str] = []
    reference_for_next = None
    for period_key, days, year_to_date in _period_specs(latest_history_date):
        if period_key not in period_keys:
            continue
        started = perf_counter()
        print(f"NAV period cache: {period_key} started", flush=True)
        try:
            payload = await discount_history(
                repository,
                days=days,
                max_points=PERIOD_MAX_POINTS,
                year_to_date=year_to_date,
                **({"current_economic_reference": reference} if can_reuse else {}),
            )
            payload = await _enrich_life360_period(repository, payload)
        except Exception as exc:
            failures.append(
                {
                    "period_key": period_key,
                    "reason": str(exc)[:500] or type(exc).__name__,
                    "error_type": type(exc).__name__,
                }
            )
            continue

        estimated = payload.get("estimated") if isinstance(payload, dict) else None
        estimated_to = str((estimated or {}).get("to") or "").strip()
        if not isinstance(estimated, dict) or not estimated.get("ready"):
            failures.append(
                {
                    "period_key": period_key,
                    "reason": (estimated or {}).get("reason") or "estimated_period_not_ready",
                }
            )
            continue
        if estimated_to != latest_history_date:
            failures.append(
                {
                    "period_key": period_key,
                    "reason": "estimated_period_not_current",
                    "expected_source_date": latest_history_date,
                    "actual_source_date": estimated_to or None,
                }
            )
            continue

        await _write_entry(
            repository,
            period_key=period_key,
            days=days,
            year_to_date=year_to_date,
            source_date=latest_history_date,
            payload=payload,
        )
        written.append(period_key)
        if can_reuse:
            reused_periods.append(period_key)
        current = payload.get("current_economic")
        if isinstance(current, dict) and current.get("ready") is True:
            # Only the compact public projection, never SQL rows or large history.
            reference_for_next = {"source_date": latest_history_date, "reference": dict(current)}
        period_timings[period_key] = round((perf_counter() - started) * 1000, 1)
        print(f"NAV period cache: {period_key} completed ({period_timings[period_key]} ms)", flush=True)
        # Do not retain the previous period payload while building the next.
        del payload, estimated

    return {
        "status": "ok" if not failures and len(written) == len(period_keys) else "partial",
        "source_date": latest_history_date,
        "calculation_version": PERIOD_CACHE_VERSION,
        "written": len(written),
        "periods": written,
        "failures": failures,
        "timings_ms": period_timings,
        "economic_reference_reused_periods": reused_periods,
        "economic_reference_for_next": reference_for_next,
    }


async def materialized_discount_history(
    repository,
    *,
    days: int = 365,
    max_points: int = 600,
    year_to_date: bool = False,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Serve a nightly precomputed preset when fresh, otherwise preserve live fallback.

    Diagnostics contain only allow-listed timings and fixed reason codes.
    Neither the payload nor financial values are changed.
    """
    lookup_started = perf_counter()
    period_key = _period_key(
        days=days,
        max_points=max_points,
        year_to_date=year_to_date,
    )
    miss_reason = "non_preset"
    if period_key is not None:
        latest_history_date, entry = await _load_period_snapshot(repository, period_key)
        if (
            latest_history_date is not None
            and entry is not None
            and entry.get("source_date") == latest_history_date
            and entry.get("calculation_version") == PERIOD_CACHE_VERSION
        ):
            if diagnostics is not None:
                diagnostics.update(
                    cache="hit",
                    reason="none",
                    lookup_ms=(perf_counter() - lookup_started) * 1000,
                    fallback_ms=0.0,
                )
            return dict(entry["payload"])
        if latest_history_date is None:
            miss_reason = "no_history"
        elif entry is None:
            miss_reason = "missing_entry"
        elif entry.get("source_date") != latest_history_date:
            miss_reason = "date_mismatch"
        else:
            miss_reason = "version_mismatch"

    if diagnostics is not None:
        diagnostics.update(
            cache="fallback",
            reason=miss_reason,
            lookup_ms=(perf_counter() - lookup_started) * 1000,
        )
    fallback_started = perf_counter()
    try:
        payload = await discount_history(
            repository,
            days=days,
            max_points=max_points,
            year_to_date=year_to_date,
        )
        return await _enrich_life360_period(repository, payload)
    finally:
        if diagnostics is not None:
            diagnostics["fallback_ms"] = (perf_counter() - fallback_started) * 1000

async def materialized_nav_period_bundle(repository) -> dict[str, Any]:
    """Return every precomputed NAV period in one small payload for instant UI switching."""
    latest_history_date = await _latest_history_date(repository)
    if latest_history_date is None:
        return {
            "ready": False,
            "reason": "materialized_history_not_ready",
            "periods": {},
            "missing_periods": list(PERIOD_KEYS),
            "calculation_version": PERIOD_CACHE_VERSION,
        }

    periods: dict[str, Any] = {}
    updated_at_values: list[str] = []
    missing: list[str] = []
    entries = await _load_entries(repository)
    for period_key in PERIOD_KEYS:
        entry = entries.get(period_key)
        if (
            entry is None
            or entry.get("source_date") != latest_history_date
            or entry.get("calculation_version") != PERIOD_CACHE_VERSION
        ):
            missing.append(period_key)
            continue
        payload = entry.get("payload") or {}
        estimated = payload.get("estimated") if isinstance(payload, dict) else None
        if not isinstance(estimated, dict) or not estimated.get("ready"):
            missing.append(period_key)
            continue
        periods[period_key] = estimated
        if entry.get("updated_at"):
            updated_at_values.append(str(entry["updated_at"]))

    return {
        "ready": not missing,
        "source_date": latest_history_date,
        "calculation_version": PERIOD_CACHE_VERSION,
        "calculated_at": max(updated_at_values) if updated_at_values else None,
        "periods": periods,
        "missing_periods": missing,
    }
