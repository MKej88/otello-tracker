from __future__ import annotations

import sys
import io
from contextlib import redirect_stdout
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cloudflare" / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from verify_after_oslo_close import evaluate, fetch_json, should_verify, http_failure_evidence, main  # noqa: E402
from diagnose_oslo_close_fx import latest_close, safe_attempt, safe_post_close, schedule_summary, diagnostic_close


def dt(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class LiveProbeTests(unittest.TestCase):
    def test_dst_half_day_weekend_and_regular_close(self):
        for iso in ("2026-11-18T16:15:00Z", "2026-07-08T15:15:00Z",
                    "2026-04-01T11:55:00Z", "2026-12-04T17:34:00Z",
                    "2026-07-08T16:15:00Z"):
            self.assertTrue(should_verify(dt(iso)), iso)
        for iso in ("2026-11-18T15:15:00Z", "2026-07-08T14:15:00Z",
                    "2026-12-04T16:02:59Z", "2026-12-07T08:00:00Z"):
            self.assertFalse(should_verify(dt(iso)), iso)
        for iso in ("2026-11-21T16:15:00Z", "2026-12-25T16:15:00Z",
                    "2026-04-05T12:00:00Z", "2026-04-07T06:59:59Z"):
            self.assertTrue(should_verify(dt(iso)), iso)
        self.assertFalse(should_verify(dt("2026-04-07T07:00:00Z")))

    def test_delayed_run_after_midnight_checks_recent_close(self):
        self.assertTrue(should_verify(dt("2026-12-09T01:18:00Z")))
        self.assertTrue(should_verify(dt("2026-12-05T01:00:00Z")))
        self.assertTrue(should_verify(dt("2026-12-09T05:00:00Z")))
        self.assertTrue(should_verify(dt("2026-12-12T04:35:07Z")))
        self.assertTrue(should_verify(dt("2026-12-14T07:59:59Z")))
        self.assertFalse(should_verify(dt("2026-12-14T08:00:00Z")))
        self.assertFalse(should_verify(dt("2026-12-07T08:00:00Z")))

    @patch("verify_after_oslo_close.fetch_json")
    @patch("verify_after_oslo_close.datetime")
    def test_delayed_saturday_verifies_friday_and_rejects_wrong_date(self, clock, fetch):
        clock.now.return_value = dt("2026-12-12T04:35:07Z")
        healthy = {"ready": True, "status": "ready", "fx_movement": {"ready": True},
                   "otec_effect": {"ready": True}, "oslo_close_at": "2026-12-11T15:25:00Z"}
        fetch.return_value = healthy
        with patch.object(sys, "argv", ["verify"]), redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main(), 0)
        self.assertIn("Target Oslo close: 2026-12-11T15:25:00Z", log.getvalue())
        self.assertIn("verified", log.getvalue())
        fetch.return_value = {**healthy, "oslo_close_at": "2026-12-10T15:25:00Z"}
        with patch.object(sys, "argv", ["verify"]), redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main(), 1)
        self.assertIn("session:wrong_close_date", log.getvalue())
        self.assertEqual(fetch.call_count, 2)

    @patch("verify_after_oslo_close.fetch_json")
    @patch("verify_after_oslo_close.datetime")
    def test_after_reopening_does_not_claim_public_verification(self, clock, fetch):
        clock.now.return_value = dt("2026-12-14T08:00:00Z")
        with patch.object(sys, "argv", ["verify"]), redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main(), 0)
        self.assertIn("public data not verified", log.getvalue())
        with patch.object(sys, "argv", ["verify", "--force"]), redirect_stdout(io.StringIO()) as log:
            self.assertEqual(main(), 1)
        self.assertIn("read-only D1 diagnostics", log.getvalue())
        fetch.assert_not_called()

    @patch("verify_after_oslo_close.time.sleep")
    @patch("verify_after_oslo_close.urlopen")
    def test_retry_transient_http_failure(self, opener, sleep):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"ready": true}'
        opener.side_effect = [
            HTTPError("https://example.test", 503, "unavailable", {}, None),
            HTTPError("https://example.test", 429, "limited", {}, None),
            response,
        ]
        self.assertEqual(fetch_json("https://example.test"), {"ready": True})
        self.assertEqual(opener.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 5])

    @patch("verify_after_oslo_close.time.sleep")
    @patch("verify_after_oslo_close.urlopen")
    def test_permanent_http_and_invalid_json_fail_closed(self, opener, sleep):
        opener.side_effect = HTTPError("https://example.test", 403, "forbidden", {}, None)
        with self.assertRaises(HTTPError):
            fetch_json("https://example.test")
        self.assertEqual(opener.call_count, 1)
        sleep.assert_not_called()
        opener.reset_mock()
        opener.side_effect = None
        opener.return_value.__enter__.return_value.status = 200
        opener.return_value.__enter__.return_value.read.return_value = b'not json'
        with self.assertRaises(ValueError):
            fetch_json("https://example.test")
        self.assertEqual(opener.call_count, 1)
        sleep.assert_not_called()

    def test_http_403_evidence_does_not_claim_data_failure_or_success(self):
        error = HTTPError("https://example.test/private", 403, "forbidden",
                          {"CF-Ray":"abcdef1234567890-OSL", "cf-mitigated":"challenge",
                           "Set-Cookie":"private"}, None)
        self.assertEqual(http_failure_evidence(error), {
            "http_status":403, "category":"access_denied",
            "cloudflare_challenge":True, "cf_ray":"abcdef1234567890-OSL",
            "public_data_verified":False,
        })
        bad = HTTPError("https://example.test", 403, "forbidden",
                        {"CF-Ray":"arbitrary private string"}, None)
        self.assertIsNone(http_failure_evidence(bad)["cf_ray"])
        self.assertFalse(http_failure_evidence(bad)["cloudflare_challenge"])

    def test_explicit_historical_close_is_bounded_and_completed(self):
        now = dt("2026-12-10T06:00:00Z")
        self.assertEqual(diagnostic_close(now, "2026-12-04"), dt("2026-12-04T15:25:00Z"))
        self.assertEqual(diagnostic_close(now), latest_close(now))
        for value in ("2026-12-05", "2026-12-10", "2026-10-01"):
            with self.assertRaises(ValueError):
                diagnostic_close(now, value)

    def test_latest_completed_session_on_weekend_and_before_close(self):
        expected = dt("2026-12-04T15:25:00Z")
        self.assertEqual(latest_close(dt("2026-12-05T12:00:00Z")), expected)
        self.assertEqual(latest_close(dt("2026-12-07T08:00:00Z")), expected)

    def test_cron_drift_is_not_reported_as_healthy(self):
        value = schedule_summary({"schedules": [{"cron": "*/30 * * * *"}]},
                                 ["*/30 * * * *", "37-43 14,15 * * mon-fri"])
        self.assertEqual(value["status"], "mismatch")
        self.assertEqual(value["missing"], ["37-43 14,15 * * mon-fri"])
        with self.assertRaises(ValueError):
            schedule_summary({}, ["*/30 * * * *"])

    def test_diagnostics_only_expose_allowlisted_fields(self):
        import json
        error = {"status": "error", "reason": "capture_exception",
                 "error_type": "TimeoutError", "secret": "never log"}
        attempt = safe_attempt({"value": json.dumps(error)})
        self.assertEqual(attempt["error_type"], "TimeoutError")
        self.assertNotIn("secret", attempt)
        result = safe_post_close({"value": json.dumps({
            "card_status": "missing_reference", "fx_ready": False,
            "steps": {"fx_reference": error, "private": error},
        })})
        self.assertEqual(list(result["steps"]), ["fx_reference"])
        self.assertNotIn("secret", result["steps"]["fx_reference"])

    def test_validates_all_three_cards_without_fabricating_reference(self):
        healthy = {
            "ready": True, "status": "ready",
            "fx_movement": {"ready": True},
            "otec_effect": {"ready": True},
        }
        self.assertEqual(evaluate(healthy), [])
        bad = {
            "ready": False, "status": "missing_reference",
            "fx_movement": {"ready": False, "reason": "missing_oslo_close_fx_reference"},
        }
        self.assertEqual(evaluate(bad), [
            "bemobi:missing_reference",
            "brlnok:missing_oslo_close_fx_reference",
            "otec:missing_effect",
        ])
        self.assertEqual(evaluate({**healthy, "fx_movement": {"ready": False}}, require_fx=False), [])


if __name__ == "__main__":
    unittest.main()
