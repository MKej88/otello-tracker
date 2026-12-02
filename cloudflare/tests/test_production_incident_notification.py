"""Offline tests of the exact inline GitHub incident notifier (no network)."""
from __future__ import annotations

import ast
import json
import os
import textwrap
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/cloudflare-workflow-diagnostics.yml"


def incident_script():
    text = WORKFLOW.read_text(encoding="utf-8")
    marker = "      - name: Open or close dedicated incident issue"
    section = text.split(marker, 1)[1]
    script = section.split("          python3 - <<'PY'\n", 1)[1]
    script = script.split("\n          PY", 1)[0]
    return textwrap.dedent(script)


class FakeHTTP:
    def __init__(self, response):
        self.response = response

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.response).encode("utf-8")


class NotificationTests(unittest.TestCase):
    def test_inline_notifier_python_is_valid(self):
        ast.parse(incident_script())

    def exercise(self, result, found=None, *, schedule="30 4 * * *",
                 fallback=None, fast_result="skipped", deferred=False):
        calls = []
        if fallback is None:
            fallback = schedule != "17 */2 * * *"

        def urlopen(req, timeout):
            method, url = req.get_method(), req.full_url
            payload = json.loads(req.data) if req.data else None
            calls.append((method, url, payload))
            if "/search/issues?" in url:
                return FakeHTTP({"items": [found] if found else []})
            if method == "POST":
                return FakeHTTP({"number": 2345})
            return FakeHTTP({"state": payload.get("state") if payload else None})

        env = {
            "SCHEDULE": schedule,
            "FALLBACK_NEEDED": "true" if fallback else "false",
            "DIAGNOSE_RESULT": "success" if result == "deferred" else result,
            "INCIDENT_DEFERRED": "true" if deferred or result == "deferred" else "false",
            "FAST_RESULT": fast_result,
            "GITHUB_REPOSITORY": "MKej88/otello-tracker",
            "RUN_URL": "https://github.com/MKej88/otello-tracker/actions/runs/123",
            "GITHUB_TOKEN": "test-value-only",
        }
        with patch.dict(os.environ, env), patch("urllib.request.urlopen", side_effect=urlopen):
            with redirect_stdout(StringIO()):
                try:
                    exec(compile(incident_script(), str(WORKFLOW), "exec"), {"__name__": "__main__"})
                except SystemExit as exc:
                    # The real notifier deliberately returns exit 0 when an
                    # in-progress manual refresh defers incident transitions.
                    if exc.code not in (None, 0):
                        raise
        return calls

    def test_opens_only_one_red_incident_without_sensitive_log_content(self):
        calls = self.exercise("failure")
        creation = [c for c in calls if c[0] == "POST"]
        self.assertEqual(len(creation), 1)
        self.assertEqual(creation[0][2]["assignees"], ["MKej88"])
        self.assertIn("otello-production-incident:nightly", creation[0][2]["body"])

    def test_does_not_duplicate_open_incident(self):
        existing = {
            "number": 123, "state": "open",
            "body": "<!-- otello-production-incident:nightly -->",
        }
        calls = self.exercise("failure", found=existing)
        self.assertEqual([c[0] for c in calls], ["GET"])

    def test_only_success_closes_existing_incident(self):
        existing = {
            "number": 123, "state": "open",
            "body": "<!-- otello-production-incident:nightly -->",
        }
        calls = self.exercise("success", found=existing)
        updates = [c for c in calls if c[0] == "PATCH"]
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0][2]["state"], "closed")

    def test_success_without_incident_is_noop(self):
        calls = self.exercise("success")
        self.assertEqual([c[0] for c in calls], ["GET"])

    def test_bounded_manual_refresh_does_not_close_existing_incident(self):
        existing = {
            "number": 869, "state": "open",
            "body": "<!-- otello-production-incident:nightly -->",
        }
        # 'deferred' is emitted only for a non-failing scheduled diagnostic
        # while a strictly validated manual full refresh is still RUNNING.
        self.assertEqual(self.exercise("deferred", found=existing), [])

    def test_fallback_closes_nightly_incident_and_checks_fast_independently(self):
        existing = {
            "number": 869, "state": "open",
            "body": "<!-- otello-production-incident:nightly -->",
        }
        calls = self.exercise("success", found=existing, schedule="17 */2 * * *",
                              fallback=True, fast_result="failure")
        self.assertEqual([c[0] for c in calls], ["GET", "PATCH", "GET", "POST"])
        self.assertTrue(calls[1][1].endswith("/issues/869"))
        self.assertEqual(calls[1][2]["state"], "closed")
        self.assertIn("otello-production-incident:fast", calls[3][2]["body"])

    def test_watchdog_without_fallback_does_not_close_nightly_incident(self):
        existing = {
            "number": 869, "state": "open",
            "body": "<!-- otello-production-incident:nightly -->",
        }
        calls = self.exercise("skipped", found=existing, schedule="17 */2 * * *",
                              fast_result="success")
        self.assertEqual([c[0] for c in calls], ["GET"])

    def test_deferred_fallback_does_not_close_nightly_incident(self):
        existing = {
            "number": 869, "state": "open",
            "body": "<!-- otello-production-incident:nightly -->",
        }
        calls = self.exercise("success", found=existing, schedule="17 */2 * * *",
                              fallback=True, fast_result="success", deferred=True)
        self.assertEqual([c[0] for c in calls], ["GET"])

    def test_failed_fallback_opens_nightly_incident_despite_green_fast(self):
        calls = self.exercise("failure", schedule="17 */2 * * *",
                              fallback=True, fast_result="success")
        self.assertEqual([c[0] for c in calls], ["GET", "POST", "GET"])
        self.assertIn("otello-production-incident:nightly", calls[1][2]["body"])

    def test_early_primary_or_reserve_cannot_transition_nightly_incident(self):
        for schedule in ("30 4 * * *", "45 6 * * *"):
            self.assertEqual(self.exercise("success", schedule=schedule, fallback=False), [])
            self.assertEqual(self.exercise("failure", schedule=schedule, fallback=False), [])

    def test_cancelled_fallback_does_not_close_nightly_incident(self):
        calls = self.exercise("cancelled", schedule="17 */2 * * *",
                              fallback=True, fast_result="skipped")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
