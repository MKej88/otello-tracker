from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import dashboard_hot_snapshot as hot
import pytest
from fastapi.testclient import TestClient

from src import app as api


@pytest.mark.parametrize("row_state", ["valid", "missing", "invalid"])
def test_nav_pair_endpoint_reads_one_generation_and_can_rebuild_only_core(
    monkeypatch, row_state,
):
    generated_at = datetime.now(UTC).isoformat()
    snapshot = {
        "version": hot.SNAPSHOT_VERSION,
        "generated_at": generated_at,
        "summary": {"ready": True, "otec_price": 16, "nav_per_share": 24.5},
        "economic": {"ready": True, "otec_price": 17, "nav_per_share": 24.5},
        "quotes": {"symbols": {"OTEC": {"ready": True, "last": 18}}},
        "buyback": {},
        "events": {},
    }
    row = {
        "value": json.dumps(snapshot if row_state == "valid" else {**snapshot, "economic": []}),
        "updated_at": generated_at,
    }
    repository = type("Repository", (), {})()
    repository.first = AsyncMock(return_value=None if row_state == "missing" else row)
    monkeypatch.setattr(api, "_repository", lambda _request: repository)
    summary = AsyncMock(return_value=snapshot["summary"])
    economic = AsyncMock(return_value=snapshot["economic"])
    quotes = AsyncMock(return_value=snapshot["quotes"])
    monkeypatch.setattr(hot, "dashboard_summary", summary)
    monkeypatch.setattr(hot, "enrich_dashboard_summary", AsyncMock(return_value=snapshot["summary"]))
    monkeypatch.setattr(hot, "economic_nav_summary", economic)
    monkeypatch.setattr(hot, "market_quote_details", quotes)
    unexpected = AsyncMock(side_effect=AssertionError("unrelated calculation"))
    monkeypatch.setattr(hot, "buyback_overview_status", unexpected)
    monkeypatch.setattr(hot, "overview_events", unexpected)

    with TestClient(api.app) as client:
        response = client.get("/api/dashboard/nav-pair")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=15"
    assert set(response.json()) == {"summary", "economic"}
    assert response.json()["summary"]["otec_price"] == 18
    assert response.json()["economic"]["otec_price"] == 18
    assert response.json()["economic"]["nav_per_share"] == 24.5
    repository.first.assert_awaited_once_with(
        "SELECT value, updated_at FROM runtime_state WHERE key = ?", (hot.STATE_KEY,)
    )
    unexpected.assert_not_awaited()
    for loader in (summary, economic, quotes):
        assert loader.await_count == (0 if row_state == "valid" else 1)
