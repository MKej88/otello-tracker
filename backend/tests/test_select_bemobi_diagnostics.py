"""Regression tests for unified read-only diagnostics routing."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from select_bemobi_diagnostics import changed_paths, select, select_source_status


@pytest.mark.parametrize(
    ("choice", "expected"),
    [
        ("fem-dokumenter", (True, False, False, False, False)),
        ("verdi-reproduksjon", (True, False, False, False, False)),
        ("oversettelsesarkiv", (False, True, False, False, False)),
        ("cvm-kilder", (False, False, True, False, False)),
        ("alle", (True, True, True, True, True)),
        ("oppgjor-jcp", (False, False, False, True, False)),
        ("brasil-kilder", (False, False, False, False, True)),
        ("brasil-marked", (False, False, False, False, False)),
        ("kildestatus", (False, False, False, False, False)),
    ],
)
def test_manual_choice(choice, expected):
    assert tuple(select("workflow_dispatch", choice).values()) == expected


def test_push_and_pr_keep_original_scope():
    assert select("push", changed={"tools/diagnose_bemobi_five_documents.py"}) == {
        "five": True, "archive": False, "rad": False, "jcp": False, "brazil": False,
    }
    assert select("push", changed={"tools/audit_bemobi_translation_archive.py"}) == {
        "five": False, "archive": True, "rad": False, "jcp": False, "brazil": False,
    }
    assert select("pull_request", changed={"tools/probe_bemobi_cvm_rad.py"}) == {
        "five": False, "archive": False, "rad": True, "jcp": False, "brazil": False,
    }
    assert select("pull_request", changed={"backend/tests/test_bemobi_five_document_diagnostic.py"})["five"]
    assert not select("push", changed={"tools/probe_bemobi_cvm_rad.py"})["rad"]


def test_missing_diff_fails_open_only_for_original_event_scope():
    assert select("push") == {"five": True, "archive": True, "rad": False, "jcp": False, "brazil": True}
    assert select("pull_request") == {"five": True, "archive": True, "rad": True, "jcp": True, "brazil": True}
    assert changed_paths("push", "invalid", "f" * 40) is None
    with pytest.raises(ValueError):
        select("workflow_dispatch", "invalid")


def test_production_jobs_are_separate_and_read_only():
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    assert workflow.count("environment: production") == 4
    assert workflow.count("github.ref == 'refs/heads/main' && github.event_name != 'pull_request'") == 4
    assert "permissions:\n  contents: read" in workflow
    assert "secrets.CLOUDFLARE_API_TOKEN" not in workflow
    assert "CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_READ_TOKEN }}" in workflow


def test_value_replay_preserves_read_only_boundary():
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    assert "CLOUDFLARE_AI_DIAGNOSTIC_TOKEN" not in workflow
    assert "secrets.CLOUDFLARE_API_TOKEN" not in workflow
    assert "verdi-reproduksjon" in workflow
    script = (ROOT / "tools/diagnose_bemobi_five_documents.py").read_text()
    assert "collect_native_replay(query)" in script
    assert "class ReplayBinding" not in script


def test_jcp_readonly_routing():
    assert select("push", changed={"tools/diagnose_bemobi_jcp_settlement.py"})["jcp"]
    assert select("pull_request", changed={"backend/tests/test_bemobi_jcp_settlement.py"})["jcp"]
    assert not select("push", changed={"backend/tests/test_bemobi_jcp_settlement.py"})["jcp"]


def test_brazil_scoped_diagnostic():
    paths = {"tools/diagnose_brazil_sources.py", ".github/workflows/bemobi-diagnostics.yml",
             "tools/select_bemobi_diagnostics.py", "backend/tests/test_brazil_source_diagnostic.py",
             "backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py"}
    assert select("push", changed=paths) == {
        "five": False, "archive": False, "rad": False, "jcp": False, "brazil": True,
    }
    assert select("pull_request", changed=paths)["brazil"]
    assert not select("push", changed={"backend/tests/test_brazil_source_diagnostic.py"})["brazil"]


def test_five_document_shared_workflow_change_is_scoped_and_read_only():
    paths = {"tools/diagnose_bemobi_five_documents.py", ".github/workflows/bemobi-diagnostics.yml",
             "tools/select_bemobi_diagnostics.py", "backend/tests/test_select_bemobi_diagnostics.py",
             "backend/tests/test_bemobi_five_document_diagnostic.py",
             "cloudflare/src/bemobi_document_translation.py", "cloudflare/tests/test_bemobi_financial_rows.py"}
    expected = {"five": True, "archive": False, "rad": False, "jcp": False, "brazil": False}
    assert select("pull_request", changed=paths) == expected
    assert select("push", changed=paths) == expected
    assert select("pull_request", changed=paths | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    assert "secrets.CLOUDFLARE_API_TOKEN" not in workflow
    assert workflow.count("CLOUDFLARE_R2_READ_TOKEN: ${{ secrets.CLOUDFLARE_R2_READ_TOKEN }}") == 1
    assert "CLOUDFLARE_API_TOKEN: ${{ secrets.CLOUDFLARE_READ_TOKEN }}" in workflow


def test_public_source_status_route_and_redaction():
    from diagnose_bemobi_source_status import KEYS, summarize

    scoped = {"tools/diagnose_bemobi_source_status.py", ".github/workflows/bemobi-diagnostics.yml",
              "tools/select_bemobi_diagnostics.py", "backend/tests/test_select_bemobi_diagnostics.py",
              "tools/production_deploy_scope.py", "backend/tests/test_production_deploy_gate.py"}
    assert not any(select("push", changed=scoped).values())
    assert not any(select("pull_request", changed=scoped).values())
    assert select_source_status("push", changed=scoped)
    assert select_source_status("workflow_dispatch", "kildestatus")
    assert select_source_status("workflow_dispatch", "alle")
    assert not select_source_status("workflow_dispatch", "fem-dokumenter")
    assert select("pull_request", changed=scoped | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  diagnose-source-status:", 1)[1]
    assert "secrets." not in job and "environment:" not in job
    assert "github.ref == 'refs/heads/main'" in job
    items = [{"key": key, "status": "OK", "checked_at": "2026-12-04T07:00:00Z",
              "url": "secret", "detail": "secret", "uses_last_good": False} for key in KEYS]
    items[6].update(status="UNKNOWN", checked_at="secret", last_good_at="secret")
    result = summarize({"overall_status": "UNKNOWN", "items": items, "secret": "secret"})
    assert result["items"][6]["status"] == "UNKNOWN"
    assert result["items"][6]["checked_at"] is None
    assert "secret" not in str(result)
    with pytest.raises(ValueError):
        summarize({"items": items[:-1]})


def test_b3_probe_is_pr_only_and_isolated():
    paths = {"tools/probe_b3_index_history.py", "backend/tests/test_b3_index_source_probe.py",
             ".github/workflows/bemobi-diagnostics.yml", "tools/select_bemobi_diagnostics.py",
             "tools/production_deploy_scope.py", "backend/tests/test_select_bemobi_diagnostics.py",
             "docs/b3-index-source-qualification.md"}
    assert not any(select("push", changed=paths).values())
    assert not any(select("pull_request", changed=paths).values())
    assert select("pull_request", changed=paths | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  probe-b3:", 1)[1].split("\n  diagnose-source-status:", 1)[0]
    assert "github.event_name == 'pull_request'" in job
    assert "secrets." not in job and "environment:" not in job
    assert "persist-credentials: false" in job


def test_market_production_check_is_isolated():
    paths = {"tools/diagnose_brazil_market.py", "backend/tests/test_brazil_market_diagnostic.py",
             ".github/workflows/bemobi-diagnostics.yml", "tools/select_bemobi_diagnostics.py",
             "tools/production_deploy_scope.py", "backend/tests/test_select_bemobi_diagnostics.py"}
    assert not any(select("pull_request", changed=paths).values())
    assert not any(select("push", changed=paths).values())
    assert not any(select("workflow_dispatch", "brasil-marked").values())
    assert select("pull_request", changed=paths | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  diagnose-brazil-market:", 1)[1].split("\n  probe-b3:", 1)[0]
    assert "secrets." not in job and "environment:" not in job
    assert "--require-ready" in job


def test_fiscal_probe_is_pr_only_and_isolated():
    paths = {"tools/probe_brazil_fiscal_sources.py", "backend/tests/test_brazil_fiscal_source_probe.py",
             ".github/workflows/bemobi-diagnostics.yml", "tools/select_bemobi_diagnostics.py",
             "tools/production_deploy_scope.py", "backend/tests/test_select_bemobi_diagnostics.py"}
    assert not any(select("pull_request", changed=paths).values())
    assert not any(select("push", changed=paths).values())
    assert select("pull_request", changed=paths | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  probe-fiscal:", 1)[1].split("\n  diagnose-brazil-market:", 1)[0]
    assert "github.event_name == 'pull_request'" in job
    assert "secrets." not in job and "environment:" not in job


def test_political_probe_is_pr_only_and_isolated():
    paths = {"tools/probe_brazil_political_sources.py", "backend/tests/test_brazil_political_source_probe.py",
             ".github/workflows/bemobi-diagnostics.yml", "tools/select_bemobi_diagnostics.py",
             "tools/production_deploy_scope.py", "backend/tests/test_select_bemobi_diagnostics.py"}
    assert not any(select("pull_request", changed=paths).values())
    assert not any(select("push", changed=paths).values())
    assert select("pull_request", changed=paths | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  probe-political:", 1)[1].split("\n  probe-fiscal:", 1)[0]
    assert "github.event_name == 'pull_request'" in job
    assert "secrets." not in job and "environment:" not in job


def test_sovereign_probe_is_pr_only_and_isolated():
    paths = {"tools/probe_brazil_sovereign_yield.py", "backend/tests/test_brazil_sovereign_yield_probe.py",
             ".github/workflows/bemobi-diagnostics.yml", "tools/select_bemobi_diagnostics.py",
             "tools/production_deploy_scope.py", "backend/tests/test_select_bemobi_diagnostics.py",
             "docs/brazil-sovereign-risk-sources.md"}
    assert not any(select("pull_request", changed=paths).values())
    assert not any(select("push", changed=paths).values())
    assert select("pull_request", changed=paths | {"tools/probe_bemobi_cvm_rad.py"})["rad"]
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  probe-sovereign:", 1)[1].split("\n  probe-political:", 1)[0]
    assert "github.event_name == 'pull_request'" in job
    assert "secrets." not in job and "environment:" not in job


def test_brazil_risk_diagnostic_is_isolated():
    paths = {"tools/diagnose_brazil_risk.py", "backend/tests/test_brazil_risk_diagnostic.py",
             ".github/workflows/bemobi-diagnostics.yml", "tools/select_bemobi_diagnostics.py",
             "tools/production_deploy_scope.py", "backend/tests/test_select_bemobi_diagnostics.py"}
    assert not any(select("pull_request", changed=paths).values())
    assert not any(select("push", changed=paths).values())
    assert not any(select("workflow_dispatch", "brasil-risiko").values())
    workflow = (ROOT / ".github/workflows/bemobi-diagnostics.yml").read_text()
    job = workflow.split("\n  diagnose-brazil-risk:",1)[1].split("\n  diagnose-brazil-market:",1)[0]
    assert "--require-ready" in job and "secrets." not in job and "environment:" not in job
