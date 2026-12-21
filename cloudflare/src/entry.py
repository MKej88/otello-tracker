from __future__ import annotations

import hashlib
import json
import sys
import types
from time import perf_counter
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from workers import WorkflowEntrypoint, WorkerEntrypoint

import oslo_calendar

_src_package = sys.modules.get("src")
if _src_package is None:
    _src_package = types.ModuleType("src")
    _src_package.__path__ = []
    sys.modules["src"] = _src_package
sys.modules.setdefault("src.oslo_calendar", oslo_calendar)

from app import app  # noqa: E402
from worker_timing import append_worker_timing  # noqa: E402
from snapshot_drill import R2SnapshotDrillWorkflow  # noqa: E402,F401

FULL_REFRESH_LOCK_TTL_SECONDS = 3 * 60 * 60
OSLO_TZ = ZoneInfo("Europe/Oslo")


def _event_value(event, key: str):
    try:
        return event[key]
    except (KeyError, TypeError):
        return None


def _nested_value(value, key: str):
    if value is None:
        return None
    try:
        return value[key]
    except (KeyError, TypeError):
        return None


def _workflow_payload(event):
    """Normalize Cloudflare Workflow payloads from bindings and REST-created instances.

    The REST create-instance API accepts ``params`` as a JSON-encoded string. Depending on
    runtime shape, Python Workers can therefore receive ``event.payload`` as either a mapping
    or that JSON string. Keep manual verification deterministic by accepting both forms.
    """
    payload = _event_value(event, "payload")
    if payload is None:
        payload = _event_value(event, "params")
    if isinstance(payload, str):
        try:
            decoded = json.loads(payload)
        except json.JSONDecodeError:
            return None
        return decoded if isinstance(decoded, dict) else None
    return payload


def _workflow_target_date(event) -> str:
    payload = _workflow_payload(event)
    explicit = _nested_value(payload, "target_date")
    if explicit:
        return datetime.fromisoformat(str(explicit)).date().isoformat()

    schedule = _event_value(event, "schedule")
    scheduled_ms = _nested_value(schedule, "scheduledTime")
    if scheduled_ms is not None:
        scheduled_day = datetime.fromtimestamp(float(scheduled_ms) / 1000, tz=UTC).date()
        return (scheduled_day - timedelta(days=1)).isoformat()
    return datetime.now(UTC).astimezone(OSLO_TZ).date().isoformat()


def _workflow_trigger(event) -> str:
    schedule = _event_value(event, "schedule")
    cron = _nested_value(schedule, "cron")
    return f"workflow_schedule:{cron}" if cron else (
        _nested_value(_workflow_payload(event), "trigger") or "workflow_manual"
    )


def _workflow_instance_key(event) -> str:
    """Return a stable, non-sensitive key unique to one Cloudflare Workflow instance.

    Cloudflare exposes ``instanceId`` on every Workflow event. The writer-lock owner must use
    this instance identity rather than only target date/trigger; otherwise two manual runs on
    the same day can be mistaken for the same lock owner and write concurrently.
    """
    instance_id = _event_value(event, "instanceId")
    if instance_id is None:
        try:
            instance_id = getattr(event, "instanceId")
        except (AttributeError, TypeError):
            instance_id = None
    if instance_id is None or not str(instance_id).strip():
        raise RuntimeError("Cloudflare Workflow event missing instanceId")
    return hashlib.sha256(str(instance_id).encode("utf-8")).hexdigest()[:20]


def _history_year_windows(start_date: str, end_date: str) -> list[tuple[str, str]]:
    """Split a one-time historical rebuild into bounded Workflow steps by calendar year."""
    current = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if current > end:
        return []
    windows: list[tuple[str, str]] = []
    while current <= end:
        year_end = min(date(current.year, 12, 31), end)
        windows.append((current.isoformat(), year_end.isoformat()))
        current = year_end + timedelta(days=1)
    return windows


