from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import UTC, datetime

SOURCE_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE_DIR))

from news_events import _company_name, _news_item, news_and_events, news_source_freshness  # noqa: E402


class NewsFreshnessTest(unittest.IsolatedAsyncioTestCase):
    async def test_fast_newsweb_status_overrides_old_success_not_other_sources(self):
        import json

        class Repository:
            status = "OK"
            stamp = "2026-09-30T10:55:00Z"
            nightly = "OK"
            cvm = "OK"

            async def first(self, query, parameters=()):
                if parameters == ("newsweb_fast_check_v1",):
                    return {"value": json.dumps({"status": self.status}), "updated_at": self.stamp}
                return None

            async def all(self, query, parameters):
                return [
                    {"code": "NEWSWEB", "checked_at": "2026-09-30T03:40:00Z", "status": self.nightly},
                    {"code": "CVM", "checked_at": "2026-09-30T03:41:00Z", "status": self.cvm},
                    {"code": "BEMOBI_IR", "checked_at": "2026-09-30T03:42:00Z", "status": "OK"},
                ]

        repo = Repository()
        now = datetime(2026, 9, 30, 11, 10, tzinfo=UTC)
        result = await news_source_freshness(repo, now=now)
        self.assertIsNone(result["warning"])
        self.assertEqual(result["checked_at"], "2026-09-30T03:41:00+00:00")
        repo.status = "DOWN"
        self.assertIn("NewsWeb: avvik ved siste kontroll", (await news_source_freshness(repo, now=now))["warning"])
        repo.status = "OK"
        repo.cvm = "DOWN"
        repo.nightly = "DEGRADED"
        result = await news_source_freshness(repo, now=now)
        self.assertIn("NewsWeb: avvik ved siste fullkontroll", result["warning"])
        self.assertIn("CVM: avvik ved siste kontroll", result["warning"])
        repo.nightly = repo.cvm = "OK"
        repo.stamp = "2026-09-30T04:00:00Z"
        self.assertIn("NewsWeb: kontrollen er forsinket", (await news_source_freshness(repo, now=now))["warning"])
        repo.stamp = "2026-09-30T12:00:00Z"
        self.assertIn("NewsWeb: kontrollen er forsinket", (await news_source_freshness(repo, now=now))["warning"])

    async def test_uses_oldest_source_check_and_does_not_require_new_announcements(self):
        class Repository:
            async def first(self, query, parameters=()):
                return None

            async def all(self, query, parameters):
                return [
                    {"code": "NEWSWEB", "checked_at": "2026-09-30T11:00:00Z", "status": "OK"},
                    {"code": "CVM", "checked_at": "2026-09-30T03:40:00Z", "status": "OK"},
                    {"code": "BEMOBI_IR", "checked_at": "2026-09-30T03:41:00Z", "status": "OK"},
                ]
        result = await news_source_freshness(Repository(), now=datetime(2026, 9, 30, 11, 10, tzinfo=UTC))
        self.assertEqual(result["checked_at"], "2026-09-30T03:40:00+00:00")
        self.assertIsNone(result["warning"])

    async def test_new_newsweb_check_does_not_hide_delayed_or_failed_sources(self):
        class Repository:
            async def first(self, query, parameters=()):
                return None

            async def all(self, query, parameters):
                return [
                    {"code": "NEWSWEB", "checked_at": "2026-09-30T11:00:00Z", "status": "OK"},
                    {"code": "CVM", "checked_at": "2026-09-28T03:40:00Z", "status": "OK"},
                    {"code": "BEMOBI_IR", "checked_at": "2026-09-30T03:41:00Z", "status": "DEGRADED"},
                ]
        result = await news_source_freshness(Repository(), now=datetime(2026, 9, 30, 11, 10, tzinfo=UTC))
        self.assertIn("CVM: kontrollen er forsinket", result["warning"])
        self.assertIn("Bemobis IR-side: avvik ved siste kontroll", result["warning"])

    async def test_missing_checks_never_use_current_time_as_a_successful_check(self):
        class Repository:
            async def first(self, query, parameters=()):
                return None

            async def all(self, query, parameters):
                return [{"code": "NEWSWEB", "checked_at": "invalid", "status": "OK"}]
        result = await news_source_freshness(Repository())
        self.assertIsNone(result["checked_at"])
        self.assertIn("kontrolltidspunkt mangler", result["warning"])


    async def test_successful_http_check_does_not_hide_old_cvm_archive(self):
        class Repository:
            async def all(self, query, parameters):
                return [{"code": code, "checked_at": "2026-10-17T08:00:00Z", "status": "OK"}
                        for code in ("NEWSWEB", "CVM", "BEMOBI_IR")]
            async def first(self, query, parameters=()):
                return {"value": '{"data_date":"2026-10-11","checked_date":"2026-10-17"}'}
        result = await news_source_freshness(Repository(), now=datetime(2026, 10, 17, 8, 10, tzinfo=UTC))
        self.assertIn("CVM: kildefilen er sist oppdatert 2026-10-11", result["warning"])



