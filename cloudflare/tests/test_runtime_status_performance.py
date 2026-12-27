from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src import runtime_status


def test_independent_runtime_status_reads_run_concurrently(monkeypatch) -> None:
    started: list[str] = []
    all_started = asyncio.Event()

    async def read(name: str, result):
        started.append(name)
        if len(started) == 7:
            all_started.set()
        await asyncio.wait_for(all_started.wait(), timeout=0.5)
        return result

    monkeypatch.setattr(
        runtime_status,
        "_latest_jobs",
        lambda _repository: read("jobs", (None, None)),
    )
    monkeypatch.setattr(
        runtime_status,
        "_writer_lock",
        lambda _repository: read("writer_lock", None),
    )
    monkeypatch.setattr(
        runtime_status,
        "_latest_norges_bank_health",
        lambda _repository: read("norges_bank_health", None),
    )
    monkeypatch.setattr(
        runtime_status,
        "norges_bank_fx_coverage",
        lambda _repository: read("fx", {}),
    )
    monkeypatch.setattr(
        runtime_status,
        "dashboard_hot_snapshot_status",
        lambda _repository, *, now: read("hot_snapshot", {}),
    )
    monkeypatch.setattr(
        runtime_status,
        "_current_dashboard_quality",
        lambda _repository: read("dashboard_quality", {"status": "OK", "reasons": []}),
    )
    monkeypatch.setattr(
        runtime_status,
        "_oslo_close_fx_quality",
        lambda _repository, *, now: read("oslo_close_fx", {"status": "OK"}),
    )

    result = asyncio.run(
        runtime_status.runtime_status_summary(
            object(), now=datetime(2026, 9, 19, tzinfo=UTC)
        )
    )

    assert len(started) == 7
    assert result["status"] == "DOWN"


def test_runtime_status_still_propagates_read_errors(monkeypatch) -> None:
    async def fail(*_args, **_kwargs):
        raise RuntimeError("simulert databasefeil")

    monkeypatch.setattr(runtime_status, "_latest_jobs", fail)

    repository = SimpleNamespace(first=AsyncMock(return_value=None), all=AsyncMock(return_value=[]))
    with pytest.raises(RuntimeError, match="simulert databasefeil"):
        asyncio.run(runtime_status.runtime_status_summary(repository))


def test_runtime_status_indexes_preserve_payload_and_bound_history_reads():
    import sqlite3
    from datetime import timedelta
    from pathlib import Path

    migrations = Path(__file__).resolve().parents[1] / "migrations"
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        for file in (
            "0001_initial_schema.sql", "0003_query_indexes.sql",
            "0005_performance_indexes.sql", "0045_fx_coverage_indexes.sql",
        ):
            db.executescript((migrations / file).read_text(encoding="utf-8"))
        db.executemany(
            "INSERT INTO sources(id,code,name,source_type) VALUES(?,?,?,'API')",
            [(1, "NORGES_BANK", "NB"), (2, "EXCHANGERATE_DEV", "EXR"), (3, "ECB", "ECB")],
        )
        start = datetime(2026, 12, 18, 15, 30, tzinfo=UTC)
        db.executemany(
            "INSERT INTO fx_rates(base_currency,quote_currency,observed_at,rate,source_id) VALUES(?,?,?,?,?)",
            [("BRL", "NOK", (start - timedelta(minutes=30*i)).isoformat(), "1.9", 2)
             for i in range(1000)] +
            [(base, "NOK", (start - timedelta(days=i)).isoformat(), "1.9", source)
             for i in range(1000) for base, source in [("BRL", 1), ("USD", 1), ("BRL", 3)]],
        )
        db.executemany(
            "INSERT INTO job_runs(job_name,started_at,status) VALUES(?,?,'SUCCESS')",
            [(name, (start - timedelta(days=day)).isoformat()) for day in reversed(range(900))
             for name in (runtime_status.FULL_JOB, runtime_status.FAST_JOB, "other")],
        )
        db.executemany(
            "INSERT INTO source_health(source_id,checked_at,status) VALUES(?,?,'OK')",
            [(source, start.isoformat()) for _ in range(900) for source in (1, 2, 3)],
        )
        # Latest by id is not always latest by timestamp; preserve original ordering.
        db.execute(
            "INSERT INTO source_health(source_id,checked_at,status) VALUES(1,?,'DEGRADED')",
            ((start - timedelta(days=1)).isoformat(),),
        )
        db.execute(
            "INSERT INTO job_runs(job_name,started_at,status) VALUES(?,?,'FAILED')",
            (runtime_status.FAST_JOB, (start - timedelta(days=1)).isoformat()),
        )

        class Repository:
            def __init__(self):
                self.steps = 0
                self.plans = []
                self.reads = 0

            async def all(self, sql, params=()):
                self.reads += 1
                self.plans.extend(row[-1] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params))

                def tick():
                    self.steps += 1
                    return 0

                db.set_progress_handler(tick, 1)
                try:
                    return [dict(row) for row in db.execute(sql, params)]
                finally:
                    db.set_progress_handler(None, 0)

            async def first(self, sql, params=()):
                return next(iter(await self.all(sql, params)), None)

        now = datetime(2026, 12, 19, 12, tzinfo=UTC)
        before_repo = Repository()
        before = asyncio.run(runtime_status.runtime_status_summary(before_repo, now=now))
        db.executescript((migrations / "0048_runtime_status_indexes.sql").read_text(encoding="utf-8"))
        after_repo = Repository()
        after = asyncio.run(runtime_status.runtime_status_summary(after_repo, now=now))
        assert after == before
        assert after["fast_refresh"]["status"] == "FAILED"
        assert after["norges_bank"]["status"] == "DEGRADED"
        assert after_repo.reads == before_repo.reads
        assert after_repo.steps * 20 < before_repo.steps, (before_repo.steps, after_repo.steps)
        plans = " ".join(after_repo.plans)
        for index in ("idx_runtime_job_name_id", "idx_runtime_source_health_source_id",
                      "idx_runtime_fx_observed_jd"):
            assert index in plans
        assert "idx_job_runs_name_time (job_name=? AND started_at>?)" in plans
