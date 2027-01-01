from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

try:
    from .fast_refresh_diagnostic import public_fast_refresh_warning
    from .nav_quality_policy import _dashboard_quality_reasons, _expected_between_reports
    from .nightly_trigger import (
        NIGHTLY_GRACE,
        nightly_due_at,
        nightly_is_overdue,
        nightly_target_date,
    )
    from .dashboard_hot_snapshot import dashboard_hot_snapshot_status
    from .fx_freshness import expected_norges_bank_date, norges_bank_fx_coverage
    from .after_oslo_fx import fx_close_movement
    from .bemobi_after_oslo import latest_oslo_close, iso, timestamp
except ImportError:
    from fast_refresh_diagnostic import public_fast_refresh_warning
    from nav_quality_policy import _dashboard_quality_reasons, _expected_between_reports
    from nightly_trigger import (
        NIGHTLY_GRACE,
        nightly_due_at,
        nightly_is_overdue,
        nightly_target_date,
    )
    from dashboard_hot_snapshot import dashboard_hot_snapshot_status
    from fx_freshness import expected_norges_bank_date, norges_bank_fx_coverage
    from after_oslo_fx import fx_close_movement
    from bemobi_after_oslo import latest_oslo_close, iso, timestamp

FULL_JOB = "cloudflare_full_refresh"
FAST_JOB = "cloudflare_fast_refresh"
WRITER_LOCK_KEY = "cloudflare_refresh_writer_lock"
FULL_NAV_CALCULATION_VERSION = "full-market-nav-daily-v2"
CORE_NAV_CALCULATION_VERSION = "core-market-nav-daily-v1"
FAST_MAX_AGE = timedelta(minutes=90)
FULL_MAX_AGE = timedelta(hours=36)
FAST_RUNNING_MAX_AGE = timedelta(minutes=90)
FULL_RUNNING_MAX_AGE = timedelta(hours=4)
PUBLIC_SOURCE_CODES = (
    "NORGES_BANK",
    "YAHOO_FINANCE",
    "B3",
    "CVM",
    "BEMOBI_IR",
    "NEWSWEB",
    "EURONEXT",
)


