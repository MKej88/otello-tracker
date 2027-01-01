from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from datetime import UTC, datetime

SOURCE_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE_DIR))

from news_events import _company_name, _news_item, news_and_events, news_source_freshness  # noqa: E402
from newsweb_client import NewsWebMessage  # noqa: E402
from newsweb_ingestion import _metadata  # noqa: E402


class OtelloCalendarTest(unittest.IsolatedAsyncioTestCase):
    async def test_calendar_uses_newsweb_updates_and_keeps_bemobi_dates(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE sources(id INTEGER PRIMARY KEY, code TEXT);
            CREATE TABLE source_documents (
                id INTEGER PRIMARY KEY, source_id INTEGER, document_type TEXT, external_id TEXT,
                title TEXT, published_at TEXT, url TEXT, metadata_json TEXT
            );
            INSERT INTO sources VALUES (1, 'NEWSWEB');
        """)

        class Repository:
            async def all(self, query, parameters=()):
                if "otello_financial_calendar" in query:
                    return [dict(row) for row in db.execute(query, parameters)]
                if "FROM runtime_state" in query:
                    return [{"key": "bemobi_official_agenda_v1", "value": json.dumps({
                        "observed_date": "2027-01-01",
                        "events": [{"id": "bemobi-test", "company": "Bemobi", "date": "2027-03-16"}],
                    })}]
                return []

            async def first(self, query, parameters=()):
                return next(iter(await self.all(query, parameters)), None)

        repo = Repository()
        baseline = (await news_and_events(repo, as_of_date="2027-01-01"))["events"]
        self.assertEqual(
            [(event["date"], event["company"]) for event in baseline],
            [("2027-02-19", "Otello"), ("2027-03-16", "Bemobi"), ("2027-04-28", "Otello"),
             ("2027-06-03", "Otello"), ("2027-08-27", "Otello")],
        )

        message = NewsWebMessage(
            message_id=700001, news_id=None, title="Financial calendar",
            body="FINANCIAL YEAR 2026\n\n22.02.2027 - Quarterly Report - Q4\n",
            issuer_id=7759, issuer_sign="OTEC", issuer_name="Otello Corporation ASA",
            published_at="2027-01-03T23:30:00Z", markets=("XOSL",), category_ids=(1010,),
            attachments=(), corrected_by_message_id=0, correction_for_message_id=0,
            client_announcement_id=None,
        )
        for item in (message, replace(message, message_id=700002, corrected_by_message_id=700003)):
            metadata = _metadata(item, "CORPORATE", "calendar", False)
            db.execute(
                "INSERT INTO source_documents VALUES (?, 1, 'REGULATORY_NEWS', ?, ?, ?, ?, ?)",
                (item.message_id, f"newsweb-message:{item.message_id}", item.title,
                 item.published_at, item.public_url, json.dumps(metadata)),
            )

        before_publication = (await news_and_events(repo, as_of_date="2027-01-03"))["events"]
        self.assertEqual(before_publication, baseline)
        updated = (await news_and_events(repo, as_of_date="2027-02-22"))["events"]
        self.assertEqual([event["date"] for event in updated], ["2027-02-22", "2027-03-16"])
        self.assertEqual(updated[0]["title"], "Resultatrapport Q4 2026")
        self.assertEqual(updated[0]["url"], message.public_url)
        self.assertIsNone(updated[0]["starts_at_utc"])
        self.assertEqual(updated[0]["time_status"], "NOT_PUBLISHED")
        after_report = (await news_and_events(repo, as_of_date="2027-02-23"))["events"]
        self.assertEqual(after_report, updated[1:])


class NewsFreshnessTest(unittest.IsolatedAsyncioTestCase):
    async def test_fast_newsweb_status_overrides_old_success_not_other_sources(self):
        import json

        class Repository:
            status = "OK"
            stamp = "2026-09-30T10:55:00Z"
            nightly = "OK"
            cvm = "OK"

            async def all(self, query, parameters):
                if "FROM runtime_state" in query:
                    return [{"key": "newsweb_fast_check_v1",
                             "value": json.dumps({"status": self.status}), "updated_at": self.stamp}]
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
                if "FROM runtime_state" in query:
                    return []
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
                if "FROM runtime_state" in query:
                    return []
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
                if "FROM runtime_state" in query:
                    return []
                return [{"code": "NEWSWEB", "checked_at": "invalid", "status": "OK"}]
        result = await news_source_freshness(Repository())
        self.assertIsNone(result["checked_at"])
        self.assertIn("kontrolltidspunkt mangler", result["warning"])


    async def test_successful_http_check_does_not_hide_old_cvm_archive(self):
        class Repository:
            async def all(self, query, parameters):
                if "FROM runtime_state" in query:
                    return [{"key": "cvm_ipe_archive_freshness",
                             "value": '{"data_date":"2026-10-06","checked_date":"2026-10-17"}'}]
                return [{"code": code, "checked_at": "2026-10-17T08:00:00Z", "status": "OK"}
                        for code in ("NEWSWEB", "CVM", "BEMOBI_IR")]
        result = await news_source_freshness(Repository(), now=datetime(2026, 10, 17, 8, 10, tzinfo=UTC))
        self.assertIn("CVM: kildefilen er sist oppdatert 2026-10-06", result["warning"])


    async def test_combined_runtime_state_read_preserves_both_keys_and_missing_keys(self):
        import json
        import sqlite3
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT);
            CREATE TABLE sources(id INTEGER PRIMARY KEY,code TEXT);
            CREATE TABLE source_health(id INTEGER PRIMARY KEY,source_id INTEGER,checked_at TEXT,status TEXT);
            INSERT INTO sources VALUES(1,'NEWSWEB'),(2,'CVM'),(3,'BEMOBI_IR');
            INSERT INTO source_health VALUES
                (1,1,'2026-10-17T03:00:00Z','OK'),
                (2,2,'2026-10-17T07:00:00Z','OK'),
                (3,3,'2026-10-17T07:00:00Z','OK');
        """)
        db.executemany("INSERT INTO runtime_state VALUES(?,?,?)", [
            ("newsweb_fast_check_v1", json.dumps({"status": "OK"}), "2026-10-17T08:00:00Z"),
            ("cvm_ipe_archive_freshness", json.dumps({"data_date": "2026-10-06"}), "2026-10-17T08:00:00Z"),
            ("unrelated", "{}", "2026-10-17T08:00:00Z"),
        ])

        class Repository:
            calls = 0
            async def all(self, query, parameters=()):
                self.calls += 1
                return [dict(row) for row in db.execute(query, parameters)]

        repo = Repository()
        now = datetime(2026, 10, 17, 8, 10, tzinfo=UTC)
        result = await news_source_freshness(repo, now=now)
        self.assertEqual(repo.calls, 2)
        self.assertEqual(result["checked_at"], "2026-10-17T07:00:00+00:00")
        self.assertIn("CVM: kildefilen er sist oppdatert 2026-10-06", result["warning"])
        self.assertNotIn("NewsWeb:", result["warning"])
        # Weekly CVM file plus three days' delivery tolerance, inclusive.
        db.execute("UPDATE runtime_state SET value=? WHERE key='cvm_ipe_archive_freshness'",
                   (json.dumps({"data_date": "2026-10-07"}),))
        self.assertIsNone((await news_source_freshness(repo, now=now))["warning"])
        db.execute("DELETE FROM runtime_state WHERE key='newsweb_fast_check_v1'")
        result = await news_source_freshness(repo, now=now)
        self.assertIn("NewsWeb: kontrollen er forsinket", result["warning"])
        db.execute("DELETE FROM runtime_state WHERE key='cvm_ipe_archive_freshness'")
        result = await news_source_freshness(repo, now=now)
        self.assertIn("CVM: kildefilens alder er ikke kontrollert ennå", result["warning"])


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
    async def test_phase_timings_do_not_change_payload_or_query_count(self):
        from news_events import NEWS_TIMING_PHASES, news_timing_header

        class Repository:
            def __init__(self):
                self.calls = []

            async def all(self, query, parameters=()):
                self.calls.append((query, parameters))
                await asyncio.sleep(0)
                return []

            async def first(self, query, parameters=()):
                rows = await self.all(query, parameters)
                return rows[0] if rows else None

        baseline_repo, measured_repo = Repository(), Repository()
        baseline = await news_and_events(baseline_repo, as_of_date="2026-09-26")
        timings = {}
        measured = await news_and_events(measured_repo, as_of_date="2026-09-26", timings=timings)
        self.assertEqual(baseline, measured)
        self.assertCountEqual(baseline_repo.calls, measured_repo.calls)
        self.assertEqual(set(timings), set(NEWS_TIMING_PHASES))
        self.assertTrue(all(value >= 0 for value in timings.values()))
        self.assertEqual(news_timing_header({"handler": 5.123, "pages": 200000,
                                             "private": 123, "runtime": -1}),
                         "news_runtime;dur=0.00, news_pages;dur=120000.00, news_handler;dur=5.12")

    async def test_news_runtime_state_is_read_once_and_reused(self):
        import json

        class Repository:
            def __init__(self):
                self.calls = []

            async def all(self, query, parameters=()):
                self.calls.append((query, parameters))
                if "FROM runtime_state" in query:
                    return [
                        {"key": "bemobi_official_agenda_v1", "value": json.dumps({
                            "observed_date": "2026-09-26", "events": [{
                                "id": "test-agenda", "date": "2026-09-27",
                                "category": "OTHER", "title": "Test agenda"
                            }]
                        })},
                        {"key": "bemobi_official_news_v1", "value": "invalid JSON"},
                        {"key": "cvm_ipe_archive_freshness", "value": '{"data_date":"2000-01-01"}'},
                    ]
                return []

            async def first(self, query, parameters=()):
                rows = await self.all(query, parameters)
                return rows[0] if rows else None

        repo = Repository()
        result = await news_and_events(repo, as_of_date="2026-09-26")
        runtime_calls = [params for query, params in repo.calls if "FROM runtime_state" in query]
        self.assertEqual(runtime_calls, [(
            "cvm_ipe_archive_freshness", "newsweb_fast_check_v1",
            "bemobi_official_agenda_v1", "bemobi_official_news_v1",
        )])
        self.assertIn("Test agenda", [item["title"] for item in result["events"]])
        self.assertIn("lagrede data kunne ikke leses", result["freshness"]["warning"])
        self.assertIn("CVM: kildefilen er sist oppdatert 2000-01-01", result["freshness"]["warning"])


    async def test_ir_snapshot_and_archive_check_start_before_news_finishes(self):
        ir_started = asyncio.Event()
        archive_started = asyncio.Event()

        class Repository:
            async def all(self, query, parameters=()):
                if "FROM company_news" in query:
                    await asyncio.wait_for(ir_started.wait(), timeout=0.5)
                    await asyncio.wait_for(archive_started.wait(), timeout=0.5)
                if parameters == ("cvm_ipe_archive_freshness", "newsweb_fast_check_v1",
                                  "bemobi_official_agenda_v1", "bemobi_official_news_v1"):
                    archive_started.set()
                return []

            async def first(self, query, parameters=()):
                return None

        async def ir_read(repository, *, target_date, runtime_rows=None):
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

        async def delayed_agenda(repository, *, as_of_date, runtime_rows=None):
            await delayed_read()
            return []

        with patch("news_events.agenda_events", delayed_agenda):
            result = await news_and_events(
                DelayedRepository(),
                as_of_date="2026-09-26",
            )

        self.assertTrue(result["ready"])
        self.assertGreaterEqual(max_active_reads, 6)


