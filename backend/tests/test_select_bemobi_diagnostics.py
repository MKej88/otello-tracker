"""Regression tests for unified read-only diagnostics routing."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from select_bemobi_diagnostics import changed_paths, select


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
