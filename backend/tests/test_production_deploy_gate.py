from __future__ import annotations

from pathlib import Path
import importlib.util
import subprocess

ROOT = Path(__file__).resolve().parents[2]
DEPLOY_WORKFLOW = ROOT / ".github" / "workflows" / "deploy-cloudflare.yml"
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def test_auto_deploy_is_called_only_after_complete_main_ci_and_uses_tested_sha() -> None:
    deploy = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    ci = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "workflow_run:" not in deploy
    assert "workflow_call:" in deploy
    assert "tested_sha:" in deploy
    assert "required: true" in deploy
    gate = deploy.split("  gate:\n", 1)[1].split("    runs-on:", 1)[0]
    assert gate == (
        "    if: >-\n"
        "      github.ref == 'refs/heads/main' &&\n"
        "      ((github.event_name == 'workflow_dispatch' && !inputs.tested_sha) ||\n"
        "       ((github.event_name == 'push' || github.event_name == 'workflow_dispatch') &&\n"
        "        inputs.tested_sha && inputs.tested_sha == github.sha))\n"
    )
    assert deploy.count("ref: ${{ github.sha }}") == 2
    assert deploy.count("EXPECTED_SHA: ${{ github.sha }}") == 2
    assert "OTELLO_DEPLOYMENT_REVISION: ${{ github.sha }}" in deploy
    # The caller-supplied SHA can only be used for authorization, never checkout.
    assert [line.strip() for line in deploy.splitlines() if "${{ inputs.tested_sha" in line] == [
        "TESTED_SHA: ${{ inputs.tested_sha }}",
    ]
    assert "variables['DEPLOYMENT_REVISION'] == os.environ['OTELLO_DEPLOYMENT_REVISION']" in deploy
    assert "git rev-parse HEAD" in deploy

    assert "  deploy-production:" in ci
    triggers = ci.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "  workflow_dispatch:\n" in triggers
    assert '  push:\n    branches: ["main"]' in triggers
    assert "  pull_request:" in triggers
    deploy_job = ci.split("  deploy-production:\n", 1)[1].split("\n  recover-cvm-7540:", 1)[0]
    assert "needs: [backend, frontend, d1-parity, worker, docker-reference]" in deploy_job
    assert (
        "if: github.ref == 'refs/heads/main' && "
        "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')"
    ) in deploy_job
    assert "always()" not in deploy_job
    assert "continue-on-error" not in deploy_job
    recovery = ci.split("\n  recover-cvm-7540:", 1)[1]
    assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main' && needs.deploy-production.result == 'success'" in recovery
    assert "uses: ./.github/workflows/deploy-cloudflare.yml" in deploy_job
    assert "tested_sha: ${{ github.sha }}" in deploy_job
    assert "secrets: inherit" not in deploy_job
    assert "CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_API_TOKEN }}" in deploy_job
    assert "CLOUDFLARE_ACCOUNT_ID: ${{ secrets.CLOUDFLARE_ACCOUNT_ID }}" in deploy_job
    assert "CLOUDFLARE_D1_DATABASE_ID: ${{ secrets.CLOUDFLARE_D1_DATABASE_ID }}" in deploy_job


def test_environment_scoped_auto_deploy_variable_is_resolved_after_environment_assignment() -> None:
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")

    assert "  gate:" in source
    assert "environment: production" in source
    assert "AUTO_DEPLOY_ENABLED: ${{ vars.CLOUDFLARE_DEPLOY_ENABLED }}" in source
    assert "if: needs.gate.outputs.deploy == 'true'" in source
    assert "needs: gate" in source

    job_gate = source.split("  gate:\n", 1)[1].split("\n  deploy:\n", 1)[0]
    assert "vars.CLOUDFLARE_DEPLOY_ENABLED == 'true'" not in job_gate


def test_manual_production_deploy_is_limited_to_main() -> None:
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")

    assert "github.event_name == 'workflow_dispatch'" in source
    assert "github.ref == 'refs/heads/main'" in source


def test_production_checkout_does_not_persist_git_credentials() -> None:
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    checkouts = source.split("uses: actions/checkout@")[1:]
    assert len(checkouts) == 2
    for checkout in checkouts:
        config = checkout.split("\n      -", 1)[0]
        assert "ref: ${{ github.sha }}" in config
        assert "persist-credentials: false" in config


def test_production_acceptance_does_not_hardcode_hot_snapshot_version() -> None:
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")

    assert "snapshot_version = bootstrap_meta.get('snapshot_version')" in source
    assert "isinstance(snapshot_version, int) and snapshot_version > 0" in source
    assert "bootstrap_meta.get('snapshot_version') ==" not in source


