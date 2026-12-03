from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nightly_diagnostic_watchdog import published_for_target, run_watchdog, watchdog_due


NOW = datetime(2026, 11, 29, 7, 30, tzinfo=UTC)
BODY = """- Publisert: `2026-11-29T07:00:00Z`
- Datadato: `2026-11-28`
- Run-ID: `123`
- Samlet status: **ADVARSEL**
| GitHub Actions – diagnose | success |
| D1-produksjonsdiagnose | ADVARSEL |
"""


class Repository:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT);
            CREATE TABLE job_runs(id INTEGER PRIMARY KEY,job_name TEXT,status TEXT,
                started_at TEXT,finished_at TEXT,metadata_json TEXT);
        """)
        self.db.execute("INSERT INTO job_runs VALUES (1,?,?,?,?,?)", (
            "cloudflare_full_refresh", "SUCCESS", "2026-11-29T03:35:00Z",
            "2026-11-29T03:50:00Z", json.dumps({"target_date": "2026-11-28",
                "preflight": {"ready": True}, "nav": {"status": "ok"}})))
        self.db.execute("INSERT INTO job_runs VALUES (2,?,?,?,?,?)", (
            "cloudflare_full_refresh", "SUCCESS", "2026-11-28T03:35:00Z",
            "2026-11-28T03:50:00Z", json.dumps({"target_date": "2026-11-27"})))

    async def first(self, sql, params=()):
        rows = await self.all(sql, params)
        return rows[0] if rows else None

    async def all(self, sql, params=()):
        return [dict(row) for row in self.db.execute(sql, params).fetchall()]

    async def run(self, sql, params=()):
        self.db.execute(sql, params)


class WatchdogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.repo = Repository()
        self.reader = AsyncMock(return_value=BODY)
        self.notify = AsyncMock(return_value={"status": "sent"})

    async def check(self, now=NOW):
        return await run_watchdog(None, now=now, repository=self.repo,
                                  reader=self.reader, notifier=self.notify)

    def test_window_and_freshness(self):
        self.assertTrue(watchdog_due(NOW))
        self.assertTrue(watchdog_due(NOW.replace(hour=8, minute=0)))
        self.assertFalse(watchdog_due(NOW.replace(hour=4)))
        self.assertFalse(watchdog_due(NOW.replace(hour=6, minute=0)))
        self.assertTrue(published_for_target(BODY, NOW))
        self.assertFalse(published_for_target(BODY.replace("2026-11-28", "2026-11-27"), NOW))
        self.assertFalse(published_for_target(BODY.replace("07:00", "00:45"), NOW))
        self.assertFalse(published_for_target(BODY.replace("success", "skipped"), NOW))

    async def test_published_no_alert(self):
        self.assertEqual((await self.check())["status"], "published")
        self.notify.assert_not_awaited()

    async def test_stale_issue_fallback_once_and_correct_date(self):
        self.reader.return_value = BODY.replace("2026-11-28", "2026-11-27")
        result = await self.check()
        self.assertEqual(result["evidence"]["full_job"]["id"], 1)
        self.assertEqual(result["evidence"]["full_status"], "SUCCESS")
        self.assertEqual(result["notification"]["status"], "sent")
        self.assertEqual((await self.check(NOW.replace(hour=8, minute=0)))["reason"], "already_claimed")
        self.notify.assert_awaited_once()

    async def test_github_unavailable_does_not_claim_healthy(self):
        self.reader.side_effect = RuntimeError("unavailable")
        result = await self.check()
        self.assertIn("kunne ikke leses", result["reason"])
        self.assertEqual(result["status"], "fallback_checked")
        self.notify.assert_awaited_once()

    async def test_ambiguous_email_not_repeated(self):
        self.reader.return_value = ""
        self.notify.side_effect = TimeoutError()
        self.assertEqual((await self.check())["notification"]["status"], "error_or_unknown")
        self.assertEqual((await self.check())["reason"], "already_claimed")
        self.notify.assert_awaited_once()

    async def test_outside_window_no_io(self):
        self.assertEqual((await self.check(NOW.replace(hour=4)))["reason"], "not_due")
        self.reader.assert_not_awaited()
        self.notify.assert_not_awaited()

    async def test_missing_target_not_replaced_by_old_success(self):
        self.repo.db.execute("DELETE FROM job_runs WHERE id=1")
        self.reader.return_value = ""
        self.assertEqual((await self.check())["evidence"]["full_status"], "MANGLER")


if __name__ == "__main__":
    unittest.main()
