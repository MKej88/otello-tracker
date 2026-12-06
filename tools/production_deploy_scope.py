"""Conservative production-deploy scope, relative to the actually live revision."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit

SHA = re.compile(r"[0-9a-f]{40}")
# Exact offline-only files; unknown paths always require a deployment.
OFFLINE = frozenset({
    "README.md", "ROADMAP.md", "AGENTS.md",
    # These exact files execute in GitHub Actions or offline tests, never in the Worker.
    "tools/production_deploy_scope.py",
    "backend/tests/test_production_deploy_gate.py",
    "backend/tests/test_cloudflare_diagnostics_workflow.py",
    "backend/tests/test_production_monitor.py",
    "tools/diagnose_bemobi_five_documents.py",
    "tools/diagnose_brazil_sources.py",
    "tools/probe_b3_index_history.py",
    "tools/probe_brazil_fiscal_sources.py",
    "tools/probe_brazil_political_sources.py",
    "tools/probe_brazil_sovereign_yield.py",
    "backend/tests/test_brazil_sovereign_yield_probe.py",
    "docs/brazil-sovereign-risk-sources.md",
    "backend/tests/test_brazil_political_source_probe.py",
    "backend/tests/test_brazil_fiscal_source_probe.py",
    "tools/diagnose_brazil_market.py",
    "tools/diagnose_brazil_risk.py",
    "backend/tests/test_brazil_risk_diagnostic.py",
    "backend/tests/test_brazil_market_diagnostic.py",
    "backend/tests/test_b3_index_source_probe.py",
    "tools/diagnose_bemobi_source_status.py",
    "backend/tests/test_brazil_source_diagnostic.py",
    "tools/select_bemobi_diagnostics.py",
    "backend/tests/test_select_bemobi_diagnostics.py",
    ".github/workflows/bemobi-diagnostics.yml",
    "backend/tests/test_bemobi_five_document_diagnostic.py",
    "cloudflare/tests/test_production_incident_notification.py",
    "cloudflare/tests/test_full_refresh_diagnostic.py",
    "tools/nightly_diagnostic_fallback.py",
    "tools/tests/test_nightly_diagnostic_fallback.py",
    ".github/workflows/cloudflare-workflow-diagnostics.yml",
    ".github/workflows/production-performance.yml",
    "frontend/tools/production-performance.mjs",
    "frontend/tools/performance-diagnostics.mjs",
    "frontend/tools/performance-diagnostics.test.mjs",
    "frontend/tools/performance-screen-state.mjs",
    "frontend/tools/performance-screen-state.test.mjs",
    "frontend/tools/performance-trends.mjs",
    "frontend/tools/performance-trends.test.mjs",
    "frontend/tools/performance-trend-core.mjs",
    "frontend/tools/api-network-phases.mjs",
    "frontend/tools/api-network-phases.test.mjs",
    "frontend/tools/trace-candidates.mjs",
    "frontend/tools/trace-candidates.test.mjs",
    "frontend/tools/cpu-profile-summary.mjs",
    "frontend/tools/cpu-profile-summary.test.mjs",
    "frontend/tools/server-timing.mjs",
    "frontend/tools/server-timing.test.mjs",
})


def offline_only(paths):
    return all(path in OFFLINE or (
        path.startswith("docs/") and path.endswith(".md")
        and all(part not in {"", ".", ".."} for part in path.split("/"))
    ) for path in paths)


class LiveRevisionError(RuntimeError):
    """Only controlled categories and an optional numeric HTTP code."""
    def __init__(self, category, status=None):
        self.category = category
        self.status = status if type(status) is int and 100 <= status <= 599 else None
        super().__init__(category)


def live_revision(public_url, domain):
    try:
        parsed = urlsplit(public_url)
    except ValueError:
        raise LiveRevisionError("invalid_configuration") from None
    if (parsed.scheme != "https" or not domain
            or parsed.netloc.lower() != domain.strip().lower()
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise LiveRevisionError("invalid_configuration")
    url = public_url.rstrip("/") + "/api/health?deploy_scope=" + str(time.time_ns())
    # Use the same ordinary curl client as the successful production acceptance
    # step. No WAF bypass, credentials, custom identity or redirect following.
    # -q disables local curl config; bound time and response size.
    try:
        response = subprocess.run(
            ["curl", "-q", "--silent", "--show-error", "--max-time", "15",
             "--max-filesize", "65536", "--proto", "=https",
             "--header", "Accept: application/json",
             "--header", "Cache-Control: no-cache",
             "--write-out", "\n%{http_code}", "--url", url],
            capture_output=True, timeout=20, check=False,
        )
    except (TimeoutError, subprocess.TimeoutExpired):
        raise LiveRevisionError("timeout") from None
    except OSError:
        raise LiveRevisionError("transport") from None
    if response.returncode == 28:
        raise LiveRevisionError("timeout")
    if response.returncode == 63:
        raise LiveRevisionError("response_too_large")
    if response.returncode:
        raise LiveRevisionError("transport")
    raw, separator, code = response.stdout.rpartition(b"\n")
    if not separator or not re.fullmatch(rb"[0-9]{3}", code):
        raise LiveRevisionError("invalid_payload")
    status = int(code)
    if 300 <= status < 400:
        raise LiveRevisionError("redirect", status)
    if status != 200:
        raise LiveRevisionError("http_status", status)
    if len(raw) > 65536:
        raise LiveRevisionError("response_too_large")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError):
        raise LiveRevisionError("invalid_json") from None
    if not isinstance(payload, dict):
        raise LiveRevisionError("invalid_payload")
    if (payload.get("status") != "ok" or payload.get("service") != "otello-api"
            or payload.get("environment") != "cloudflare"):
        raise LiveRevisionError("health_mismatch")
    revision = payload.get("revision")
    if not isinstance(revision, str) or not SHA.fullmatch(revision):
        raise LiveRevisionError("invalid_revision")
    return revision


def deploy_required(live, target, *, git=subprocess.run):
    if not isinstance(live, str) or not SHA.fullmatch(live) or not SHA.fullmatch(target):
        return True
    try:
        # A missing revision or non-ancestor is not evidence for skipping.
        git(["git", "merge-base", "--is-ancestor", live, target],
            check=True, capture_output=True, timeout=30)
        diff = git(["git", "diff", "--name-only", "--no-renames", "-z", live, target, "--"],
                   check=True, capture_output=True, timeout=30).stdout
        paths = diff.decode("utf-8").split("\0")
        if paths[-1] != "":
            return True
        return not offline_only(paths[:-1])
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


def main():
    required = True
    try:
        revision = live_revision(os.environ.get("CLOUDFLARE_PUBLIC_URL", ""),
                                 os.environ.get("CLOUDFLARE_CUSTOM_DOMAIN", ""))
        required = deploy_required(revision, os.environ["GITHUB_SHA"])
    except LiveRevisionError as exc:
        suffix = f", HTTP {exc.status}" if exc.status is not None else ""
        print(f"Aktiv produksjonsrevisjon kunne ikke bekreftes ({exc.category}{suffix}); behold ordinær utrulling.")
    except Exception:
        # No raw exceptions, credentials, URLs or response bodies in output.
        print("Aktiv produksjonsrevisjon kunne ikke bekreftes (unexpected); behold ordinær utrulling.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
        handle.write(f"required={'true' if required else 'false'}\n")
    print("Produksjonsutrulling nødvendig: " + str(required))


if __name__ == "__main__":
    main()