def test_native_workflow_schedule_removal_is_verified_from_cloudflare():
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    cleanup = source.split('      - name: Clear legacy Workflow schedule', 1)[1].split('      - name: Production HTTP acceptance', 1)[0]
    assert "'schedules': []" in cleanup
    assert 'with urlopen(verify, timeout=30)' in cleanup
    assert "state['result'].get('schedules')" in cleanup
    assert 'still active after removal' in cleanup


def test_only_superseded_pull_request_runs_can_be_cancelled() -> None:
    for path, prefix in (
        (CI_WORKFLOW, "ci"),
        (CI_WORKFLOW.parent / "production-config-ci.yml", "production-config"),
    ):
        source = path.read_text(encoding="utf-8")
        block = source.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0]
        assert block == (
            "  group: " + prefix + "-${{ github.event_name == 'pull_request' && "
            "format('pr-{0}', github.event.pull_request.number) || "
            "format('run-{0}', github.run_id) }}\n"
            "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}"
        )
    assert "cancel-in-progress: true" not in DEPLOY_WORKFLOW.read_text(encoding="utf-8")


def test_scope_checks_live_ancestor_not_only_last_commit(tmp_path, monkeypatch) -> None:
    spec = importlib.util.spec_from_file_location("production_deploy_scope", ROOT / "tools/production_deploy_scope.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def commit(path, content):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", path)
        return git("rev-parse", "HEAD")

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    live = commit("cloudflare/src/worker.py", "old")
    docs = commit("docs/runbook.md", "documentation")
    assert not module.deploy_required(live, docs)
    diagnostics = commit("frontend/tools/production-performance.mjs", "offline")
    assert not module.deploy_required(live, diagnostics)
    runtime = commit("cloudflare/src/worker.py", "new")
    later_docs = commit("README.md", "another change")
    assert module.deploy_required(live, later_docs)
    assert not module.deploy_required(runtime, later_docs)
    assert module.deploy_required(None, later_docs)
    assert module.deploy_required("0" * 40, later_docs)
    assert module.deploy_required(later_docs, live)
    unknown = commit("frontend/package.json", "{}")
    assert module.deploy_required(later_docs, unknown)
    assert module.deploy_required(unknown, unknown) is False

    # The changes in PRs #1078 and #1079 are diagnosis/test-only.
    for path in (
        "tools/production_deploy_scope.py",
        "backend/tests/test_production_deploy_gate.py",
        "backend/tests/test_cloudflare_diagnostics_workflow.py",
        "backend/tests/test_production_monitor.py",
        "tools/diagnose_brazil_sources.py",
        "tools/diagnose_bemobi_source_status.py",
        "backend/tests/test_brazil_source_diagnostic.py",
        "tools/select_bemobi_diagnostics.py",
        "backend/tests/test_select_bemobi_diagnostics.py",
        ".github/workflows/bemobi-diagnostics.yml",
        "tools/diagnose_bemobi_five_documents.py",
        "backend/tests/test_bemobi_five_document_diagnostic.py",
        "cloudflare/tests/test_production_incident_notification.py",
        "cloudflare/tests/test_full_refresh_diagnostic.py",
    ):
        assert module.offline_only([path])
    assert module.offline_only([
        "tools/diagnose_bemobi_five_documents.py",
        "backend/tests/test_bemobi_five_document_diagnostic.py",
    ])
    assert module.offline_only([
        ".github/workflows/cloudflare-workflow-diagnostics.yml",
        "cloudflare/tests/test_production_incident_notification.py",
        "cloudflare/tests/test_full_refresh_diagnostic.py",
    ])
    assert not module.offline_only([
        "tools/diagnose_bemobi_five_documents.py",
        "cloudflare/src/bemobi_document_translation.py",
    ])
    # Do not classify arbitrary test or tooling paths as offline.
    assert not module.offline_only(["tools/unknown_tool.py"])
    assert not module.offline_only(["cloudflare/tests/unknown_test.py"])

    for path in ("cloudflare/migrations/1000.sql", "cloudflare/wrangler.jsonc",
                 "frontend/src/App.tsx", "frontend/tools/check-inline-csp.mjs",
                 ".github/workflows/deploy-cloudflare.yml", "docs/input.json"):
        assert not module.offline_only([path])