class NewsColdPathTest(unittest.IsolatedAsyncioTestCase):
    async def test_ir_links_do_not_load_translation_worker_or_pdf_parser(self):
        from bemobi_ir_news import BOOTSTRAP_DATE, BOOTSTRAP_ROWS, official_ir_news
        from bemobi_ir_translation_intake import official_identity

        record = BOOTSTRAP_ROWS[0]

        class Repository:
            key = "translated/bemobi/" + "a" * 64 + "/bemobi-norsk.pdf"

            async def first(self, query, parameters):
                return None

            async def all(self, query, parameters):
                return [{
                    "id": 42, "url": record["url"], "external_id": official_identity(record),
                    "translation_status": "READY", "summary_status": "READY",
                    "norwegian_title": "Tittel", "norwegian_summary": "Sammendrag",
                    "translated_pdf_key": self.key,
                }]

        repo = Repository()
        with patch.dict(sys.modules, {"bemobi_document_translation": None, "pypdf": None}):
            items, warning = await official_ir_news(repo, target_date=BOOTSTRAP_DATE)
            self.assertIsNone(warning)
            self.assertEqual(items[0]["translated_pdf_url"], "/api/bemobi-ir-translations/42.pdf")
            self.assertEqual(items[0]["summary"], "Sammendrag")
            repo.key = "translated/bemobi/../../secret"
            items, _ = await official_ir_news(repo, target_date=BOOTSTRAP_DATE)
            self.assertIsNone(items[0]["translated_pdf_url"])
            self.assertIsNone(items[0]["summary"])


if __name__ == "__main__":
    unittest.main()
