from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import buyback_historical_repair as repair


class Repository:
    def __init__(self):
        self.state = None
        self.documents = {}

    async def first(self, sql, parameters=()):
        return {"value": json.dumps(self.state)} if self.state is not None else None

    async def all(self, sql, parameters=()):
        return [{"external_id": key} for key in self.documents]

    async def run(self, sql, parameters=()):
        assert "runtime_state" in sql
        self.state = json.loads(parameters[1])

    async def create_source_document(self, **kwargs):
        self.documents[kwargs["external_id"]] = kwargs
        return len(self.documents)


def message(i):
    return SimpleNamespace(message_id=i, issuer_sign="OTEC",
                           title="Share buyback program status",
                           body="Unrecognized historical prose",
                           corrected_by_message_id=0,
                           published_at="2023-01-23T12:00:00Z",
                           public_url=f"https://newsweb.oslobors.no/message/{i}")


class HistoricalRepairTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_batch_and_resume_without_duplicate_fetches(self):
        repository = Repository()
        items = [message(i) for i in range(12)]
        with patch.object(repair,"discover_otec_messages",AsyncMock(return_value=items)) as discover, \
             patch.object(repair,"fetch_message",AsyncMock(side_effect=lambda i,**kw: items[i])) as fetch:
            first = await repair.repair_historical_buyback_data(repository,target_date="2026-12-05")
            assert first["written"] == 10
            assert first["next_from"] == "2023-01-01"
            same = await repair.repair_historical_buyback_data(repository,target_date="2026-12-05")
            assert same["reason"] == "already_attempted_today"
            second = await repair.repair_historical_buyback_data(repository,target_date="2026-12-06")
            assert second["written"] == 2
            assert second["next_from"] == "2023-02-01"
            assert fetch.await_count == 12
            assert discover.await_count == 2
            assert len(repository.documents) == 12

    async def test_transport_failure_is_retried_without_advancing_window(self):
        repository = Repository()
        with patch.object(repair,"discover_otec_messages",AsyncMock(side_effect=RuntimeError("offline"))):
            result = await repair.repair_historical_buyback_data(repository,target_date="2026-12-05")
            assert result["status"] == "partial"
            assert repository.state["next_from"] == "2023-01-01"
        with patch.object(repair,"discover_otec_messages",AsyncMock(return_value=[])):
            result = await repair.repair_historical_buyback_data(repository,target_date="2026-12-06")
            assert result["next_from"] == "2023-02-01"

    async def test_completed_scan_does_not_make_network_calls(self):
        repository = Repository()
        repository.state = {"next_from":"2023-02-01","end":"2023-01-31","through":"2023-01-31"}
        with patch.object(repair,"discover_otec_messages",AsyncMock()) as discover:
            result = await repair.repair_historical_buyback_data(repository,target_date="2026-12-05")
            assert result["reason"] == "historical_scan_complete"
            discover.assert_not_awaited()
