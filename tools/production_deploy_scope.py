"""Conservative production-deploy scope, relative to the actually live revision."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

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
    request = Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    try:
        with urlopen(request, timeout=15) as response:
            if response.geturl() != url:
                raise LiveRevisionError("redirect")
            if response.status != 200:
                raise LiveRevisionError("http_status", response.status)
            raw = response.read(65537)
    except HTTPError as exc:
        raise LiveRevisionError("http_status", exc.code) from None
    except TimeoutError:
        raise LiveRevisionError("timeout") from None
    except URLError as exc:
        category = "timeout" if isinstance(exc.reason, TimeoutError) else "transport"
        raise LiveRevisionError(category) from None
    except OSError:
        raise LiveRevisionError("transport") from None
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