def test_scope_is_only_used_after_main_ci_and_manual_deploy_remains_available() -> None:
    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    assert "fetch-depth: 0" in source
    assert "run: python3 tools/production_deploy_scope.py" in source
    assert source.count("if: inputs.tested_sha && env.AUTO_DEPLOY_ENABLED == 'true'") == 2
    assert 'if [ "$GITHUB_EVENT_NAME" = "workflow_dispatch" ] && [ -z "$TESTED_SHA" ]; then' in source
    assert 'if [ "$DEPLOY_REQUIRED" = "false" ]; then' in source
    assert "if: needs.gate.outputs.deploy == 'true'" in source


def test_manual_ci_obeys_automatic_deploy_gate(tmp_path) -> None:
    import textwrap

    source = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    resolve = source.split("      - name: Resolve production deploy gate\n", 1)[1]
    script = textwrap.dedent(resolve.split("        run: |\n", 1)[1].split("\n  deploy:", 1)[0])
    output = tmp_path / "github-output"
    tested_sha = "a" * 40

    # Exercise the actual workflow shell script; no credentials or remote calls.
    for event, sha, enabled, required, expected in (
        ("workflow_dispatch", "", "false", "false", "true"),
        ("workflow_dispatch", tested_sha, "false", "true", "false"),
        ("workflow_dispatch", tested_sha, "true", "false", "false"),
        ("workflow_dispatch", tested_sha, "true", "true", "true"),
        ("workflow_dispatch", tested_sha, "true", "", "true"),
        ("push", tested_sha, "false", "true", "false"),
        ("push", tested_sha, "true", "false", "false"),
        ("push", tested_sha, "true", "true", "true"),
    ):
        output.write_text("", encoding="utf-8")
        subprocess.run(
            ["bash", "-eu", "-c", script],
            env={
                "GITHUB_EVENT_NAME": event,
                "TESTED_SHA": sha,
                "AUTO_DEPLOY_ENABLED": enabled,
                "DEPLOY_REQUIRED": required,
                "GITHUB_OUTPUT": str(output),
            },
            check=True,
            capture_output=True,
            text=True,
        )
        assert output.read_text(encoding="utf-8") == f"deploy={expected}\n", (event, sha, enabled, required)


def test_worker_timezone_guard_reuses_exact_scheduled_config_build():
    ci = CI_WORKFLOW.read_text(encoding="utf-8")
    worker = ci.split("\n  worker:\n", 1)[1].split("\n  docker-reference:\n", 1)[0]
    build = worker.index("pywrangler deploy --dry-run --config wrangler.jsonc")
    guard = worker.index("Require Europe/Oslo timezone data in vendored Worker packages")
    browser = worker.index("End-to-end Worker/reference parity and real browser smoke")
    assert build < guard < browser
    assert "test -f python_modules/tzdata/__init__.py" in worker[guard:browser]
    assert 'resources.files("tzdata.zoneinfo.Europe").joinpath("Oslo")' in worker[guard:browser]
    assert "assert oslo.is_file()" in worker[guard:browser]
    assert "working-directory: cloudflare" in worker[guard:browser]
    assert "if:" not in worker[guard:browser]


def test_expanded_static_analysis_is_in_required_backend_job():
    ci = CI_WORKFLOW.read_text(encoding="utf-8")
    backend = ci.split("\n  backend:\n", 1)[1].split("\n  frontend:\n", 1)[0]
    assert "name: Backend reference tests" in backend
    assert "ruff check --select E9,F63,F7,F82 app ../cloudflare/src" in backend
    assert "ruff format --check app/api_models.py app/estimated_nav_attribution.py app/main.py" in backend
    assert "          mypy" in backend
    expanded = backend.split("      - name: Utvidet Python-kodekontroll med separat låst Ruff", 1)[1].split("\n      # These offline checks", 1)[0]
    assert "working-directory: ." in expanded
    assert 'python -m venv "$RUNNER_TEMP/otello-ruff"' in expanded
    assert '-m pip install --require-hashes -r tools/ruff.lock.txt' in expanded
    assert 'bin/ruff" check --select E4,E7,E9,F' in expanded
    assert '--per-file-ignores "cloudflare/src/newsweb_daily_buybacks.py:F841"' in expanded
    assert "backend/app cloudflare/src" in expanded
    assert "if:" not in expanded
    assert "continue-on-error" not in expanded


