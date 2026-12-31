from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
import runtime_status
from dashboard_hot_snapshot import SNAPSHOT_VERSION, STATE_KEY
from fastapi.testclient import TestClient

from src import app as api

EXPECTED_TARGET = "2026-12-26"
PREVIOUS_TARGET = "2026-12-25"


class SQLiteRepository:
    def __init__(self, db):
        self.db = db

    async def all(self, sql, params=()):
        return [dict(row) for row in self.db.execute(sql, params)]

    async def first(self, sql, params=()):
        row = self.db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def add_full(self, target, started, *, status="SUCCESS", finished=None):
        self.db.execute(
            """INSERT INTO job_runs
               (job_name, started_at, finished_at, status, metadata_json, records_written)
               VALUES (?, ?, ?, ?, ?, 12)""",
            (
                runtime_status.FULL_JOB,
                started,
                finished,
                status,
                json.dumps(
                    {"target_date": target, "source_health": {"NORGES_BANK": "OK"}}
                ),
            ),
        )


@pytest.fixture
def runtime_client(monkeypatch):
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    for migration in (
        "0001_initial_schema.sql",
        "0003_query_indexes.sql",
        "0005_performance_indexes.sql",
        "0045_fx_coverage_indexes.sql",
        "0048_runtime_status_indexes.sql",
    ):
        db.executescript((migrations / migration).read_text(encoding="utf-8"))
    repository = SQLiteRepository(db)
    repository.add_full(
        PREVIOUS_TARGET,
        "2026-12-26T03:35:10Z",
        finished="2026-12-26T04:04:00Z",
    )
    db.execute(
        """INSERT INTO job_runs(job_name, started_at, finished_at, status)
           VALUES (?, '2026-12-27T04:01:00Z', '2026-12-27T04:10:00Z', 'SUCCESS')""",
        (runtime_status.FAST_JOB,),
    )
    db.execute(
        "INSERT INTO sources(id, code, name, source_type) VALUES (1, 'NORGES_BANK', 'NB', 'API')"
    )
    db.execute(
        "INSERT INTO source_health(source_id, checked_at, status) VALUES (1, '2026-12-27T04:10:00Z', 'OK')"
    )
    db.executemany(
        """INSERT INTO fx_rates(base_currency, quote_currency, observed_at, rate, source_id)
           VALUES (?, 'NOK', '2026-12-23T15:00:00Z', ?, 1)""",
        [("BRL", "1.9"), ("USD", "10")],
    )
    generated_at = "2026-12-27T04:10:00Z"
    snapshot = {
        "version": SNAPSHOT_VERSION,
        "generated_at": generated_at,
        "summary": {},
        "economic": {},
        "quotes": {},
        "buyback": {},
        "events": {},
    }
    db.execute(
        "INSERT INTO runtime_state(key, value, updated_at) VALUES (?, ?, ?)",
        (STATE_KEY, json.dumps(snapshot), generated_at),
    )
    monkeypatch.setattr(api, "_repository", lambda _request: repository)

    class Clock(datetime):
        now_utc = datetime.fromisoformat("2026-12-27T05:00:00Z")

        @classmethod
        def now(cls, tz=None):
            return cls.now_utc.astimezone(tz)

    monkeypatch.setattr(runtime_status, "datetime", Clock)
    try:
        with TestClient(api.app) as client:

            def get(at="05:00:00"):
                Clock.now_utc = datetime.fromisoformat(f"2026-12-27T{at}Z")
                response = client.get("/api/dashboard/runtime-status")
                assert response.status_code == 200
                assert response.headers["cache-control"] == "public, max-age=15"
                assert response.headers["cloudflare-cdn-cache-control"] == (
                    "public, max-age=30, stale-while-revalidate=60"
                )
                payload = response.json()
                assert payload["ready"] is True
                assert payload["hot_snapshot"]["cache_status"] == "HIT"
                assert payload["fx"]["current"] is True
                assert payload["fast_refresh"]["status"] == "SUCCESS"
                return payload

            yield repository, get
    finally:
        db.close()


