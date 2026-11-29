import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from src.newsweb_fast_check import classify, record_newsweb_fast_check, latest_newsweb_check


def test_fast_check_classification_never_invents_success():
    healthy = {"status": "ok", "history": {"status": "ok", "errors": [], "archived": 0},
               "buybacks": {"status": "ok", "errors": [], "ingested": 0}}
    assert classify(healthy) == "OK"
    assert classify(None) == "DOWN"
    assert classify({"status": "skipped"}) == "DOWN"
    assert classify({"status": "ok"}) == "DOWN"
    assert classify({**healthy, "status": "partial"}) == "DEGRADED"
    assert classify({**healthy, "history": {"status": "error"}}) == "DEGRADED"


def test_write_records_failures_and_does_not_replace_newer_check():
    class Repo:
        def __init__(self):
            self.db = sqlite3.connect(":memory:")
            self.db.row_factory = sqlite3.Row
            self.db.execute("CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT)")

        async def run(self, sql, args):
            self.db.execute(sql, args)

    repo = Repo()
    later = datetime(2026, 11, 29, 8, 30, tzinfo=UTC)
    earlier = datetime(2026, 11, 29, 8, 0, tzinfo=UTC)
    asyncio.run(record_newsweb_fast_check(repo, None, checked_at=later))
    asyncio.run(record_newsweb_fast_check(repo, {"status": "partial"}, checked_at=earlier))
    row = dict(repo.db.execute("SELECT * FROM runtime_state").fetchone())
    assert json.loads(row["value"]) == {"status": "DOWN"}
    assert row["updated_at"] == "2026-11-29T08:30:00.000Z"
    nightly = {"checked_at": "2026-11-29T08:40:00Z", "status": "OK"}
    assert latest_newsweb_check(nightly, row, datetime(2026,11,29,9,tzinfo=UTC)) is nightly
