from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import bemobi_receivable_history_repair as repair


def component(amount="82.5", rate="1.65", **changes):
    return {"corporate_action_id": 20, "amount_nok": amount,
            "holding_shares": 100, "brl_nok": rate, "brl_nok_date": "2026-11-24",
            "quality": "ESTIMATED_NET", **changes}


def row(day, amount="0", components=None, quality="NONE", full="100", ona="100"):
    return dict(estimate_date=day, associated_receivable_nok=amount,
                receivable_components_json=json.dumps(components or []),
                receivable_quality=quality, ona_nok=ona, full_ona_nok=full)


class Repository:
    def __init__(self, rows):
        self.rows = {r["estimate_date"]: r for r in rows}
        self.materialized = []

    async def all(self, sql, params):
        assert "FROM other_net_assets_daily_estimates o" in sql
        assert "n.nav_scope='FULL'" in sql
        assert params == (repair.FULL_CALCULATION_VERSION, repair.ESTIMATED_NAV_CALCULATION_VERSION,
                          "2026-11-06", "2026-12-11")
        return list(self.rows.values())

    async def first(self, sql, params):
        return self.rows[params[0]]


def setup(monkeypatch, repo, *, fx_ready=True, point_ready=True, source=True):
    async def actions(repository):
        return [{"id": 20, "ex_date": "2026-11-18", "payment_date": "2026-11-30",
                 "source_document_id": 88 if source else None}]

    async def expected(repository, day, actions):
        if "2026-11-18" <= day < "2026-11-30":
            return (Decimal("82.5"), "ESTIMATED_NET", [component()]) if fx_ready else None
        return Decimal("0"), "NONE", []

    async def ona(repository, day):
        amount, quality, components = await expected(repository, day, None)
        old = repo.rows[day]
        repo.rows[day] = row(day, str(amount), components, quality,
                             full=old["full_ona_nok"], ona="200")
        return {"status": "ok"}

    async def full(repository, day):
        repo.rows[day]["full_ona_nok"] = repo.rows[day]["ona_nok"]
        return {"status": "ok"}

    async def point(repository, day):
        return {"ready": point_ready}

    async def write(repository, day, point):
        repo.materialized.append(day)

    monkeypatch.setattr(repair, "_receivable_actions", actions)
    monkeypatch.setattr(repair, "_receivable_for_day", expected)
    monkeypatch.setattr(repair, "refresh_other_net_assets_if_dirty", ona)
    monkeypatch.setattr(repair, "refresh_full_nav_if_dirty", full)
    monkeypatch.setattr(repair, "_estimated_point", point)
    monkeypatch.setattr(repair, "_write_point_and_remove_retry", write)


def run(repo):
    return asyncio.run(repair.repair_late_bemobi_receivable_history(
        repo, target_date="2026-12-11"))


def test_repair_missing_gross_and_stale_net_receivables(monkeypatch):
    repo = Repository([
        row("2026-11-18"),
        row("2026-11-23", "100", [component("100", "2", quality="ESTIMATED_GROSS")], "ESTIMATED_GROSS"),
        row("2026-11-24", "80", [component("80", "1.6")], "ESTIMATED_NET"),
        row("2026-11-25", "82.5", [component()], "ESTIMATED_NET"),
    ])
    setup(monkeypatch, repo)
    result = run(repo)
    assert result["status"] == "ok"
    assert repo.materialized == ["2026-11-18", "2026-11-23", "2026-11-24"]
    assert run(repo)["attempted"] == 0


def test_repair_early_or_lingering_receivable_and_stale_full_nav(monkeypatch):
    repo = Repository([
        row("2026-11-17", "82.5", [component()], "ESTIMATED_NET"),
        row("2026-11-26", "82.5", [component()], "ESTIMATED_NET", full="99"),
        row("2026-11-30", "82.5", [component()], "ESTIMATED_NET"),
    ])
    setup(monkeypatch, repo)
    assert run(repo)["status"] == "ok"
    assert repo.materialized == ["2026-11-17", "2026-11-26", "2026-11-30"]
    assert run(repo)["attempted"] == 0


def test_missing_source_fx_and_unready_history(monkeypatch):
    repo = Repository([row("2026-11-24")])
    setup(monkeypatch, repo, source=False)
    assert run(repo)["attempted"] == 0
    setup(monkeypatch, repo, fx_ready=False)
    assert run(repo)["errors"][0]["reason"] == "missing_brl_nok"
    setup(monkeypatch, repo, point_ready=False)
    assert run(repo)["errors"][0]["reason"] == "estimated_history_not_ready"
    assert repo.materialized == []


def test_bounded_repair_makes_progress(monkeypatch):
    repo = Repository([row(f"2026-11-{day:02}") for day in range(18, 30)])
    setup(monkeypatch, repo)
    first = run(repo)
    assert first["status"] == "partial" and first["remaining"] == 2
    assert len(repo.materialized) == 10
    assert run(repo)["status"] == "ok"
    assert len(repo.materialized) == 12


def test_repair_stale_materialized_ona(monkeypatch):
    existing = row("2026-11-24", "82.5", [component()], "ESTIMATED_NET")
    existing["composition_json"] = json.dumps([
        {"key": "ona", "details": {"reported_ona_mnok": 0.00009}},
    ])
    repo = Repository([existing])
    setup(monkeypatch, repo)
    result = run(repo)
    assert result["status"] == "ok"
    assert "materialized_ona_mismatch" in result["repaired"][0]["original_mismatches"]
    assert repo.materialized == ["2026-11-24"]
