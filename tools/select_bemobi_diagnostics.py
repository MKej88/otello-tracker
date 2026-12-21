"""Route Bemobi read-only diagnostics without widening production permissions."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

COMMON = {
    ".github/workflows/bemobi-diagnostics.yml",
    "tools/select_bemobi_diagnostics.py",
}
FIVE = {"tools/diagnose_bemobi_five_documents.py"}
SOURCE_252_SCOPE = FIVE | COMMON | {"backend/tests/test_bemobi_five_document_diagnostic.py"}
ARCHIVE = {"tools/audit_bemobi_translation_archive.py"}
RAD = {"tools/probe_bemobi_cvm_rad.py"}
JCP = {"tools/diagnose_bemobi_jcp_settlement.py"}
BRAZIL = {"tools/diagnose_brazil_sources.py"}
BRAZIL_TEST = {"backend/tests/test_brazil_source_diagnostic.py"}
SOVEREIGN = {"tools/probe_brazil_sovereign_yield.py", "backend/tests/test_brazil_sovereign_yield_probe.py"}
SOVEREIGN_SCOPE = SOVEREIGN | COMMON | {"backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py", "docs/brazil-sovereign-risk-sources.md"}
POLITICAL = {"tools/probe_brazil_political_sources.py", "backend/tests/test_brazil_political_source_probe.py"}
POLITICAL_SCOPE = POLITICAL | COMMON | {"backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py"}
FISCAL = {"tools/probe_brazil_fiscal_sources.py", "backend/tests/test_brazil_fiscal_source_probe.py"}
FISCAL_SCOPE = FISCAL | COMMON | {"backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py"}
RISK = {"tools/diagnose_brazil_risk.py", "backend/tests/test_brazil_risk_diagnostic.py"}
RISK_SCOPE = RISK | COMMON | {"backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py"}
MARKET = {"tools/diagnose_brazil_market.py", "backend/tests/test_brazil_market_diagnostic.py"}
MARKET_SCOPE = MARKET | COMMON | {"backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py"}
B3 = {"tools/probe_b3_index_history.py", "backend/tests/test_b3_index_source_probe.py"}
B3_SCOPE = B3 | COMMON | {"backend/tests/test_select_bemobi_diagnostics.py", "tools/production_deploy_scope.py", "backend/tests/test_production_deploy_gate.py", "docs/b3-index-source-qualification.md"}
SOURCE_STATUS = {"tools/diagnose_bemobi_source_status.py"}
SOURCE_STATUS_SCOPE = SOURCE_STATUS | COMMON | {
    "backend/tests/test_select_bemobi_diagnostics.py",
    "tools/production_deploy_scope.py",
    "backend/tests/test_production_deploy_gate.py",
}


def select_source_status(event: str, choice: str = "", changed: set[str] | None = None) -> bool:
    if event == "workflow_dispatch":
        return choice in {"kildestatus", "alle"}
    return event in {"push", "pull_request"} and (changed is None or bool(changed & SOURCE_STATUS))


def select(event: str, choice: str = "", changed: set[str] | None = None) -> dict[str, bool]:
    if event == "workflow_dispatch":
        if choice not in {"fem-dokumenter", "verdi-reproduksjon", "oversettelsesarkiv", "cvm-kilder", "oppgjor-jcp", "brasil-kilder", "brasil-marked", "brasil-risiko", "kildestatus", "alle"}:
            raise ValueError("Ugyldig kontrollvalg")
        return {
            "five": choice in {"fem-dokumenter", "verdi-reproduksjon", "alle"},
            "archive": choice in {"oversettelsesarkiv", "alle"},
            "rad": choice in {"cvm-kilder", "alle"},
            "jcp": choice in {"oppgjor-jcp", "alle"},
            "brazil": choice in {"brasil-kilder", "alle"},
        }
    if event not in {"push", "pull_request"}:
        raise ValueError("Uventet hendelse")
    pr = event == "pull_request"
    if changed == SOURCE_252_SCOPE:
        # Validate the targeted diagnostic in PR CI and dispatch the live read separately.
        return {"five": pr, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & SOVEREIGN and changed <= SOVEREIGN_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & POLITICAL and changed <= POLITICAL_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & FISCAL and changed <= FISCAL_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & RISK and changed <= RISK_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & MARKET and changed <= MARKET_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & B3 and changed <= B3_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed and changed & SOURCE_STATUS and changed <= SOURCE_STATUS_SCOPE:
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": False}
    brazil = bool(changed and changed & (BRAZIL | (BRAZIL_TEST if pr else set())))
    # A scoped Brazil change must not rerun unrelated live diagnostics solely
    # because its route is introduced or updated in the shared workflow.
    if brazil and changed and changed <= (BRAZIL | BRAZIL_TEST | COMMON | {
        "backend/tests/test_select_bemobi_diagnostics.py",
        "tools/production_deploy_scope.py", "backend/tests/test_production_deploy_gate.py",
    }):
        return {"five": False, "archive": False, "rad": False, "jcp": False, "brazil": True}
    # The shared workflow is edited only to change the five-document GET step
    # in this narrowly scoped change. Do not run unrelated live CVM probes.
    if changed and changed & FIVE and changed <= (FIVE | COMMON | {
        "backend/tests/test_bemobi_five_document_diagnostic.py",
        "backend/tests/test_select_bemobi_diagnostics.py",
        "cloudflare/src/bemobi_document_translation.py",
        "cloudflare/tests/test_bemobi_financial_rows.py",
    }):
        return {"five": True, "archive": False, "rad": False, "jcp": False, "brazil": False}
    if changed is None or changed & COMMON:
        return {"five": True, "archive": True, "rad": pr, "jcp": bool(changed and changed & JCP) or pr, "brazil": changed is None or brazil}
    return {
        "five": bool(changed & (FIVE | ({"backend/tests/test_bemobi_five_document_diagnostic.py"} if pr else set()))),
        "archive": bool(changed & (ARCHIVE | ({"backend/tests/test_bemobi_translation_archive_audit.py"} if pr else set()))),
        "rad": pr and bool(changed & RAD),
        "jcp": bool(changed & (JCP | ({"backend/tests/test_bemobi_jcp_settlement.py"} if pr else set()))),
        "brazil": brazil,
    }


def changed_paths(event: str, base: str, head: str) -> set[str] | None:
    # The event supplies commit hashes, never shell commands or arbitrary refs.
    import re

    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) and sha != "0" * 40 for sha in (base, head)):
        return None
    revision = base + ("..." if event == "pull_request" else "..") + head
    try:
        raw = subprocess.check_output(
            ["git", "diff", "--name-only", "-z", "--no-renames", revision, "--"],
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return set(os.fsdecode(path) for path in raw.split(b"\0") if path)


def main() -> None:
    event = os.environ["EVENT_NAME"]
    changed = None
    if event != "workflow_dispatch":
        changed = changed_paths(event, os.environ.get("BASE_SHA", ""), os.environ.get("HEAD_SHA", ""))
        if changed is None:
            print("::warning::Endringsgrunnlaget er utilgjengelig; kjører alle relevante lesekontroller.")
    choice = os.environ.get("MANUAL_CHOICE", "")
    results = select(event, choice, changed)
    results["source_status"] = select_source_status(event, choice, changed)
    results["b3"] = event == "pull_request" and changed is not None and bool(changed & B3)
    results["fiscal"] = event == "pull_request" and changed is not None and bool(changed & FISCAL)
    results["political"] = event == "pull_request" and changed is not None and bool(changed & POLITICAL)
    results["sovereign"] = event == "pull_request" and changed is not None and bool(changed & SOVEREIGN)
    results["risk"] = (event == "workflow_dispatch" and choice == "brasil-risiko") or (event == "pull_request" and changed is not None and bool(changed & RISK))
    results["market"] = (event == "workflow_dispatch" and choice == "brasil-marked") or (event == "pull_request" and changed is not None and bool(changed & MARKET))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for key, value in results.items():
            output.write(f"{key}={str(value).lower()}\n")


if __name__ == "__main__":
    main()
