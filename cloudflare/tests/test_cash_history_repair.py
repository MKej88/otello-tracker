from __future__ import annotations

import asyncio
import json

import cash_history_repair as repair


def row(day="2026-11-30", cash="100", cumulative="0"):
    return {
        "estimate_date": day, "period_start_date": "2026-06-30",
        "cash_nok": cash, "cumulative_known_movements_nok": cumulative,
        "core_cash_nok": cash, "full_cash_nok": cash,
        "composition_json": json.dumps([{"key": "cash", "details": {
            "reported_cash_mnok": float(cash)/1000000}}]),
    }


MOVEMENT = {
    "movement_date": "2026-11-30", "movement_type": "OTELLO_BUYBACK_DAILY",
    "amount_nok": "-530826.52", "description": "",
}


def test_late_daily_buyback_affects_only_later_dates():
    assert not repair._needs_replay(row("2026-11-27"), [MOVEMENT])
    assert repair._needs_replay(row(), [MOVEMENT])
    fixed = row(cash="469173.48", cumulative="-530826.52")
    assert not repair._needs_replay(fixed, [MOVEMENT])


def test_cross_anchor_and_incomplete_layer_replay():
    weekly = dict(MOVEMENT, movement_type="OTELLO_BUYBACK",
                  description="during 2026-06-29–2026-07-03",
                  movement_date="2026-07-03")
    assert not repair._needs_replay(row(), [weekly])
    for key, value in [("core_cash_nok", "101"), ("full_cash_nok", "101"),
                       ("composition_json", "[]")]:
        item = row()
        item[key] = value
        assert repair._needs_replay(item, [weekly])


class FakeRepository:
    def __init__(self):
        self.rows = [row("2026-11-27"), row()]
        self.calls = []

    async def all(self, sql, params):
        self.calls.append((sql, params))
        if "FROM cash_daily_estimates c" in sql:
            return self.rows
        assert "FROM cash_movements" in sql
        return [MOVEMENT]


def test_replay_uses_existing_model_and_invalidates_materialized_history(monkeypatch):
    repo = FakeRepository()
    calls = []

    def layer(name):
        async def refresh(repository, day):
            assert repository is repo
            calls.append((name, day))
            return {"status": "ok"}
        return refresh

    async def point(repository, day):
        calls.append(("point", day))
        return {"ready": True}

    async def persist(repository, day, data):
        assert data["ready"]
        calls.append(("persist", day))
        repo.rows[1] = row(cash="469173.48", cumulative="-530826.52")

    for name in ("cash", "core", "full"):
        attribute = {"cash": "refresh_daily_cash_if_dirty",
                     "core": "refresh_core_nav_if_dirty",
                     "full": "refresh_full_nav_if_dirty"}[name]
        monkeypatch.setattr(repair, attribute, layer(name))
    monkeypatch.setattr(repair, "_estimated_point", point)
    monkeypatch.setattr(repair, "_write_point_and_remove_retry", persist)
    result = asyncio.run(repair.repair_late_cash_history(repo, target_date="2026-12-12"))
    assert result["status"] == "ok"
    assert result["repaired"] == ["2026-11-30"]
    assert calls == [(name, "2026-11-30") for name in
                     ("cash", "core", "full", "point", "persist")]
    assert asyncio.run(repair.repair_late_cash_history(
        repo, target_date="2026-12-12"))["candidate_count"] == 0


def test_unready_layer_keeps_repair_partial(monkeypatch):
    repo = FakeRepository()
    async def missing(repository, day):
        return {"status": "not_ready"}
    monkeypatch.setattr(repair, "refresh_daily_cash_if_dirty", missing)
    result = asyncio.run(repair.repair_late_cash_history(repo, target_date="2026-12-12"))
    assert result["status"] == "partial"
    assert not result["repaired"]
    assert result["errors"] == [{"date": "2026-11-30", "reason": "cash_not_ready"}]