class CompanyNameTest(unittest.TestCase):
    def test_returns_names_for_companies_shown_in_dashboard(self) -> None:
        self.assertEqual(_company_name("OTEC"), "Otello")
        self.assertEqual(_company_name("BMOB3"), "Bemobi")

    def test_rejects_companies_outside_dashboard(self) -> None:
        self.assertIsNone(_company_name("LIF"))
        self.assertIsNone(_company_name(None))

    def test_ready_translation_is_exposed_but_original_is_preserved(self) -> None:
        item = _news_item(
            {
                "id": 7,
                "symbol": "BMOB3",
                "headline": "Ata",
                "category": "OTHER",
                "nav_impact": "NONE",
                "processing_status": "PARSED",
                "url": "https://cvm.example/original.pdf",
                "translation_status": "READY",
                "summary_status": "READY",
                "norwegian_title": "Styreprotokoll",
                "norwegian_summary": "Kort fortalt: Ingen materiell endring.",
                "translated_pdf_key": f"translated/bemobi/{'a' * 64}/bemobi-norsk.pdf",
            }
        )
        self.assertEqual(item["headline"], "Styreprotokoll")
        self.assertEqual(item["original_url"], "https://cvm.example/original.pdf")
        self.assertEqual(item["translated_pdf_url"], "/api/bemobi-translations/7.pdf")

    def test_metadata_is_not_a_summary_and_jcp_category_is_respected(self):
        item = _news_item({"id":1,"symbol":"BMOB3","category":"JCP","headline":"Dividendos",
                           "summary":"Generic","metadata_json":'{"cvm_category":"Aviso aos acionistas","cvm_subject":"Dividendos"}'})
        self.assertEqual(item["headline"], "Melding til aksjonærene – renter på egenkapital")
        self.assertIsNone(item["summary"])
        self.assertEqual(item["translation_status"], "UNQUEUED")

    def test_processing_or_failed_translation_never_gets_pdf_link(self) -> None:
        for status in ("PROCESSING", "FAILED"):
            item = _news_item(
                {
                    "id": 8,
                    "symbol": "BMOB3",
                    "headline": "Ata",
                    "category": "OTHER",
                    "nav_impact": "NONE",
                    "processing_status": "PARSED",
                    "url": "https://cvm.example/original.pdf",
                    "translation_status": status,
                    "translated_pdf_key": f"translated/bemobi/{'a' * 64}/bemobi-norsk.pdf",
                }
            )
            self.assertIsNone(item["translated_pdf_url"])
            self.assertEqual(item["original_url"], "https://cvm.example/original.pdf")


class FakeNewsRepository:
    def __init__(self) -> None:
        self.news_offsets: list[int] = []

    async def all(
        self, query: str, parameters: tuple[object, ...]
    ) -> list[dict[str, object]]:
        if "FROM company_news" in query:
            assert "s.code IN ('NEWSWEB', 'CVM', 'BEMOBI_IR')" in query
            batch_size, offset = parameters
            assert isinstance(batch_size, int)
            assert isinstance(offset, int)
            self.news_offsets.append(offset)
            if offset == 0:
                return [
                    {
                        "metadata_json": '{"is_latest_version": false}',
                    }
                    for _ in range(batch_size)
                ]
            return [
                {
                    "id": 42,
                    "headline": "Ny, gjeldende melding",
                    "published_at": "2026-08-29T08:00:00Z",
                    "category": "OTHER",
                    "nav_impact": "NONE",
                    "summary": "Sammendrag",
                    "symbol": "OTEC",
                    "url": "https://example.com/news",
                    "source_code": "TEST",
                    "source_name": "Testkilde",
                    "metadata_json": '{"is_latest_version": true}',
                }
            ]
        return []

    async def first(
        self, query: str, parameters: tuple[object, ...] = ()
    ) -> dict[str, object] | None:
        return None


class NewsPaginationTest(unittest.IsolatedAsyncioTestCase):
    async def test_finds_current_news_after_many_outdated_versions(self) -> None:
        repository = FakeNewsRepository()

        result = await news_and_events(
            repository,
            as_of_date="2026-08-29",
            news_limit=1,
        )

        self.assertEqual(repository.news_offsets, [0, 3])
        self.assertEqual([item["id"] for item in result["news"]], [42])


class ParallelEventReadsTest(unittest.IsolatedAsyncioTestCase):
    async def test_ir_snapshot_and_archive_check_start_before_news_finishes(self):
        ir_started = asyncio.Event()
        archive_started = asyncio.Event()

        class Repository:
            async def all(self, query, parameters=()):
                if "FROM company_news" in query:
                    await asyncio.wait_for(ir_started.wait(), timeout=0.5)
                    await asyncio.wait_for(archive_started.wait(), timeout=0.5)
                return []

            async def first(self, query, parameters=()):
                if parameters == ("cvm_ipe_archive_freshness",):
                    archive_started.set()
                return None

        async def ir_read(repository, *, target_date):
            ir_started.set()
            return [], "Test av IR-advarsel"

        with patch("news_events.official_ir_news", ir_read):
            result = await news_and_events(Repository(), as_of_date="2026-09-26")
        self.assertTrue(result["ready"])
        self.assertIn("Test av IR-advarsel", result["freshness"]["warning"])


    async def test_news_and_independent_event_reads_run_concurrently(self) -> None:
        active_reads = 0
        max_active_reads = 0

        async def delayed_read() -> None:
            nonlocal active_reads, max_active_reads
            active_reads += 1
            max_active_reads = max(max_active_reads, active_reads)
            await asyncio.sleep(0.01)
            active_reads -= 1

        class DelayedRepository:
            async def all(self, query, parameters=()):
                await delayed_read()
                return []

            async def first(self, query, parameters=()):
                await delayed_read()
                return None

        async def delayed_agenda(repository, *, as_of_date):
            await delayed_read()
            return []

        with patch("news_events.agenda_events", delayed_agenda):
            result = await news_and_events(
                DelayedRepository(),
                as_of_date="2026-09-26",
            )

        self.assertTrue(result["ready"])
        self.assertGreaterEqual(max_active_reads, 8)


if __name__ == "__main__":
    unittest.main()