def _aggregate_history_rebuild(chunks: list[dict]) -> dict:
    failures = []
    largest_changes = []
    repository_metrics = []
    cash_anchors_updated = 0
    cash_movements_updated = 0
    for chunk in chunks:
        failures.extend(chunk.get("failures") or [])
        largest_changes.extend(chunk.get("largest_changes") or [])
        metrics = chunk.get("repository")
        if metrics:
            repository_metrics.append(metrics)
        normalization = chunk.get("cash_normalization") or {}
        cash_anchors_updated += int(normalization.get("cash_anchors_updated") or 0)
        cash_movements_updated += int(normalization.get("cash_movements_updated") or 0)

    largest_changes.sort(key=lambda item: float(item.get("absolute_change_nok") or 0), reverse=True)
    ok = all(chunk.get("status") == "ok" for chunk in chunks)
    return {
        "status": "ok" if ok else "partial",
        "chunks": len(chunks),
        "from": chunks[0].get("from") if chunks else None,
        "to": chunks[-1].get("to") if chunks else None,
        "dates_seen": sum(int(chunk.get("dates_seen") or 0) for chunk in chunks),
        "full_dates_seen": sum(int(chunk.get("full_dates_seen") or 0) for chunk in chunks),
        "dates_changed": sum(int(chunk.get("dates_changed") or 0) for chunk in chunks),
        "dates_unchanged": sum(int(chunk.get("dates_unchanged") or 0) for chunk in chunks),
        "dates_not_ready": sum(int(chunk.get("dates_not_ready") or 0) for chunk in chunks),
        "largest_changes": largest_changes[:10],
        "failures": failures[:25],
        "cash_normalization": {
            "cash_anchors_updated": cash_anchors_updated,
            "cash_movements_updated": cash_movements_updated,
        },
        "repository_chunks": repository_metrics,
        "fx_policy": "NORGES_BANK_DIRECT_NOK_PREFERRED_ECB_FALLBACK",
    }


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        # The first clock starts at Python fetch entry, not during the
        # Cloudflare/Pyodide isolate boot that happens before Python is called.
        entered_at = perf_counter()
        import_started = perf_counter()
        import asgi

        asgi_import_ms = (perf_counter() - import_started) * 1000
        asgi_started = perf_counter()
        response = await asgi.fetch(app, request.js_object, self.env)
        asgi_ms = (perf_counter() - asgi_started) * 1000

        # Append to FastAPI's existing Server-Timing; preserve body and all
        # existing headers, and do not change the HTTP caching semantics.
        return append_worker_timing(
            response,
            fetch_ms=(perf_counter() - entered_at) * 1000,
            asgi_import_ms=asgi_import_ms,
            asgi_ms=asgi_ms,
        )

    async def scheduled(self, controller, env, ctx):
        from scheduled import run_scheduled, run_after_oslo_close_refresh, AFTER_OSLO_CLOSE_CRONS
        from nightly_trigger import FULL_REFRESH_CRON, FAST_REFRESH_CRON, ensure_nightly_refresh
        from repository import D1Repository

        bindings = env if env is not None else self.env
        cron = str(controller.cron)
        now = datetime.fromtimestamp(float(controller.scheduledTime) / 1000, tz=UTC)
        from bemobi_after_oslo import REFERENCE_CRONS, run_reference_capture

        if cron == "4-28/3,34-58/3 * 21-23 12 *":
            if now.year != 2026:
                return
            from bemobi_document_translation import resume_fragment_tick
            from performance_repository import PerformanceD1WriteRepository
            return await resume_fragment_tick(PerformanceD1WriteRepository(bindings.DB), bindings)

        if cron in REFERENCE_CRONS:
            from after_oslo_fx import run_fx_close_capture
            try:
                return await run_reference_capture(bindings.DB, now=now)
            finally:
                # Same Oslo-close reference window, independent of B3 outcome.
                # EXR is polled only until a validated near-close quote is frozen.
                try:
                    await run_fx_close_capture(
                        bindings.DB,
                        now=now,
                        enabled=str(getattr(bindings, "EXR_MARKET_FX_ENABLED", "false")).lower() == "true",
                        approved=str(getattr(bindings, "EXR_DATA_LICENSE_APPROVED", "false")).lower() == "true",
                        api_key=getattr(bindings, "EXCHANGERATE_DEV_API_KEY", None),
                    )
                except Exception as exc:
                    # Keep Bemobi independent; never silently lose FX capture failures.
                    print("Oslo close FX capture failed: " + now.isoformat() + " " + type(exc).__name__)
        if cron in AFTER_OSLO_CLOSE_CRONS:
            return await run_after_oslo_close_refresh(
                bindings.DB,
                now=now,
                exr_enabled=str(getattr(bindings, "EXR_MARKET_FX_ENABLED", "false")).lower() == "true",
                exr_license_approved=str(getattr(bindings, "EXR_DATA_LICENSE_APPROVED", "false")).lower() == "true",
                exr_api_key=getattr(bindings, "EXCHANGERATE_DEV_API_KEY", None),
            )
        if cron == FULL_REFRESH_CRON:
            return await ensure_nightly_refresh(
                D1Repository(bindings.DB), bindings.FULL_REFRESH, now=now
            )
        result = await run_scheduled(
            bindings.DB,
            cron=cron,
            archive_bucket=bindings.SOURCE_ARCHIVE,
            scheduled_time_ms=controller.scheduledTime,
            exr_enabled=str(getattr(bindings, "EXR_MARKET_FX_ENABLED", "false")).lower() == "true",
            exr_license_approved=str(getattr(bindings, "EXR_DATA_LICENSE_APPROVED", "false")).lower() == "true",
            exr_api_key=getattr(bindings, "EXCHANGERATE_DEV_API_KEY", None),
            translation_ai=getattr(bindings, "AI", None),
            translation_model=getattr(bindings, "BEMOBI_TRANSLATION_MODEL", None),
        )
        if cron == FAST_REFRESH_CRON:
            # Run after the fast writer lock is released. A missed 03:35 firing
            # is recovered on the next half-hour tick, even after a redeploy.
            result["nightly_trigger"] = await ensure_nightly_refresh(
                D1Repository(bindings.DB), bindings.FULL_REFRESH, now=now
            )
            # This optional source is isolated from the locked fast writer and
            # the nightly trigger. Failures never change the core job outcome.
            from brazil_b3_indices import refresh_optional, refresh_slot
            if refresh_slot(now):
                try:
                    from repository import D1WriteRepository
                    result["brazil_b3_indices"] = await refresh_optional(
                        D1WriteRepository(bindings.DB), now=now
                    )
                    print("Brazil B3 index refresh: " + result["brazil_b3_indices"]["status"])
                except Exception:
                    print("Brazil B3 index refresh: unavailable")
        return result


