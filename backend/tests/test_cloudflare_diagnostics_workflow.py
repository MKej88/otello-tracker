from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "cloudflare-workflow-diagnostics.yml"


def _workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_cloudflare_diagnostics_is_manual_only() -> None:
    workflow = _workflow_text()
    assert 'cron: "30 4 * * *"' not in workflow
    assert 'cron: "45 6 * * *"' not in workflow
    assert "github.event_name == 'workflow_dispatch'" in workflow
    assert "'otello-full-refresh'" in workflow
    assert "'latest'" in workflow


def test_cloudflare_diagnostics_reads_d1_without_write_operations() -> None:
    workflow = _workflow_text()
    assert "/d1/database" in workflow
    assert "/query" in workflow
    assert "FROM job_runs" in workflow
    assert "FROM source_health" in workflow
    assert "FROM fx_rates" in workflow
    assert "FROM nav_snapshots" in workflow
    assert "CLOUDFLARE_D1_DATABASE_NAME || 'otello-nav'" in workflow

    sql_mutations = (
        "INSERT INTO ",
        "UPDATE ",
        "DELETE FROM ",
        "DROP TABLE ",
        "ALTER TABLE ",
        "CREATE TABLE ",
        "/import",
    )
    for mutation in sql_mutations:
        assert mutation not in workflow


def test_cloudflare_diagnostics_uses_dedicated_read_only_token() -> None:
    workflow = _workflow_text()
    assert "CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_READ_TOKEN }}" in workflow
    assert "GitHub secret CLOUDFLARE_READ_TOKEN mangler" in workflow
    assert "CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}" not in workflow


def test_manual_diagnostics_reports_old_failure_without_failing_probe() -> None:
    workflow = _workflow_text()
    assert "id: workflow_report" in workflow
    assert "production_unhealthy=" in workflow
    assert "Diagnostikken fant en feilet Cloudflare Workflow-instans" in workflow
    assert "github.event_name == 'schedule'" in workflow
    assert "Den valgte Cloudflare Workflow-instansen har feilet" not in workflow


def test_cloudflare_diagnostics_keeps_minimal_github_permissions() -> None:
    workflow = _workflow_text()
    global_permissions = workflow.split("\njobs:", 1)[0]
    unprivileged_jobs, notifier = workflow.split("\n  incident-notify:", 1)
    assert "permissions:\n  contents: read" in global_permissions
    assert "issues: write" not in global_permissions
    assert "issues: write" not in unprivileged_jobs
    assert "permissions:\n      contents: read\n      issues: write" in notifier
    assert "github.event_name == 'schedule'" in notifier
    assert "contents: write" not in workflow
    assert "pull-requests: write" not in workflow


def test_cloudflare_diagnostics_sanitizes_d1_errors_before_logging() -> None:
    workflow = _workflow_text()
    assert "[REDACTED]" in workflow
    assert "[REDACTED_EMAIL]" in workflow
    assert "d1-query.json" in workflow
    assert "print(payload)" not in workflow
    assert "print(result)" not in workflow


def test_monitoring_runs_after_changes_and_feeds_existing_deviation_alert():
    workflow = _workflow_text()
    assert 'cloudflare/src/production_monitor.py' in workflow
    assert 'batch.extend(monitoring_queries(' in workflow
    assert 'len(result) != 18' in workflow
    assert 'batch.append({"sql": TRANSLATION_DOCUMENTS_SQL})' in workflow
    assert 'batch.append({"sql": TRANSLATION_ERROR_GROUPS_SQL})' in workflow
    assert 'monitoring = assess_production(' in workflow
    assert 'secondary_bemobi_warning_candidate(' in workflow
    assert 'diagnostic_severity(' in workflow
    assert 'monitoring_unhealthy=monitoring["unhealthy"]' in workflow
    assert 'nav_audit_unhealthy=nav_audit["unhealthy"]' in workflow
    assert 'd1_unhealthy = d1_status == "AVVIK"' in workflow
    assert 'render_monitoring(monitoring)' in workflow
    assert "github.event_name == 'schedule' &&" in workflow
    assert "if: github.event_name == 'workflow_dispatch' && inputs.kontroll != 'brl-nok'" in workflow


def test_nav_cache_audit_reads_public_bootstrap_and_database_without_extra_secrets():
    workflow = _workflow_text()
    assert 'audit_queries(audit_contract())' in workflow
    assert '/api/dashboard/bootstrap' in workflow
    assert 'Cache-Control: no-cache' in workflow
    assert 'nav_audit = assess_nav_cache(' in workflow
    assert 'render_audit(nav_audit)' in workflow
    assert 'cloudflare/src/nav_cache_audit.py' in workflow



def test_merge_runs_only_offline_tests_not_live_production_probe() -> None:
    """A push can precede deployment, so historical PARTIAL must not fail CI."""
    workflow = _workflow_text()
    assert "if: github.event_name == 'pull_request' || github.event_name == 'push'" in workflow
    assert "if: github.event_name == 'workflow_dispatch' && inputs.kontroll != 'brl-nok'" in workflow
    assert "if: github.event_name != 'pull_request'" not in workflow
    assert "github.event_name == 'schedule' &&" in workflow
    assert "github.event_name == 'schedule' || github.event_name == 'push'" not in workflow