def test_older_manual_success_cannot_hide_missed_nightly_run(runtime_client):
    repository, get = runtime_client
    before_deadline = get("04:29:59")
    assert before_deadline["status"] == "OK"
    assert before_deadline["full_refresh"]["stale"] is False
    at_deadline = get("04:30:00")
    assert at_deadline["status"] == "DEGRADED"
    assert at_deadline["full_refresh"]["reason"] == "missed_daily_run"

    repository.add_full(
        PREVIOUS_TARGET,
        "2026-12-27T04:38:00Z",
        finished="2026-12-27T04:50:00Z",
    )
    after_backfill = get()
    full = after_backfill["full_refresh"]
    assert full["target_date"] == PREVIOUS_TARGET
    assert full["status"] == "SUCCESS"
    assert full["records_written"] == 12
    assert full["source_health"] == {"NORGES_BANK": "OK"}
    assert after_backfill["status"] == "DEGRADED"
    assert full["stale"] is True
    assert full["reason"] == "missed_daily_run"


def test_expected_date_success_counts_before_schedule_and_after_backfill(
    runtime_client,
):
    repository, get = runtime_client
    repository.add_full(
        EXPECTED_TARGET,
        "2026-12-27T03:15:00Z",
        finished="2026-12-27T03:30:00Z",
    )
    after_success = get()
    assert after_success["status"] == "OK"
    assert after_success["full_refresh"]["target_date"] == EXPECTED_TARGET

    repository.add_full(
        PREVIOUS_TARGET,
        "2026-12-27T04:38:00Z",
        finished="2026-12-27T04:50:00Z",
    )
    after_backfill = get()
    assert after_backfill["status"] == "OK"
    assert after_backfill["full_refresh"]["target_date"] == PREVIOUS_TARGET
    assert after_backfill["full_refresh"]["stale"] is False
    assert after_backfill["hot_snapshot"] == after_success["hot_snapshot"]
    assert after_backfill["fast_refresh"] == after_success["fast_refresh"]


def test_historical_partial_does_not_count_as_success(runtime_client):
    repository, get = runtime_client
    repository.add_full(
        EXPECTED_TARGET,
        "2026-12-27T03:35:00Z",
        status="PARTIAL",
        finished="2026-12-27T04:20:00Z",
    )
    repository.add_full(
        PREVIOUS_TARGET,
        "2026-12-27T04:38:00Z",
        finished="2026-12-27T04:50:00Z",
    )
    payload = get()
    assert payload["status"] == "DEGRADED"
    assert payload["full_refresh"]["reason"] == "missed_daily_run"


@pytest.mark.parametrize(
    ("status", "owner", "public_status", "overall_status", "reason"),
    [
        ("RUNNING", f"full:{EXPECTED_TARGET}:recovery", "RUNNING", "OK", None),
        ("RUNNING", None, "FAILED", "DEGRADED", "writer_lease_inactive"),
        ("PARTIAL", None, "PARTIAL", "DEGRADED", None),
        ("FAILED", None, "FAILED", "DEGRADED", None),
    ],
)
def test_expected_date_job_keeps_its_own_status(
    runtime_client,
    status,
    owner,
    public_status,
    overall_status,
    reason,
):
    repository, get = runtime_client
    repository.add_full(EXPECTED_TARGET, "2026-12-27T04:38:00Z", status=status)
    if owner:
        repository.db.execute(
            """INSERT INTO runtime_state(key, value, updated_at)
               VALUES (?, ?, '2026-12-27T04:38:00Z')""",
            (runtime_status.WRITER_LOCK_KEY, f"{owner}|2026-12-27T05:15:00Z"),
        )
    payload = get()
    assert payload["status"] == overall_status
    assert payload["full_refresh"]["status"] == public_status
    assert payload["full_refresh"]["reason"] == reason