def test_weekly_python_audit_retained_without_duplicate_pr_scans():
    ci = CI_WORKFLOW.read_text(encoding="utf-8")
    backend = ci.split("\n  backend:\n", 1)[1].split("\n  frontend:\n", 1)[0]
    gate = backend.split("      - name: Required Python dependency vulnerability gate", 1)[1].split("\n      - name:", 1)[0]
    assert "pip install --require-hashes -r ../tools/pip-audit.lock.txt" in gate
    assert "python -m pip_audit -r requirements.lock.txt --progress-spinner off" in gate
    assert "python -m pip_audit ../cloudflare --progress-spinner off" in gate
    assert "if:" not in gate and "continue-on-error" not in gate
    source = (CI_WORKFLOW.parent / "actions-security-analysis.yml").read_text(encoding="utf-8")
    assert 'cron: "41 5 * * 1"' in source
    assert "workflow_dispatch:" in source
    assert "name: zizmor GitHub Actions audit" in source
    job = source.split("\n  python-audit:\n", 1)[1]
    assert "if: github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'" in job
    assert "permissions:\n      contents: read" in job
    assert "security-events: write" not in job
    assert "pip install --require-hashes -r tools/pip-audit.lock.txt" in job
    assert "python -m pip_audit -r backend/requirements.lock.txt --progress-spinner off" in job
    assert "python -m pip_audit cloudflare --progress-spinner off" in job
    assert "continue-on-error" not in job


def test_manual_production_refresh_modes_are_exclusive_and_main_only():
    source = (CI_WORKFLOW.parent / "manual-cloudflare-full-refresh.yml").read_text(encoding="utf-8")
    header, jobs = source.split("\njobs:\n", 1)
    assert "workflow_dispatch:" in header
    assert "\n  push:" not in header
    assert "\n  schedule:" not in header
    assert "group: cloudflare-one-time-full-refresh" in header
    assert "cancel-in-progress: false" in header
    assert "default: fulloppdatering" in header
    refresh, verify = jobs.split("\n  verify:\n", 1)
    assert "github.ref == 'refs/heads/main' && inputs.kontroll == 'fulloppdatering'" in refresh
    assert "github.ref == 'refs/heads/main' && inputs.kontroll == 'kildekontroll'" in verify
    assert "environment: production" in refresh and "environment: production" in verify
    assert "ZoneInfo(\"Europe/Oslo\")" in refresh
    assert "D1 full refresh has status" in refresh
    assert "CVM Q3 accounts are not fully source-verified" in refresh
    archived = (ROOT / "docs/archive/github-actions/verify-production-sources.yml").read_text(encoding="utf-8")
    old_job = archived.split("\n  verify:\n", 1)[1]
    assert verify.split("\n", 1)[1] == old_job


def test_bemobi_workflow_maintenance_does_not_trigger_production_writes():
    workflows = CI_WORKFLOW.parent
    for filename, source in (
        ("bemobi-cvm-live-r2.yml", "tools/mirror_bemobi_cvm_live.py"),
        ("bemobi-translation-r2-mirror.yml", "tools/mirror_bemobi_translation_queue.py"),
        ("bemobi-translation-history.yml", "tools/backfill_bemobi_translation_history.py"),
        ("bemobi-verified-r2-mirror.yml", "tools/mirror_bemobi_q3_documents.py"),
    ):
        workflow = (workflows / filename).read_text(encoding="utf-8")
        triggers = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        push = triggers.split("\n  push:\n", 1)[1].split("\n  pull_request:", 1)[0]
        assert f".github/workflows/{filename}" not in push
        assert source in push
        assert "workflow_dispatch:" in triggers
    recovery = (workflows / "bemobi-cvm-7540-recovery.yml").read_text(encoding="utf-8")
    scope = next(line for line in recovery.splitlines() if "git diff --name-only" in line)
    assert ".github/workflows/bemobi-cvm-7540-recovery.yml" not in scope
    assert "tools/recover_bemobi_cvm_7540.py" in scope
    assert "cloudflare/src/bemobi_7540_normalization.py" in scope
    assert "workflow_dispatch" in scope



