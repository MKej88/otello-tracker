"""Aktiv Bemobi web-orkestrering for Cloudflare Full Workflow.

Offisiell Bemobi IR oppdateres daglig. Q3-forventninger fra XP og BTG sjekkes
daglig fram til resultatet foreligger; øvrige sekundærkilder roteres. Årsmodeller kommer fra
kildeverifisert offentlig meglerresearch og hentes ikke fra anonyme aggregatorer.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Awaitable, Callable

from bemobi_cvm_post_result import refresh_cvm_financials_after_new_result
from bemobi_distribution_ingestion import refresh_official_distributions
from bemobi_distribution_sync import sync_confirmed_bemobi_distribution_cash
from bemobi_ir_refresh import sync_bemobi_ir
from bemobi_agenda import refresh_agenda
from bemobi_public_previews import sync_q3_previews
from bemobi_research_discovery import sync_research_discovery
from bemobi_web_refresh import (
    BEMOBI_ANALYST_URL,
    BEMOBI_OWNERSHIP_URL,
    sync_latest_result_release,
    sync_xp_preview,
)

_SECONDARY_REFRESH_SLOTS = ("result_release", "xp_preview")


def _secondary_refresh_slot(target_date: str) -> str:
    """Spread CPU-heavier secondary web sources deterministically across nights."""
    ordinal = date.fromisoformat(target_date).toordinal()
    return _SECONDARY_REFRESH_SLOTS[ordinal % len(_SECONDARY_REFRESH_SLOTS)]


def _scheduled_skip(slot: str, active_slot: str) -> dict[str, Any]:
    return {
        "status": "skipped",
        "reason": "rotating_cpu_budget",
        "slot": slot,
        "active_slot": active_slot,
        "rows_written": 0,
    }


def _broker_models_status() -> dict[str, Any]:
    """Broker models are source-specific facts, not a nightly scraped aggregate."""
    return {
        "status": "skipped",
        "reason": "source_specific_public_broker_models",
        "rows_written": 0,
    }


def _ir_fetcher_with_url_context(
    fetcher: Callable[..., Awaitable[Any]] | None,
) -> Callable[..., Awaitable[Any]]:
    """Add the exact Bemobi IR URL to transport/HTTP failures for diagnostics."""

    async def wrapped(url: str, **kwargs):
        try:
            if fetcher is None:
                from workers import fetch as workers_fetch

                response = await workers_fetch(url, **kwargs)
            else:
                response = await fetcher(url, **kwargs)
        except Exception as exc:
            raise RuntimeError(
                f"Bemobi IR fetch feilet for {url}: {type(exc).__name__}: {exc}"
            ) from exc

        status = int(getattr(response, "status", 0) or 0)
        if not bool(getattr(response, "ok", False)):
            raise RuntimeError(
                f"Bemobi IR fetch feilet for {url}: HTTP {status or 'unknown'}"
            )
        return response

    return wrapped


def _ir_failed_url(exc: Exception) -> str | None:
    """Resolve a useful source URL also for parser failures raised after a successful fetch."""
    text = str(exc)
    if BEMOBI_OWNERSHIP_URL in text:
        return BEMOBI_OWNERSHIP_URL
    if BEMOBI_ANALYST_URL in text:
        return BEMOBI_ANALYST_URL

    lowered = text.lower()
    if "eier" in lowered or "ownership" in lowered:
        return BEMOBI_OWNERSHIP_URL
    if "analyt" in lowered:
        return BEMOBI_ANALYST_URL
    return None


async def _ensure_consensus_event(
    repository,
    *,
    result_refresh: dict[str, Any],
    target_date: str,
) -> int:
    """Create a data-backed history shell for a newly ingested result, without inventing broker data."""
    if result_refresh.get("status") != "ok" or not result_refresh.get("period"):
        return 0
    period = str(result_refresh["period"])
    existing = await repository.first(
        "SELECT id FROM bemobi_consensus_events WHERE period=? LIMIT 1",
        (period,),
    )
    if existing is not None:
        return 0

    fact = await repository.first(
        """
        SELECT published_date, source_name, source_url, source_document_id
        FROM bemobi_investor_facts
        WHERE fact_type='RESULT' AND fact_key=?
        LIMIT 1
        """,
        (period,),
    )
    if fact is None or not fact.get("published_date"):
        return 0

    model_revision = {
        "status": "WAITING_FOR_PUBLIC_POST_REPORT_MODEL",
        "broker": "XP",
        "before_date": None,
        "after_date": None,
        "target_before_brl": None,
        "target_after_brl": None,
        "source_url": fact.get("source_url"),
        "checked_date": target_date,
        "note": (
            "Ny rapport er registrert. Trackeren venter på en kildeverifisert offentlig "
            "etterrapport-modell før kursmål eller estimatrevisjon fylles inn."
        ),
        "estimate_revisions": [],
    }
    await repository.run(
        """
        INSERT INTO bemobi_consensus_events(
            period, result_date, result_source, result_source_url,
            model_revision_json, quality, notes, source_document_id
        ) VALUES (?, ?, ?, ?, ?, 'AUTO_RESULT_HISTORY', ?, ?)
        """,
        (
            period,
            str(fact["published_date"])[:10],
            str(fact.get("source_name") or "Bemobi/CVM"),
            fact.get("source_url"),
            json.dumps(
                model_revision,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ),
            "Opprettet automatisk fra kildebelagt RESULT-faktum; brokerrevisjon fylles ikke uten kilde.",
            fact.get("source_document_id"),
        ),
    )
    return 1


def _result_release_needs_attention(
    result: dict[str, Any], *, has_last_good: bool
) -> bool:
    """A routine between-quarter parse gap is not a production failure.

    A known newer unparseable report must still alert, even with old facts.
    """
    if result.get("status") != "not_available":
        return False
    return not (
        result.get("reason") == "result_documents_not_parseable"
        and has_last_good
    )


async def refresh_bemobi_web(
    repository,
    *,
    target_date: str,
    archive_bucket=None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    """Refresh core Bemobi IR and source-specific public broker material."""
    ir_failed = False
    try:
        ir = await sync_bemobi_ir(
            repository,
            target_date=target_date,
            archive_bucket=archive_bucket,
            fetcher=_ir_fetcher_with_url_context(fetcher),
        )
    except Exception as exc:
        ir_failed = True
        ir = {
            "status": "not_available",
            "reason": "official_ir_refresh_failed",
            "error": str(exc)[:700],
            "error_type": type(exc).__name__,
            "failed_url": _ir_failed_url(exc),
            "last_good_preserved": True,
            "rows_written": 0,
        }

    # The nightly official IR feed was refreshed by the caller. Convert fully
    # validated shareholder notices into actions before cash and NAV updates.
    try:
        distribution_ingestion = await refresh_official_distributions(
            repository, target_date=target_date, fetcher=fetcher,
            archive_bucket=archive_bucket,
        )
    except Exception as exc:
        distribution_ingestion = {
            "status": "error",
            "reason": "official_distribution_ingestion_failed",
            "error": str(exc)[:500],
            "rows_written": 0,
        }

    try:
        distribution_cash = await sync_confirmed_bemobi_distribution_cash(
            repository,
            target_date=target_date,
        )
    except Exception as exc:
        distribution_cash = {
            "status": "error",
            "reason": "confirmed_distribution_cash_sync_failed",
            "error": str(exc)[:700],
            "error_type": type(exc).__name__,
            "rows_written": 0,
            "rows_updated": 0,
        }

    analyst_coverage = (
        ir.get("analyst_coverage")
        if isinstance(ir.get("analyst_coverage"), dict)
        else {}
    )
    best_effort_warnings: list[dict[str, Any]] = []
    if analyst_coverage.get("status") == "not_available":
        best_effort_warnings.append(
            {
                "source": "analyst_coverage",
                "status": "not_available",
                "reason": analyst_coverage.get("reason"),
                "error": analyst_coverage.get("error"),
                "failed_url": analyst_coverage.get("failed_url"),
            }
        )

    active_slot = _secondary_refresh_slot(target_date)
    result: dict[str, Any] = _scheduled_skip("result_release", active_slot)
    broker_models = _broker_models_status()
    # Optional research discovery is bounded and does not gate financial ingestion.
    research_discovery = {"status": "skipped", "reason": "custom_web_fetcher", "rows_written": 0}
    if fetcher is None:
        try:
            research_discovery = await sync_research_discovery(repository, target_date=target_date)
        except Exception as exc:
            research_discovery = {"status": "degraded", "error": str(exc)[:500], "rows_written": 0}
    xp: dict[str, Any] = _scheduled_skip("xp_preview", active_slot)
    post_result_cvm: dict[str, Any] = {
        "status": "skipped",
        "reason": "no_new_result",
        "rows_written": 0,
    }
    event_rows = 0

    # Check issuer results every night. The source is a cheap, persisted IR
    # document index; limiting this to alternating nights delayed earnings.
    result = await sync_latest_result_release(
        repository,
        target_date=target_date,
        archive_bucket=archive_bucket,
        fetcher=fetcher,
        live_cvm=True,
    )
    event_rows = await _ensure_consensus_event(
        repository, result_refresh=result, target_date=target_date,
    )
    if event_rows:
        result = {**result, "consensus_event_rows_written": event_rows}
    if result.get("status") == "ok" and result.get("period"):
        if fetcher is None:
            try:
                post_result_cvm = await refresh_cvm_financials_after_new_result(
                    repository, target_date=target_date, period=str(result["period"]),
                )
            except Exception as exc:
                post_result_cvm = {
                    "status": "error",
                    "reason": "post_result_cvm_refresh_failed",
                    "error": str(exc)[:700], "rows_written": 0,
                }
        else:
            post_result_cvm = {
                "status": "skipped", "reason": "custom_web_fetcher",
                "rows_written": 0,
            }
    if active_slot != "result_release":
        xp = {"status": "skipped", "reason": "checked_by_daily_q3_watch", "rows_written": 0}

    # Q3 previews are checked every night, including official-result nights.
    q3_previews = await sync_q3_previews(
        repository, target_date=target_date, archive_bucket=archive_bucket, fetcher=fetcher,
    )
    if q3_previews.get("status") != "skipped":
        xp = q3_previews["xp_preview"]
    btg = q3_previews.get("btg_preview") or {"status": "skipped", "reason": "q3_watch_not_pending", "rows_written": 0}

    if active_slot == "xp_preview" and q3_previews.get("status") == "skipped":
        xp = await sync_xp_preview(
            repository,
            target_date=target_date,
            archive_bucket=archive_bucket,
            fetcher=fetcher,
        )

    secondary_warnings = [
        {
            "source": name,
            "status": str(item.get("status") or "unknown"),
            "reason": item.get("reason"),
            "error": item.get("error"),
        }
        for name, item in (("result_release", result), ("xp_preview", xp), ("btg_preview", btg))
        if item.get("status") == "not_available"
    ]
    if btg.get("discovery_status") == "degraded":
        best_effort_warnings.append({
            "source": "btg_preview_discovery", "status": "not_available",
            "reason": "index_discovery_incomplete", "error": "; ".join(btg.get("discovery_errors") or []),
        })
    if post_result_cvm.get("status") in {"error", "partial"}:
        best_effort_warnings.append(
            {
                "source": "post_result_cvm_financials",
                "status": str(post_result_cvm.get("status")),
                "reason": post_result_cvm.get("reason"),
                "error": post_result_cvm.get("error"),
            }
        )

    agenda = await refresh_agenda(repository, target_date=target_date, fetcher=fetcher)
    if agenda.get("status") != "ok":
        best_effort_warnings.append(
            {
                "source": "agenda",
                "status": str(agenda.get("status") or "unknown"),
                "reason": agenda.get("reason"),
                "error": agenda.get("error"),
            }
        )
    # No new parseable quarterly document is expected on most trading days.
    # Match the UI's last-good policy while keeping genuinely newer, broken
    # result documents visible as failures.
    last_good_result = False
    if (
        result.get("status") == "not_available"
        and result.get("reason") == "result_documents_not_parseable"
    ):
        previous = await repository.first(
            "SELECT 1 AS found FROM bemobi_investor_facts "
            "WHERE fact_type='RESULT' LIMIT 1"
        )
        last_good_result = previous is not None
        if last_good_result:
            result = {**result, "last_good_preserved": True}
    result_release_degraded = _result_release_needs_attention(
        result, has_last_good=last_good_result
    )
    if last_good_result:
        secondary_warnings = [
            item for item in secondary_warnings
            if item["source"] != "result_release"
        ]
    distribution_degraded = (
        distribution_cash.get("status") not in {"ok", "skipped"}
        or distribution_ingestion.get("status") not in {"ok", "skipped"}
    )
    non_blocking_degraded = (
        ir_failed and not result_release_degraded and not distribution_degraded
    )
    rows_written = (
        sum(int(item.get("rows_written") or 0) for item in (ir, result, xp, btg))
        + event_rows
        + int(post_result_cvm.get("rows_written") or 0)
        + int(distribution_ingestion.get("rows_written") or 0)
        + int(distribution_cash.get("rows_written") or 0)
        + int(distribution_cash.get("rows_updated") or 0)
        + int(agenda.get("rows_written") or 0)
        + int(research_discovery.get("rows_written") or 0)
    )
    return {
        "status": "partial"
        if (ir_failed or result_release_degraded or distribution_degraded)
        else "ok",
        "rows_written": rows_written,
        "ir": ir,
        "agenda": agenda,
        "distribution_ingestion": distribution_ingestion,
        "distribution_cash": distribution_cash,
        "result_release": result,
        "post_result_cvm_financials": post_result_cvm,
        "consensus": broker_models,
        "broker_models": broker_models,
        "research_discovery": research_discovery,
        "xp_preview": xp,
        "btg_preview": btg,
        "q3_preview_watch": q3_previews,
        "secondary_status": "degraded" if secondary_warnings else "ok",
        "secondary_warnings": secondary_warnings,
        "best_effort_status": "degraded" if best_effort_warnings else "ok",
        "best_effort_warnings": best_effort_warnings,
        "non_blocking_degraded": non_blocking_degraded,
        "result_release_expected_gap": last_good_result,
        "active_secondary_slot": active_slot,
        "secondary_refresh_max_delay_days": len(_SECONDARY_REFRESH_SLOTS) - 1,
        "policy": "ownership-core-confirmed-distribution-cash-analyst-best-effort-result-release-health-public-broker-models-xp-last-good-preserved",
    }