def test_fast_refresh_watchdog_is_read_only_and_separate_from_daily_diagnosis():
    workflow = _workflow_text()
    assert 'cron: "17 */2 * * *"' in workflow
    assert "name: Read-only fast-refresh watchdog" in workflow
    assert "CLOUDFLARE_READ_TOKEN" in workflow
    assert "WHERE job_name='cloudflare_fast_refresh'" in workflow
    assert "metadata_json FROM job_runs" in workflow
    assert "report = assess_fast_refresh_window(rows)" in workflow
    assert "ORDER BY id DESC LIMIT 12" in workflow
    policy = (ROOT / "cloudflare/src/fast_refresh_diagnostic.py").read_text(encoding="utf-8")
    assert "MAX_AGE = timedelta(minutes=100)" in policy
    assert 'if status != "PARTIAL":' in policy
    assert 'step in NON_CRITICAL_STEPS' in policy
    assert 'step_result.get("non_critical") is True' in policy


def test_fast_production_alert_still_fails_on_genuine_unhealthy_status() -> None:
    workflow = _workflow_text()
    fast = workflow.split("\n  fast-freshness:\n", 1)[1].split("\n  verify-exr:\n", 1)[0]
    assert "exit 1" in fast or "SystemExit(1)" in fast
    assert "needs: [fast-freshness]" in workflow


def test_merge_offline_gate_tracks_all_diagnostic_policy_inputs() -> None:
    workflow = _workflow_text()
    for source in (
        "cloudflare/src/production_monitor.py",
        "cloudflare/src/production_diagnostic_policy.py",
        "cloudflare/src/fast_refresh_diagnostic.py",
        "cloudflare/tests/test_fast_refresh_diagnostic.py",
        "cloudflare/src/cvm_freshness.py",
        "cloudflare/src/nav_cache_audit.py",
        "cloudflare/tests/test_production_diagnostic_policy.py",
    ):
        assert workflow.count(f"      - {source}") == 2


def test_automatic_nightly_status_publication_is_retired():
    workflow = _workflow_text()
    assert "publish-status:" not in workflow
    assert "nightly-fallback:" not in workflow
    assert 'cron: "45 6 * * *"' not in workflow


def test_nav_followup_queries_are_wired_into_warning_not_critical_status():
    workflow = _workflow_text()
    assert "batch.extend(followup_queries())" in workflow
    assert "render_followup(followup)" in workflow
    assert 'monitoring_warning=bool(monitoring["warnings"] or followup["warning"]' in workflow
    assert 'or translation_diagnostic_warning)' in workflow
    assert "history_pending:" in workflow
    helper = (ROOT / "cloudflare/src/nav_followup_diagnostic.py").read_text(encoding="utf-8")
    assert 'HISTORY_VERSION = "ESTIMATED_NAV_V1"' in helper
    assert 'ESTIMATED_NAV_CALCULATION_VERSION = "ESTIMATED_NAV_V1"' in (ROOT / "cloudflare/src/estimated_nav_history.py").read_text(encoding="utf-8")
    assert 'FULL_CALCULATION_VERSION = "full-market-nav-daily-v2"' in (ROOT / "cloudflare/src/nav_refresh.py").read_text(encoding="utf-8")


def test_existing_fast_watchdog_cannot_trigger_daily_diagnosis():
    workflow = _workflow_text()
    assert "nightly-fallback:" not in workflow
    assert "FALLBACK_NEEDED:" not in workflow
    assert "needs: [fast-freshness]" in workflow
    assert "tools/nightly_diagnostic_fallback.py" not in workflow


def test_diagnostic_uses_bounded_d1_batches_and_source_anchor_query():
    workflow = _workflow_text()
    assert "batch.append(cost_anchor_query())" in workflow
    assert "result[17].get" in workflow
    assert "query_diagnostics(batch, lambda chunk: post_d1(" in workflow
    assert "optional_indices=(15, 16)" in workflow


def test_diagnostics_labels_ecb_as_historical_without_changing_health_policy():
    workflow = _workflow_text()
    assert 'if row.get("code") == "ECB":' in workflow
    assert 'label = "ECB (historisk reserve)"' in workflow
    assert "Historisk status er ikke en fersk kildekontroll" in workflow
    assert "WHERE s.is_active = 1" in workflow
    assert 'monitoring_unhealthy=monitoring["unhealthy"]' in workflow


def test_manual_exr_control_is_isolated_from_scheduled_alerts():
    workflow = _workflow_text()
    header = workflow.split("\njobs:", 1)[0]
    assert "default: ordinær" in header
    assert "- brl-nok" in header and "- begge" in header
    diagnose = workflow.split("\n  diagnose:\n", 1)[1].split("\n  fast-freshness:", 1)[0]
    assert "if: github.event_name == 'workflow_dispatch' && inputs.kontroll != 'brl-nok'" in diagnose
    exr = workflow.split("\n  verify-exr:\n", 1)[1].split("\n  incident-notify:", 1)[0].rstrip()
    assert "github.ref == 'refs/heads/main' && github.event_name == 'workflow_dispatch'" in exr
    assert "inputs.kontroll == 'brl-nok' || inputs.kontroll == 'begge'" in exr
    archived = (ROOT / "docs/archive/github-actions/verify-exr-production.yml").read_text(encoding="utf-8")
    assert exr.split("\n", 1)[1] == archived.split("\n  verify:\n", 1)[1].rstrip()
    assert "issues: write" not in exr
    assert "CLOUDFLARE_READ_TOKEN: ${{ secrets.CLOUDFLARE_READ_TOKEN }}" in exr
    assert "verify-exr" not in workflow.split("\n  incident-notify:", 1)[1]



def test_retired_deadline_watchdog_is_not_queried():
    workflow = _workflow_text()
    assert "nightly_diagnostic_watchdog_v1:" not in workflow
    assert "Uavhengig Cloudflare-fristkontroll" not in workflow


def test_manual_diagnostic_concurrency_is_separate_from_offline_ci():
    workflow = _workflow_text()
    assert "cloudflare-diagnostics-offline-{0}" in workflow
    assert "|| 'cloudflare-readonly-diagnostics'" in workflow