def _metadata(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    raw = row.get("metadata_json")
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_object(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _active_writer_owner(
    lock_row: dict[str, Any] | None, *, now: datetime
) -> str | None:
    if not lock_row or not lock_row.get("value"):
        return None
    token = str(lock_row["value"])
    owner, separator, expires_text = token.rpartition("|")
    if not separator or not owner:
        return None
    expires_at = _parse_timestamp(expires_text)
    if expires_at is None or expires_at <= now:
        return None
    return owner


def _job_freshness(
    row: dict[str, Any] | None,
    *,
    now: datetime,
    completed_max_age: timedelta,
    running_max_age: timedelta,
) -> dict[str, Any]:
    if not row:
        return {"stale": True, "age_minutes": None, "reason": "missing"}

    status = str(row.get("status") or "MISSING").upper()
    timestamp = _parse_timestamp(
        row.get("started_at")
        if status == "RUNNING"
        else row.get("finished_at") or row.get("started_at")
    )
    if timestamp is None:
        return {"stale": True, "age_minutes": None, "reason": "missing_timestamp"}

    age = max(timedelta(0), now - timestamp)
    limit = running_max_age if status == "RUNNING" else completed_max_age
    stale = age > limit
    return {
        "stale": stale,
        "age_minutes": int(age.total_seconds() // 60),
        "reason": (
            "running_too_long"
            if stale and status == "RUNNING"
            else "too_old" if stale else None
        ),
    }


def _public_preflight_warnings(
    preflight: dict[str, Any],
    *,
    target_date: Any = None,
) -> list[dict[str, str]]:
    """Expose only curated, non-sensitive explanations for known preflight warnings."""
    raw_warnings = preflight.get("warnings")
    if not isinstance(raw_warnings, list):
        return []

    target_year = str(target_date or "")[:4]
    public_warnings: list[dict[str, str]] = []
    for warning in raw_warnings:
        if not isinstance(warning, dict):
            continue
        code = str(warning.get("name") or "").strip()
        details = warning.get("details")
        safe_details = details if isinstance(details, dict) else {}

        if code == "bemobi_cvm_current_year":
            period = (
                f" for {target_year}"
                if target_year.isdigit() and len(target_year) == 4
                else ""
            )
            message = f"Bemobi / CVM: Ingen CVM-dokumenter funnet{period}."
        elif code == "dashboard_quality":
            reasons = _dashboard_quality_reasons(safe_details)
            if not reasons and _expected_between_reports(safe_details):
                continue
            if reasons:
                message = "Dashboardkvalitet: " + " ".join(reasons)
            else:
                message = "Dashboardkvalitet: Nattkontrollen registrerte en kvalitetsadvarsel."
        elif code == "buyback_forecast_current_state":
            message = "Tilbakekjøpsprognose: Prognosemotoren er ikke klar i gjeldende tilstand."
        else:
            # Unknown checks may contain arbitrary upstream details. Keep those private.
            continue

        public_warnings.append({"code": code, "message": message})

    return public_warnings


def _job_payload(
    row: dict[str, Any] | None,
    *,
    now: datetime,
    completed_max_age: timedelta,
    running_max_age: timedelta,
) -> dict[str, Any]:
    freshness = _job_freshness(
        row,
        now=now,
        completed_max_age=completed_max_age,
        running_max_age=running_max_age,
    )
    if not row:
        return {
            "available": False,
            "status": "MISSING",
            "started_at": None,
            "finished_at": None,
            "records_written": 0,
            "error_message": None,
            "has_error": False,
            "target_date": None,
            **freshness,
        }
    metadata = _metadata(row)
    raw_source_health = metadata.get("source_health")
    source_health = raw_source_health if isinstance(raw_source_health, dict) else {}
    raw_preflight = metadata.get("preflight")
    preflight = raw_preflight if isinstance(raw_preflight, dict) else {}
    public_warnings = (
        _public_preflight_warnings(
            preflight,
            target_date=metadata.get("target_date"),
        )
        if preflight
        else []
    )
    return {
        "available": True,
        "status": row.get("status"),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "records_written": int(row.get("records_written") or 0),
        # Keep arbitrary upstream exception text out of the public API. Detailed errors remain
        # available through the authenticated GitHub/Cloudflare diagnostics workflow.
        "error_message": None,
        "has_error": bool(row.get("error_message")),
        "target_date": metadata.get("target_date"),
        "source_health": {
            code: str(source_health[code]).upper()
            for code in PUBLIC_SOURCE_CODES
            if code in source_health
        },
        "preflight": (
            {
                "ready": bool(preflight.get("ready")),
                "blocker_count": len(preflight.get("blockers") or []),
                "warning_count": len(public_warnings),
                "warnings": public_warnings,
            }
            if preflight
            else None
        ),
        **freshness,
    }


def _public_translation_progress(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Expose only bounded counters from the latest completed fast job.

    A document's part counts are progress from its trace, not proof that the
    final PDF has been published. Never forward document text, URLs or errors.
    """
    if not row or row.get("status") not in ("SUCCESS", "PARTIAL") or not row.get("finished_at"):
        return None
    steps = _metadata(row).get("steps")
    translation = steps.get("bemobi_translation") if isinstance(steps, dict) else None
    if not isinstance(translation, dict):
        return None

    def counter(value: Any, maximum: int = 1_000_000) -> int | None:
        return value if type(value) is int and 0 <= value <= maximum else None

    queue = translation.get("queue")
    counts = {}
    if isinstance(queue, dict):
        for key in ("pending", "processing", "failed", "exhausted", "overdue", "historical_pending", "retry_pending"):
            value = counter(queue.get(key))
            if value is not None:
                counts[key] = value

    documents = []
    seen = set()
    diagnostics = translation.get("diagnostics")
    for item in diagnostics[:20] if isinstance(diagnostics, list) else []:
        if not isinstance(item, dict):
            continue
        document_id = counter(item.get("document_id"), 2**53 - 1)
        source = item.get("source")
        outcome = item.get("outcome")
        if (not document_id or document_id in seen
                or source not in ("CVM", "BEMOBI_IR")
                or outcome not in ("progress", "ready", "reused", "not_required", "error")):
            continue
        seen.add(document_id)
        total = counter(item.get("parts_total"), 120)
        saved = counter(item.get("parts_saved"), 120)
        reused = counter(item.get("parts_reused"), 120)
        done = None
        if total and saved is not None and reused is not None and saved + reused <= total:
            done = saved + reused
        documents.append({
            "document_id": document_id,
            "source": source,
            "outcome": outcome,
            "parts_completed": done,
            "parts_total": total if done is not None else None,
        })
    if not counts and not isinstance(diagnostics, list):
        return None
    return {"queue": counts, "documents": documents}


def _guard_orphaned_full_job(
    payload: dict[str, Any],
    row: dict[str, Any] | None,
    lock_row: dict[str, Any] | None,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Do not expose RUNNING when its full-refresh writer lease is gone or expired."""
    if not row or str(row.get("status") or "").upper() != "RUNNING":
        return payload
    target_date = str(payload.get("target_date") or "").strip()
    owner = _active_writer_owner(lock_row, now=now)
    if target_date and owner and owner.startswith(f"full:{target_date}:"):
        return payload
    return {
        **payload,
        "status": "FAILED",
        "stale": True,
        "reason": "writer_lease_inactive",
        "has_error": True,
    }


async def _latest_jobs(repository):
    # Keep two bounded index seeks, but read both jobs in one D1 request.
    rows = await repository.all(
        """
        SELECT id, job_name, started_at, finished_at, status,
               records_written, error_message, metadata_json
        FROM job_runs
        WHERE id IN (
            (SELECT id FROM job_runs WHERE job_name=? ORDER BY id DESC LIMIT 1),
            (SELECT id FROM job_runs WHERE job_name=? ORDER BY id DESC LIMIT 1)
        )
        """,
        (FULL_JOB, FAST_JOB),
    )
    by_name = {row["job_name"]: row for row in rows}
    return by_name.get(FULL_JOB), by_name.get(FAST_JOB)


async def _latest_norges_bank_health(repository) -> dict[str, Any] | None:
    return await repository.first("""
        SELECT sh.checked_at, sh.status, sh.error_message, sh.metadata_json
        FROM source_health sh
        JOIN sources s ON s.id=sh.source_id
        WHERE s.code='NORGES_BANK'
        ORDER BY sh.id DESC
        LIMIT 1
        """)


async def _writer_lock(repository) -> dict[str, Any] | None:
    return await repository.first(
        "SELECT value, updated_at FROM runtime_state WHERE key=? LIMIT 1",
        (WRITER_LOCK_KEY,),
    )


async def _missed_nightly_run(
    repository, full: dict[str, Any], *, now: datetime,
) -> bool:
    if now < nightly_due_at(now) + NIGHTLY_GRACE:
        return nightly_is_overdue(full.get("started_at"), now=now)

    target_date = nightly_target_date(now)
    if full.get("target_date") == target_date:
        # A current attempt has its own status and freshness, including failures.
        return False
    if not full["available"]:
        return True

    # The latest job can be a backfill even when the nightly date already succeeded.
    # Job start times are UTC and the data date cannot be later than the run date.
    completed = await repository.first(
        """SELECT id FROM job_runs INDEXED BY idx_job_runs_name_time
           WHERE job_name=? AND started_at>=? AND status='SUCCESS'
             AND CASE WHEN json_valid(metadata_json)
                      THEN json_extract(metadata_json, '$.target_date') END=?
           LIMIT 1""",
        (FULL_JOB, target_date, target_date),
    )
    return completed is None


async def _current_dashboard_quality(repository) -> dict[str, Any]:
    """Read the latest NAV quality cheaply, without rebuilding the full dashboard summary."""
    full = await repository.first(
        """
        SELECT full_row.as_of_at, full_row.status, full_row.components_json, full_row.quality_notes,
               core.components_json AS core_components_json
        FROM (
            SELECT as_of_at, status, components_json, quality_notes
            FROM nav_snapshots
            WHERE calculation_version=? AND nav_scope='FULL'
            ORDER BY as_of_at DESC, id DESC LIMIT 1
        ) AS full_row
        LEFT JOIN nav_snapshots core ON core.id = (
            SELECT candidate.id FROM nav_snapshots candidate
            WHERE candidate.as_of_at=full_row.as_of_at
              AND candidate.calculation_version=? AND candidate.nav_scope='CORE'
            ORDER BY candidate.id DESC LIMIT 1
        )
        """,
        (FULL_NAV_CALCULATION_VERSION, CORE_NAV_CALCULATION_VERSION),
    )
    if full is None:
        return {
            "available": False,
            "status": "MISSING",
            "data_status": "MISSING",
            "as_of_date": None,
            "reasons": [],
        }

    full_components = _json_object(full.get("components_json"))
    core_components = _json_object(full.get("core_components_json"))
    cash = (
        core_components.get("cash")
        if isinstance(core_components.get("cash"), dict)
        else {}
    )
    otec = (
        core_components.get("otec")
        if isinstance(core_components.get("otec"), dict)
        else {}
    )
    ona = (
        full_components.get("other_net_assets")
        if isinstance(full_components.get("other_net_assets"), dict)
        else {}
    )
    option = (
        ona.get("option_liability")
        if isinstance(ona.get("option_liability"), dict)
        else {}
    )
    data_status = str(full.get("status") or "UNKNOWN").upper()
    details = {
        "data_status": data_status,
        "cash_quality": cash.get("quality"),
        "cash_calibration_quality": cash.get("calibration_quality"),
        "share_count_quality": otec.get("share_count_quality"),
        "ona_quality": ona.get("quality"),
        "receivable_quality": ona.get("receivable_quality"),
        "option_quality": option.get("quality"),
        "quality_notes": full.get("quality_notes"),
    }
    reasons = _dashboard_quality_reasons(details)
    public_status = "DEGRADED" if reasons else "OK"
    return {
        "available": True,
        "status": public_status,
        "data_status": data_status,
        "as_of_date": str(full.get("as_of_at") or "")[:10] or None,
        "reasons": reasons,
        "model_information": ([
            "Bemobi-fordringen er estimert netto etter dokumenterte utdelingsvilkår. Otellos faktiske skattebehandling er ikke bekreftet før rapportavstemming."
        ] if details.get("receivable_quality") == "ESTIMATED_NET" else []),
    }



# Never include arbitrary provider error strings in the public runtime-status API.
OSLO_FX_CAPTURE_REASONS = frozenset({
    "fx_disabled_or_not_approved", "outside_reference_window",
    "already_captured", "upstream_error",
    "observation_not_near_oslo_close", "missing_sanity_reference",
    "deviation_from_official_rate", "provider_error", "awaiting_closer_reference",
})
OSLO_FX_ERROR_TYPES = frozenset({
    "ValueError", "TypeError", "RuntimeError", "TimeoutError",
    "OSError", "JSONDecodeError", "OverflowError",
})
OSLO_FX_MOVEMENT_REASONS = frozenset({
    "missing_oslo_close_fx_reference", "invalid_oslo_close_fx_reference",
    "missing_fx_after_oslo_close", "invalid_latest_fx",
})


async def _oslo_close_fx_quality(repository, *, now: datetime) -> dict[str, Any]:
    """Report a bounded, source-safe diagnostic for the latest Oslo close."""
    close = latest_oslo_close(now)
    movement, attempt_row = await asyncio.gather(
        fx_close_movement(repository, close, now, include_history=False),
        repository.first(
            "SELECT value, updated_at FROM runtime_state WHERE key=?",
            ("brlnok_oslo_capture_last_result",),
        ),
    )
    capture: dict[str, Any] = {}
    checked_at = _parse_timestamp((attempt_row or {}).get("updated_at"))
    if checked_at and checked_at.date() == close.date():
        capture = _json_object(attempt_row.get("value"))
    capture_reason = capture.get("reason")
    capture_reason = (capture_reason if capture_reason in OSLO_FX_CAPTURE_REASONS
                      else None)
    raw_error_type = capture.get("error_type")
    error_type = (raw_error_type if raw_error_type in OSLO_FX_ERROR_TYPES
                  else None)
    provider_observed = timestamp(capture.get("observed_at"))
    movement_reason = movement.get("reason")
    reason = (movement_reason if movement_reason in OSLO_FX_MOVEMENT_REASONS
              else None)
    if movement.get("ready"):
        status = "OK"
        reason = None
    elif now < close + timedelta(minutes=35):
        status = "WAITING"
    elif reason == "missing_fx_after_oslo_close" and now < close + timedelta(minutes=65):
        status = "WAITING"
    else:
        status = "DEGRADED"
    return {
        "status": status,
        "reason": reason,
        "capture_reason": capture_reason or (
            "capture_not_recorded" if status == "DEGRADED" and not capture and reason == "missing_oslo_close_fx_reference" else None
        ),
        "capture_error_type": error_type,
        "capture_observed_at": iso(provider_observed) if provider_observed else None,
        "capture_checked_at": iso(checked_at) if capture else None,
        "oslo_close_at": iso(close),
        "reference_at": movement.get("reference_at"),
        "latest_at": movement.get("latest_at"),
    }


async def runtime_status_summary(
    repository,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    current = (now or datetime.now(UTC)).astimezone(UTC)
    (
        (full_row, fast_row),
        writer_lock,
        norges_bank_health,
        fx,
        hot_snapshot,
        dashboard_quality,
        oslo_close_fx,
    ) = await asyncio.gather(
        _latest_jobs(repository),
        _writer_lock(repository),
        _latest_norges_bank_health(repository),
        norges_bank_fx_coverage(repository),
        dashboard_hot_snapshot_status(repository, now=current),
        _current_dashboard_quality(repository),
        _oslo_close_fx_quality(repository, now=current),
    )

    full = _job_payload(
        full_row,
        now=current,
        completed_max_age=FULL_MAX_AGE,
        running_max_age=FULL_RUNNING_MAX_AGE,
    )
    full = _guard_orphaned_full_job(full, full_row, writer_lock, now=current)
    if await _missed_nightly_run(repository, full, now=current):
        full.update(stale=True, reason="missed_daily_run")
    fast = _job_payload(
        fast_row,
        now=current,
        completed_max_age=FAST_MAX_AGE,
        running_max_age=FAST_RUNNING_MAX_AGE,
    )
    if fast_row:
        fast["secondary_warning"] = public_fast_refresh_warning(
            fast_row, now=current, max_age=FAST_MAX_AGE,
        )
        fast["translation_progress"] = _public_translation_progress(fast_row)
    expected_fx_date = expected_norges_bank_date(current)
    latest_common_date = fx.get("latest_common_date")
    fx_current = (
        latest_common_date is not None and str(latest_common_date) >= expected_fx_date
    )

    health_status = str((norges_bank_health or {}).get("status") or "MISSING").upper()
    full_status = str(full.get("status") or "MISSING").upper()
    fast_status = str(fast.get("status") or "MISSING").upper()

    ready = bool(full.get("available") and fast.get("available") and latest_common_date)
    if not ready:
        status = "DOWN"
    elif (
        not fx_current
        or bool(full.get("stale"))
        or bool(fast.get("stale"))
        or not bool(hot_snapshot.get("valid"))
        or hot_snapshot.get("nav_crosscheck", {}).get("status") == "mismatch"
        or full_status in {"FAILED", "PARTIAL"}
        or fast_status in {"FAILED", "PARTIAL"}
        or health_status in {"DOWN", "DEGRADED"}
    ):
        status = "DEGRADED"
    else:
        status = "OK"

    return {
        "ready": ready,
        "status": status,
        "checked_at": current.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "full_refresh": full,
        "fast_refresh": fast,
        "hot_snapshot": hot_snapshot,
        "dashboard_quality": dashboard_quality,
        "oslo_close_fx": oslo_close_fx,
        "norges_bank": {
            "status": health_status,
            "checked_at": (norges_bank_health or {}).get("checked_at"),
            "error_message": None,
            "has_error": bool((norges_bank_health or {}).get("error_message")),
        },
        "fx": {
            **fx,
            "expected_date": expected_fx_date,
            "current": fx_current,
        },
    }