class FullRefreshWorkflow(WorkflowEntrypoint):
    """Durable full refresh protected from concurrent fast-path writes."""

    async def run(self, event, step):
        # Worker cron owns nightly startup. A lingering native schedule must be harmless.
        if _workflow_trigger(event).startswith("workflow_schedule:"):
            return {
                "status": "SKIPPED",
                "reason": "legacy_schedule_disabled",
                "target_date": _workflow_target_date(event),
            }

        from b3_full_refresh import (
            BMOB3_VOLUME_HISTORY_BATCH_SIZE,
            BMOB3_VOLUME_HISTORY_SESSIONS,
            backfill_bmob3_volume_history,
            refresh_bmob3_close,
        )
        from bemobi_receivable_history_repair import repair_late_bemobi_receivable_history
        from cash_history_repair import repair_late_cash_history
        from bemobi_distribution_reconciliation import reconcile_bemobi_distributions
        from bemobi_web_refresh_runtime import refresh_bemobi_web
        from bemobi_document_translation import (
            DEFAULT_WORKERS_AI_MODEL,
            WorkersAIProvider,
            run_translation_queue,
        )
        from cvm_full_refresh import refresh_bemobi_cvm
        from bemobi_ir_news import refresh_ir_news
        from full_refresh import (
            MAX_HISTORY_MATERIALIZATION_BATCHES,
            error_result,
            finish_full_refresh,
            merge_bemobi_ir_news_health,
            materialize_history_batch,
            materialize_history_period,
            summarize_history_periods,
            preflight,
            refresh_nav,
            start_full_refresh,
            summarize_history_materialization,
        )
        from materialized_discount_history import PERIOD_KEYS
        from fx_history_rebuild import rebuild_existing_nav_with_norges_bank
        from job_lock import (
            acquire_refresh_lock, release_workflow_refresh_lock, renew_workflow_refresh_lock,
        )
        from repository import D1WriteRepository
        from life360_market_data import refresh_life360_market_data
        from newsweb_pdf_refresh import enrich_newsweb_buybacks_if_due
        from newsweb_reconciliation import reconcile_newsweb
        from norges_bank_full_refresh import refresh_norges_bank_fx
        from otec_workflow_recovery import ensure_otec_eod
        from otello_report_ingestion import process_pending_otello_reports
        from performance_repository import PerformanceD1WriteRepository
        from r2_snapshot import archive_d1_snapshot
        from status_email import send_full_refresh_status_email
        from nightly_trigger import completed_nightly_job

        target_date = _workflow_target_date(event)
        trigger = _workflow_trigger(event)
        source_results = {}
        lock_owner = f"full:{target_date}:{_workflow_instance_key(event)}"

        @step.do(
            "acquire full refresh writer lock",
            config={"retries": {"limit": 8, "delay": "1 minute"}, "timeout": "2 minutes"},
        )
        async def lock_step():
            repository = PerformanceD1WriteRepository(self.env.DB)
            result = await acquire_refresh_lock(
                repository,
                owner=lock_owner,
                ttl_seconds=FULL_REFRESH_LOCK_TTL_SECONDS,
            )
            if not result.get("acquired"):
                raise RuntimeError(
                    "refresh writer lock held by "
                    f"{result.get('held_by')} until {result.get('expires_at')}"
                )
            return result

        lock_result = await lock_step()
        lock_token = lock_result.get("token")

        async def renew_lock(checkpoint: str):
            nonlocal lock_token
            current_token = lock_token

            @step.do(
                f"renew full refresh writer lock {checkpoint}",
                config={"retries": {"limit": 3, "delay": "5 seconds"}, "timeout": "2 minutes"},
            )
            async def renew_step():
                repository = D1WriteRepository(self.env.DB)
                result = await renew_workflow_refresh_lock(
                    repository,
                    current_token,
                    owner=lock_owner,
                    ttl_seconds=FULL_REFRESH_LOCK_TTL_SECONDS,
                )
                if result.get("recovered_same_owner"):
                    print(f"Writer lease recovered for same Workflow at {checkpoint}", flush=True)
                if not result.get("renewed"):
                    raise RuntimeError(
                        "refresh writer lease lost at "
                        f"{checkpoint}; held_by={result.get('held_by')} "
                        f"expires_at={result.get('expires_at')}"
                    )
                return result

            result = await renew_step()
            lock_token = result.get("token")
            return result

        @step.do(
            "release full refresh writer lock",
            config={"retries": {"limit": 3, "delay": "5 seconds"}, "timeout": "2 minutes"},
        )
        async def release_step():
            repository = D1WriteRepository(self.env.DB)
            released = await release_workflow_refresh_lock(
                repository, lock_token, owner=lock_owner,
            )
            return {"released": released, "owner": lock_owner}

        try:
            @step.do(
                "check completed nightly refresh after writer lock",
                config={"retries": {"limit": 2, "delay": "5 seconds"}, "timeout": "2 minutes"},
            )
            async def duplicate_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                return await completed_nightly_job(
                    repository, target_date=target_date, trigger=trigger,
                )

            completed = await duplicate_step()
            if completed is not None:
                # The finally block releases our lease; no writes or duplicate mail follow.
                return {
                    "status": "SKIPPED",
                    "reason": "already_completed",
                    "target_date": target_date,
                    "existing_job_id": completed["id"],
                }

            @step.do(
                "start full refresh",
                config={"retries": {"limit": 2, "delay": "5 seconds"}, "timeout": "2 minutes"},
            )
            async def start_step():
                return await start_full_refresh(self.env.DB, target_date=target_date, trigger=trigger)

            job_id = await start_step()
            await renew_lock("after start")

            @step.do(
                "refresh Norges Bank FX",
                config={"retries": {"limit": 3, "delay": "30 seconds"}, "timeout": "10 minutes"},
            )
            async def norges_bank_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await refresh_norges_bank_fx(
                    repository,
                    target_date=target_date,
                    archive_bucket=self.env.SOURCE_ARCHIVE,
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["norges_bank"] = await norges_bank_step()
            except Exception as exc:
                source_results["norges_bank"] = error_result(exc)
            await renew_lock("after Norges Bank")

            if source_results["norges_bank"].get("history_backfill"):
                history_start = str(source_results["norges_bank"]["history_start_required"])
                history_chunks: list[dict] = []
                for chunk_start, chunk_end in _history_year_windows(history_start, target_date):
                    chunk_year = chunk_start[:4]
                    history_chunk_start = chunk_start
                    history_chunk_end = chunk_end

                    @step.do(
                        f"rebuild historical NAV with Norges Bank FX {chunk_year}",
                        config={"retries": {"limit": 2, "delay": "1 minute"}, "timeout": "10 minutes"},
                    )
                    async def norges_bank_history_nav_step():
                        repository = PerformanceD1WriteRepository(self.env.DB)
                        result = await rebuild_existing_nav_with_norges_bank(
                            repository,
                            start_date=history_chunk_start,
                            end_date=history_chunk_end,
                        )
                        return {**result, "repository": repository.performance_metrics()}

                    try:
                        history_chunks.append(await norges_bank_history_nav_step())
                    except Exception as exc:
                        history_chunks.append(
                            {
                                **error_result(exc),
                                "status": "partial",
                                "from": chunk_start,
                                "to": chunk_end,
                            }
                        )
                    await renew_lock(f"after Norges Bank history {chunk_year}")

                history_nav = _aggregate_history_rebuild(history_chunks)
                source_results["norges_bank"]["history_nav_rebuild"] = history_nav
                if history_nav.get("status") != "ok":
                    source_results["norges_bank"]["status"] = "partial"

            @step.do(
                "refresh Life360 market data",
                config={"retries": {"limit": 2, "delay": "1 minute"}, "timeout": "10 minutes"},
            )
            async def life360_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await refresh_life360_market_data(
                    repository,
                    target_date=target_date,
                    archive_bucket=self.env.SOURCE_ARCHIVE,
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["life360"] = await life360_step()
            except Exception as exc:
                source_results["life360"] = error_result(exc)
            await renew_lock("after Life360")

            @step.do(
                "refresh B3 COTAHIST",
                config={"retries": {"limit": 4, "delay": "1 minute"}, "timeout": "5 minutes"},
            )
            async def b3_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await refresh_bmob3_close(
                    repository,
                    target_date=target_date,
                    archive_bucket=self.env.SOURCE_ARCHIVE,
                )
                return {
                    **result,
                    "repository": repository.performance_metrics(),
                }

            try:
                source_results["b3"] = await b3_step()
            except Exception as exc:
                source_results["b3"] = error_result(exc)

            volume_history = None
            volume_batches = (
                BMOB3_VOLUME_HISTORY_SESSIONS
                + BMOB3_VOLUME_HISTORY_BATCH_SIZE
                - 1
            ) // BMOB3_VOLUME_HISTORY_BATCH_SIZE
            for batch_number in range(1, volume_batches + 1):

                @step.do(
                    f"backfill B3 volume history {batch_number}",
                    config={
                        "retries": {"limit": 4, "delay": "1 minute"},
                        "timeout": "5 minutes",
                    },
                )
                async def b3_volume_step():
                    repository = PerformanceD1WriteRepository(self.env.DB)
                    result = await backfill_bmob3_volume_history(
                        repository,
                        target_date=target_date,
                        max_downloaded_sessions=BMOB3_VOLUME_HISTORY_BATCH_SIZE,
                        archive_bucket=self.env.SOURCE_ARCHIVE,
                    )
                    return {**result, "repository": repository.performance_metrics()}

                try:
                    volume_history = await b3_volume_step()
                except Exception as exc:
                    volume_history = error_result(exc)
                    break
                if (volume_history.get("status") == "ok"
                    or volume_history.get("scan_exhausted") is True):
                    # All eligible dates in the lookback were checked. Do not
                    # repeat unavailable files in this workflow; next run retries.
                    break

            source_results.setdefault("b3", {})["volume_history"] = volume_history
            await renew_lock("after B3")

            @step.do(
                "refresh Bemobi CVM",
                config={"retries": {"limit": 2, "delay": "2 minutes"}, "timeout": "15 minutes"},
            )
            async def cvm_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await refresh_bemobi_cvm(repository, target_date=target_date)
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["cvm"] = await cvm_step()
            except Exception as exc:
                source_results["cvm"] = error_result(exc)
            await renew_lock("after CVM")

            ai_binding = getattr(self.env, "AI", None)
            if ai_binding is not None:
                @step.do(
                    "translate new Bemobi documents",
                    config={"retries": {"limit": 1, "delay": "2 minutes"}, "timeout": "20 minutes"},
                )
                async def bemobi_translation_step():
                    repository = PerformanceD1WriteRepository(self.env.DB)
                    provider = WorkersAIProvider(
                        ai=ai_binding,
                        model=str(
                            getattr(self.env, "BEMOBI_TRANSLATION_MODEL", None)
                            or DEFAULT_WORKERS_AI_MODEL
                        ),
                    )
                    from bemobi_ir_translation_intake import stage_ir_translations
                    try:
                        await stage_ir_translations(repository, target_date=target_date)
                    except Exception:
                        print("Bemobi IR: separat oversettelsesinntak feilet")
                    return await run_translation_queue(repository, self.env.SOURCE_ARCHIVE, provider)

                try:
                    source_results["bemobi_translation"] = await bemobi_translation_step()
                except Exception as exc:
                    source_results["bemobi_translation"] = error_result(exc)
            else:
                source_results["bemobi_translation"] = {
                    "status": "partial",
                    "non_critical": True,
                    "reason": "Workers AI-binding mangler",
                }

            @step.do(
                "refresh Bemobi investor web facts",
                config={"retries": {"limit": 2, "delay": "1 minute"}, "timeout": "20 minutes"},
            )
            async def bemobi_web_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                # Mandatory issuer notices remain independent of CVM.
                # Live quarterly report discovery is owned by CVM/R2.
                ir_news = await refresh_ir_news(repository, target_date=target_date)
                result = await refresh_bemobi_web(
                    repository,
                    target_date=target_date,
                    archive_bucket=self.env.SOURCE_ARCHIVE,
                )
                result = merge_bemobi_ir_news_health(result, ir_news)
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["bemobi_web"] = await bemobi_web_step()
            except Exception as exc:
                source_results["bemobi_web"] = error_result(exc)
            await renew_lock("after Bemobi web")

            @step.do(
                "reconcile NewsWeb",
                config={"retries": {"limit": 3, "delay": "1 minute"}, "timeout": "15 minutes"},
            )
            async def newsweb_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await reconcile_newsweb(repository, target_date=target_date)
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["newsweb"] = await newsweb_step()
            except Exception as exc:
                source_results["newsweb"] = error_result(exc)
            await renew_lock("after NewsWeb")

            @step.do(
                "archive NewsWeb buyback PDFs",
                config={"retries": {"limit": 2, "delay": "1 minute"}, "timeout": "20 minutes"},
            )
            async def newsweb_pdf_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await enrich_newsweb_buybacks_if_due(
                    repository,
                    self.env.SOURCE_ARCHIVE,
                    target_date=target_date,
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["newsweb_attachments"] = await newsweb_pdf_step()
            except Exception as exc:
                source_results["newsweb_attachments"] = error_result(exc)
            await renew_lock("after NewsWeb attachments")

            @step.do(
                "ingest Otello financial reports",
                config={"retries": {"limit": 2, "delay": "1 minute"}, "timeout": "20 minutes"},
            )
            async def report_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await process_pending_otello_reports(
                    repository,
                    self.env.SOURCE_ARCHIVE,
                    target_date=target_date,
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["otello_reports"] = await report_step()
            except Exception as exc:
                source_results["otello_reports"] = error_result(exc)
            await renew_lock("after Otello reports")

            @step.do(
                "ensure OTEC EOD",
                config={"retries": {"limit": 2, "delay": "1 minute"}, "timeout": "10 minutes"},
            )
            async def otec_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await ensure_otec_eod(
                    repository,
                    self.env.SOURCE_ARCHIVE,
                    target_date=target_date,
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                source_results["otec_recovery"] = await otec_step()
            except Exception as exc:
                source_results["otec_recovery"] = error_result(exc)
            await renew_lock("after OTEC")

            @step.do(
                "refresh dirty NAV",
                config={"retries": {"limit": 2, "delay": "30 seconds"}, "timeout": "5 minutes"},
            )
            async def nav_step():
                return await refresh_nav(self.env.DB, target_date=target_date)

            try:
                nav_result = await nav_step()
            except Exception as exc:
                nav_result = error_result(exc)
            await renew_lock("after NAV")

            @step.do(
                "repair late Bemobi receivable history",
                config={"retries": {"limit": 2, "delay": "15 seconds"}, "timeout": "5 minutes"},
            )
            async def receivable_history_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await repair_late_bemobi_receivable_history(
                    repository, target_date=target_date,
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                late_receivables = await receivable_history_step()
            except Exception as exc:
                late_receivables = error_result(exc)
            nav_result["receivable_history_repair"] = late_receivables
            if late_receivables.get("status") != "ok" and nav_result.get("status") == "ok":
                nav_result["status"] = "partial"
            await renew_lock("after historical receivables")

            @step.do(
                "repair late cash movement history",
                config={"retries": {"limit": 2, "delay": "15 seconds"}, "timeout": "5 minutes"},
            )
            async def cash_history_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await repair_late_cash_history(repository, target_date=target_date)
                return {**result, "repository": repository.performance_metrics()}

            try:
                late_cash = await cash_history_step()
            except Exception as exc:
                late_cash = error_result(exc)
            nav_result["cash_history_repair"] = late_cash
            if late_cash.get("status") != "ok" and nav_result.get("status") == "ok":
                nav_result["status"] = "partial"
            await renew_lock("after historical cash")

            @step.do(
                "reconcile Bemobi distribution lifecycle",
                config={"retries": {"limit": 2, "delay": "15 seconds"}, "timeout": "5 minutes"},
            )
            async def distribution_reconciliation_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await reconcile_bemobi_distributions(
                    repository, target_date=target_date, nav_date=nav_result.get("nav_date"),
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                distribution_reconciliation = await distribution_reconciliation_step()
            except Exception as exc:
                distribution_reconciliation = error_result(exc)
            nav_result["distribution_reconciliation"] = distribution_reconciliation
            if distribution_reconciliation.get("status") != "ok" and nav_result.get("status") == "ok":
                nav_result["status"] = "partial"
            await renew_lock("after distribution reconciliation")

            @step.do(
                "D1 data health preflight",
                config={"retries": {"limit": 1, "delay": "15 seconds"}, "timeout": "3 minutes"},
            )
            async def preflight_step():
                return await preflight(self.env.DB, target_date=target_date)

            try:
                preflight_result = await preflight_step()
            except Exception as exc:
                preflight_result = {
                    **error_result(exc),
                    "ready": False,
                    "blockers": [{"name": "preflight_execution", "status": "FAIL"}],
                    "warnings": [],
                }
            await renew_lock("after preflight")

            @step.do(
                "archive D1 logical snapshot",
                config={"retries": {"limit": 2, "delay": "30 seconds"}, "timeout": "10 minutes"},
            )
            async def snapshot_step():
                repository = PerformanceD1WriteRepository(self.env.DB)
                result = await archive_d1_snapshot(
                    repository,
                    self.env.SOURCE_ARCHIVE,
                    target_date=target_date,
                    preflight_status=preflight_result.get("status"),
                )
                return {**result, "repository": repository.performance_metrics()}

            try:
                archive_result = await snapshot_step()
            except Exception as exc:
                archive_result = error_result(exc)
            await renew_lock("after snapshot")

            history_batches: list[dict] = []
            history_cursor: str | None = None
            estimated_nav_history = summarize_history_materialization(history_batches)
            for batch_number in range(1, MAX_HISTORY_MATERIALIZATION_BATCHES + 1):
                batch_after_date = history_cursor

                @step.do(
                    f"materialize estimated NAV history {batch_number}",
                    config={
                        "retries": {"limit": 2, "delay": "15 seconds"},
                        "timeout": "10 minutes",
                    },
                )
                async def estimated_nav_history_step():
                    return await materialize_history_batch(
                        self.env.DB,
                        after_date=batch_after_date,
                        build_period_cache=False,
                    )

                try:
                    history_batch = await estimated_nav_history_step()
                except Exception as exc:
                    history_batch = {
                        **error_result(exc),
                        "written": 0,
                        "attempted": 0,
                        "failures": [],
                        "after_date": batch_after_date,
                        "next_cursor": batch_after_date,
                        "cursor_advanced": False,
                    }

                history_batches.append(history_batch)
                history_cursor = history_batch.get("next_cursor") or history_cursor
                estimated_nav_history = summarize_history_materialization(history_batches)
                await renew_lock(f"after estimated NAV history {batch_number}")
                if estimated_nav_history.get("stop_reason") != "continue":
                    break

            if estimated_nav_history.get("complete"):
                period_results: dict[str, dict] = {}
                # The writer lease covers the whole run. Reuse only the compact
                # reference produced by a successful period in this same run.
                shared_economic_reference = None
                for period_key in PERIOD_KEYS:
                    @step.do(
                        f"materialize NAV period {period_key}",
                        config={"retries": {"limit": 2, "delay": "15 seconds"}, "timeout": "3 minutes"},
                    )
                    async def period_step():
                        return await materialize_history_period(
                            self.env.DB, period_key=period_key,
                            shared_economic_reference=shared_economic_reference,
                        )

                    try:
                        period_results[period_key] = await period_step()
                    except Exception as exc:
                        period_results[period_key] = error_result(exc)
                    result_reference = period_results[period_key].get("economic_reference_for_next")
                    if period_results[period_key].get("status") == "ok" and result_reference:
                        shared_economic_reference = result_reference
                    await renew_lock(f"after NAV period {period_key}")
                period_cache = summarize_history_periods(period_results)
                estimated_nav_history["period_cache"] = period_cache
                estimated_nav_history.setdefault("timings_ms", {})["period_cache_ms"] = round(
                    sum(period_cache["timings_ms"].values()), 1,
                )

            @step.do(
                "finish full refresh",
                config={"retries": {"limit": 3, "delay": "10 seconds"}, "timeout": "3 minutes"},
            )
            async def finish_step():
                return await finish_full_refresh(
                    self.env.DB,
                    job_id=job_id,
                    target_date=target_date,
                    trigger=trigger,
                    source_results=source_results,
                    nav_result=nav_result,
                    preflight_result=preflight_result,
                    archive_result=archive_result,
                    estimated_nav_history_result=estimated_nav_history,
                )

            result = await finish_step()

            @step.do(
                "send nightly status email",
                config={"retries": {"limit": 1, "delay": "10 seconds"}, "timeout": "2 minutes"},
            )
            async def email_step():
                return await send_full_refresh_status_email(self.env, result)

            await email_step()
            return result
        except Exception as exc:
            workflow_error = str(exc)[:1000] or type(exc).__name__
            failure_result = {
                "status": "FAILED",
                "job_id": locals().get("job_id"),
                "target_date": target_date,
                "records_written": 0,
                "source_health": {},
                "critical_errors": [
                    {
                        "step": "workflow",
                        "error": workflow_error,
                    }
                ],
                "preflight": locals().get("preflight_result", {}),
                "errors": [
                    {
                        "step": "workflow",
                        "error": workflow_error,
                    }
                ],
            }

            failure_job_id = failure_result.get("job_id")
            if failure_job_id is not None:
                @step.do(
                    "finalize failed full refresh",
                    config={"retries": {"limit": 3, "delay": "10 seconds"}, "timeout": "2 minutes"},
                )
                async def failure_finalize_step():
                    repository = PerformanceD1WriteRepository(self.env.DB)
                    updated = await repository.fail_job_if_running(
                        int(failure_job_id),
                        finished_at=datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                        error_message=workflow_error,
                        metadata={
                            "target_date": target_date,
                            "failure": {"step": "workflow", "error": workflow_error},
                        },
                    )
                    return {"updated": updated, "job_id": int(failure_job_id)}

                try:
                    failure_result["job_finalization"] = await failure_finalize_step()
                except Exception as finalize_exc:
                    finalize_error = str(finalize_exc)[:1000] or type(finalize_exc).__name__
                    failure_result["job_finalization"] = {
                        "updated": False,
                        "error": finalize_error,
                    }
                    failure_result["errors"].append(
                        {"step": "failure_finalization", "error": finalize_error}
                    )

            @step.do(
                "send nightly failure status email",
                config={"retries": {"limit": 1, "delay": "10 seconds"}, "timeout": "2 minutes"},
            )
            async def failure_email_step():
                return await send_full_refresh_status_email(self.env, failure_result)

            await failure_email_step()
            raise
        finally:
            await release_step()