def test_live_revision_diagnostics_and_fail_closed(tmp_path, monkeypatch, capsys):
    import json

    import pytest

    spec = importlib.util.spec_from_file_location("production_deploy_scope", ROOT / "tools/production_deploy_scope.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    revision = "a" * 40
    url = "https://example.invalid"
    good = json.dumps({"status": "ok", "service": "otello-api", "environment": "cloudflare",
                       "revision": revision}).encode()

    def response(body, *, status=200, returncode=0):
        def run(args, **kwargs):
            assert args[:2] == ["curl", "-q"]
            assert args[-1].startswith(url + "/api/health?deploy_scope=")
            assert "--location" not in args and "-L" not in args
            assert "--proto" in args and "=https" in args
            assert args[args.index("--max-filesize") + 1] == "65536"
            assert args[args.index("--max-time") + 1] == "15"
            assert kwargs == {"capture_output": True, "timeout": 20, "check": False}
            return subprocess.CompletedProcess(args, returncode,
                body + b"\n" + str(status).encode(), b"private-token")
        return run

    def fail(exc):
        def run(args, **kwargs):
            raise exc
        return run

    monkeypatch.setattr(module.subprocess, "run", response(good))
    assert module.live_revision(url, "example.invalid") == revision
    with pytest.raises(module.LiveRevisionError, match="invalid_configuration"):
        module.live_revision(url, "other.invalid")

    cases = [
        (response(b"private-token", status=403), "http_status, HTTP 403"),
        (response(b"", returncode=6), "transport"),
        (response(b"", returncode=28), "timeout"),
        (fail(subprocess.TimeoutExpired("curl", 20)), "timeout"),
        (fail(OSError("private-token")), "transport"),
        (response(good, status=503), "http_status, HTTP 503"),
        (response(good, status=302), "redirect, HTTP 302"),
        (response(b"private-token"), "invalid_json"),
        (response(b" " * 65537), "response_too_large"),
        (response(b"", returncode=63), "response_too_large"),
        (response(b"[]"), "invalid_payload"),
        (response(b'{"status":"private-token"}'), "health_mismatch"),
        (response(good.replace(revision.encode(), b"private-token")), "invalid_revision"),
        (fail(RuntimeError("private-token")), "unexpected"),
    ]
    out = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_SHA", revision)
    monkeypatch.setenv("CLOUDFLARE_PUBLIC_URL", url)
    monkeypatch.setenv("CLOUDFLARE_CUSTOM_DOMAIN", "example.invalid")
    for runner, category in cases:
        monkeypatch.setattr(module.subprocess, "run", runner)
        out.write_text("")
        module.main()
        log = capsys.readouterr().out
        assert f"({category})" in log
        assert "private-token" not in log
        assert url not in log
        assert out.read_text() == "required=true\n"

    # A successful public probe still requires the real Git ancestry/scope check.
    monkeypatch.setattr(module.subprocess, "run", response(good))
    calls = []
    def required(live, target):
        calls.append((live, target))
        return False
    monkeypatch.setattr(module, "deploy_required", required)
    out.write_text("")
    module.main()
    assert calls == [(revision, revision)]
    assert out.read_text() == "required=false\n"


def test_snapshot_drill_supplies_complete_production_renderer_configuration(tmp_path):
    import json
    import os
    import sys

    source = (ROOT / ".github/workflows/r2-snapshot-drill.yml").read_text(encoding="utf-8")
    deploy = DEPLOY_WORKFLOW.read_text(encoding="utf-8")
    bindings = {
        "CLOUDFLARE_WORKER_NAME": "otello-tracker",
        "CLOUDFLARE_D1_DATABASE_ID": "11111111-2222-3333-4444-555555555555",
        "CLOUDFLARE_D1_DATABASE_NAME": "otello-nav",
        "CLOUDFLARE_R2_BUCKET_NAME": "otello-source-archive",
        "CLOUDFLARE_CUSTOM_DOMAIN": "nav.example.com",
        "CLOUDFLARE_STATUS_EMAIL_TO": "owner@example.net",
        "CLOUDFLARE_STATUS_EMAIL_FROM": "status@nav.example.com",
        "OTELLO_DEPLOYMENT_REVISION": "a" * 40,
    }
    for name in bindings:
        assert f"      {name}:" in source
        assert f"      {name}:" in deploy
        assert f'test -n "${name}"' in source
    assert "OTELLO_DEPLOYMENT_REVISION: ${{ github.sha }}" in source
    assert "wrangler deploy" not in source
    output = tmp_path / "wrangler.production.jsonc"
    subprocess.run([sys.executable, str(ROOT / "cloudflare/tools/render_production_config.py"),
                    "--output", str(output)], env={**os.environ, **bindings}, check=True)
    config = json.loads(output.read_text(encoding="utf-8"))
    assert config["vars"]["DEPLOYMENT_REVISION"] == bindings["OTELLO_DEPLOYMENT_REVISION"]
    assert config["vars"]["STATUS_EMAIL_TO"] == bindings["CLOUDFLARE_STATUS_EMAIL_TO"]
    assert config["vars"]["STATUS_EMAIL_FROM"] == bindings["CLOUDFLARE_STATUS_EMAIL_FROM"]
