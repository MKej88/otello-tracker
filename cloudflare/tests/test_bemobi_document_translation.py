from __future__ import annotations

import io
import hashlib
import json
import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pypdf import PdfReader

SOURCE_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE_DIR))

from bemobi_document_translation import (  # noqa: E402
    DEFAULT_WORKERS_AI_MODEL,
    WorkersAIProvider,
    probe_workers_ai,
    run_translation_queue,
    translation_queue_health,
    _download_original,
    _official_document_fallbacks,
    _summarize_document,
    _checkpoint_identity,
    _checkpoint_key,
    _read_translation_checkpoint,
    _write_translation_checkpoint,
    SummaryFormatError,
    detect_language,
    is_safe_translated_key,
    parse_summary_response,
    process_pending_translations,
    queue_translation_backfill,
    render_norwegian_pdf,
    stable_chunks,
    validate_preserved_values,
)
from bemobi_news_translation import translate_bemobi_news  # noqa: E402


class TranslationUtilitiesTest(unittest.TestCase):
    def test_detects_portuguese_from_document_content(self) -> None:
        text = "A companhia informa aos acionistas que o conselho de administração aprovou ações."
        self.assertEqual(detect_language(text), "pt")

    def test_english_and_norwegian_do_not_require_translation(self) -> None:
        self.assertEqual(
            detect_language("The company and the board approved shares for investors."),
            "en",
        )
        self.assertEqual(
            detect_language("Selskapet og styret vedtok aksjer for eierne."), "nb"
        )

    def test_metadata_fallback_is_norwegian(self) -> None:
        title, summary = translate_bemobi_news(
            headline="original",
            summary=None,
            metadata={"cvm_category": "Reunião da Administração", "cvm_species": "Ata"},
        )
        self.assertEqual(title, "Styremøte — Protokoll")
        self.assertIn("Dokumenttype", summary or "")
        self.assertNotIn("Filing type", summary or "")

    def test_value_validation_catches_changed_number_percent_currency_and_date(
        self,
    ) -> None:
        original = "R$ 18,5 em 09/09/2026, tilsvarende 12,4 %."
        translated = "R$ 19,5 den 10/09/2026, tilsvarende 12,5 %."
        missing = validate_preserved_values(original, translated)
        self.assertIn("r$18,5", missing)
        self.assertIn("12,4%", missing)
        self.assertIn("09/09/2026", missing)

    def test_value_safe_initial_chunks_repair_currency_date_and_percent_boundaries(self):
        from bemobi_document_translation import _legacy_stable_chunks, _ordered_normalized_values
        for value in ("R$ 123,45", "12,5 %", "09/09/2026", "123.456,78"):
            text = "A companhia tem " + value + " e informa aos acionistas."
            limit = len("A companhia tem ") + len(value)//2
            legacy = _legacy_stable_chunks(text, limit)
            self.assertNotEqual(_ordered_normalized_values(text),
                _ordered_normalized_values("\n\n".join(chunk for _, chunk in legacy)))
            chunks = stable_chunks(text, limit)
            self.assertTrue(all(len(chunk) <= limit for _, chunk in chunks))
            self.assertEqual(_ordered_normalized_values(text),
                _ordered_normalized_values("\n\n".join(chunk for _, chunk in chunks)))
            self.assertEqual("".join(text.split()), "".join("".join(chunk.split()) for _, chunk in chunks))

    def test_value_safe_chunks_do_not_change_existing_valid_checkpoints(self):
        from bemobi_document_translation import _legacy_stable_chunks
        text = "Receita 123,45\n\nMargem 12,5 %\n\nTexto da companhia."
        self.assertEqual(stable_chunks(text, 20), _legacy_stable_chunks(text, 20))

    def test_indivisible_value_cannot_be_silently_repaired(self):
        from bemobi_document_translation import _value_safe_chunks, _ordered_normalized_values
        text = "R$ 123456789012345678901234567890"
        self.assertIsNone(_value_safe_chunks(text, 12))
        self.assertNotEqual(_ordered_normalized_values(text),
            _ordered_normalized_values("\n\n".join(chunk for _, chunk in stable_chunks(text, 12))))

    def test_stable_chunks_keep_order_without_loss(self) -> None:
        text = "Første avsnitt.\n\nAndre avsnitt.\n\nTredje avsnitt."
        chunks = stable_chunks(text, limit=25)
        self.assertEqual(
            [item[0] for item in chunks], ["chunk-0001", "chunk-0002", "chunk-0003"]
        )
        self.assertEqual("\n\n".join(item[1] for item in chunks), text)

    def test_pdf_is_readable_and_marks_original_authoritative(self) -> None:
        payload = render_norwegian_pdf(
            "Styreprotokoll", "2026-09-09", "1. Vedtaket gjelder JCP."
        )
        extracted = "\n".join(
            page.extract_text() or "" for page in PdfReader(io.BytesIO(payload)).pages
        )
        self.assertIn("UOFFISIELL NORSK OVERSETTELSE", extracted)
        self.assertIn("autoritative kilden", extracted)

    def test_duplicate_pdf_checks_body_not_generated_header(self):
        from bemobi_document_translation import verified_duplicate_pdf

        original = "Receita 100 100 200"
        date = "2026-11-12"
        good = render_norwegian_pdf("Rapport 2026", date, "Inntekter 100 100 200")
        extra = render_norwegian_pdf("Rapport 2026", date, "Inntekter 100 100 100 200")
        missing = render_norwegian_pdf("Rapport 2026", date, "Inntekter 100 200")
        self.assertTrue(verified_duplicate_pdf(original, good, date))
        self.assertFalse(verified_duplicate_pdf(original, extra, date))
        self.assertFalse(verified_duplicate_pdf(original, missing, date))
        self.assertFalse(verified_duplicate_pdf(original, good, "2026-11-13"))
        self.assertFalse(verified_duplicate_pdf(original, b"not PDF", date))
        self.assertFalse(verified_duplicate_pdf("", good, date))

    def test_only_content_addressed_translation_keys_are_allowed(self) -> None:
        digest = "a" * 64
        self.assertTrue(
            is_safe_translated_key(f"translated/bemobi/{digest}/bemobi-norsk.pdf")
        )
        self.assertFalse(is_safe_translated_key("translated/bemobi/../../secret"))

    def test_summary_rejects_changed_field_types(self) -> None:
        with self.assertRaisesRegex(ValueError, "gyldig title-felt"):
            parse_summary_response(
                '{"title":["Styreprotokoll"],"summary":"Kort fortalt: Vedtak."}'
            )

        with self.assertRaisesRegex(ValueError, "gyldig summary-felt"):
            parse_summary_response('{"title":"Styreprotokoll","summary":null}')

    def test_summary_accepts_non_empty_string_fields(self) -> None:
        self.assertEqual(
            parse_summary_response(
                '{"title":" Styreprotokoll ","summary":" Kort fortalt: Vedtak. "}'
            ),
            ("Styreprotokoll", "Kort fortalt: Vedtak."),
        )


class SummaryRecoveryTest(unittest.IsolatedAsyncioTestCase):
    def test_fenced_json_accepted_but_arbitrary_prose_and_duplicate_keys_rejected(self):
        valid = '{"title":"Tittel","summary":"Kort fortalt: Vedtak."}'
        self.assertEqual(parse_summary_response("```json\n" + valid + "\n```"),
                         ("Tittel", "Kort fortalt: Vedtak."))
        for bad in ("Forklaring: " + valid, '{"title":"A","title":"B","summary":"C"}',
                    '{"title":"A","summary":"B","extra":1}'):
            with self.assertRaises(SummaryFormatError):
                parse_summary_response(bad)

    async def test_summary_retries_format_once_using_original_text(self):
        class Provider:
            model = "test"
            def __init__(self):
                self.calls = []
            async def complete(self, instruction, text):
                self.calls.append((instruction, text))
                return ("ugyldig" if len(self.calls) == 1
                        else '{"title":"Tittel","summary":"Kort fortalt: Vedtak."}')
        provider = Provider()
        self.assertEqual(await _summarize_document(provider, "Original"),
                         ("Tittel", "Kort fortalt: Vedtak."))
        self.assertEqual([text for _, text in provider.calls], ["Original", "Original"])

    async def test_checkpoint_revalidates_identity_hash_and_values(self):
        class Bucket:
            def __init__(self):
                self.objects = {}
            async def put(self, key, raw, **kwargs):
                self.objects[key] = raw
            async def get(self, key):
                if key not in self.objects:
                    return None
                raw = self.objects[key]
                async def body():
                    return raw
                return SimpleNamespace(size=len(raw), arrayBuffer=body)
        bucket = Bucket()
        original = "A companhia tem 123 ações."
        identity = _checkpoint_identity("a" * 64, original, "model")
        translated = "Selskapet har 123 aksjer."
        await _write_translation_checkpoint(bucket, identity, translated)
        self.assertEqual(await _read_translation_checkpoint(bucket, identity, original), translated)
        self.assertFalse(is_safe_translated_key(_checkpoint_key(identity)))
        other = _checkpoint_identity("a" * 64, original, "other-model")
        self.assertIsNone(await _read_translation_checkpoint(bucket, other, original))
        raw = json.loads(bucket.objects[_checkpoint_key(identity)])
        raw["translation"] = "Selskapet har 124 aksjer."
        raw["translation_sha256"] = hashlib.sha256(raw["translation"].encode()).hexdigest()
        bucket.objects[_checkpoint_key(identity)] = json.dumps(raw).encode()
        self.assertIsNone(await _read_translation_checkpoint(bucket, identity, original))

    async def test_document_retry_reuses_translation_after_summary_error(self):
        class Bucket:
            def __init__(self):
                self.objects = {}
            async def put(self, key, raw, **kwargs):
                self.objects[key] = raw
            async def get(self, key):
                if key not in self.objects:
                    return None
                raw = self.objects[key]
                async def body():
                    return raw
                return SimpleNamespace(size=len(raw), arrayBuffer=body)
        class Repository:
            def __init__(self):
                self.updates = []
            async def all(self, query, parameters):
                return [{"id": 9, "url": "https://example.com/a.pdf", "published_at": "2026-11-27",
                         "source_code": "CVM", "translation_attempts": 0}]
            async def first(self, query, parameters):
                return None
            async def run(self, query, parameters):
                self.updates.append((query, parameters))
                return SimpleNamespace(meta=SimpleNamespace(changes=1))
        class Provider:
            model = "test"
            def __init__(self):
                self.translations = 0
                self.summaries = 0
            async def complete(self, instruction, text):
                if instruction.startswith("Oversett bare tekstverdiene"):
                    self.translations += 1
                    fields = json.loads(text)
                    assert all(not any(ch.isnumeric() for ch in value) for value in fields.values())
                    return json.dumps({key: value.replace("A companhia informa que tem", "Selskapet opplyser at det har")
                                       .replace("ações", "aksjer") for key, value in fields.items()})
                self.summaries += 1
                return ("ugyldig" if self.summaries <= 2 else
                        '{"title":"Tittel","summary":"Kort fortalt: Selskapet har 123 aksjer."}')
        async def fetcher(*args, **kwargs):
            async def body():
                return b"%PDF-test"
            return SimpleNamespace(ok=True, headers={}, arrayBuffer=body)
        repository, bucket, provider = Repository(), Bucket(), Provider()
        first, second = [], []
        with patch("bemobi_document_translation.extract_pdf_text",
                   return_value="A companhia informa que tem 123 ações. " * 10):
            result = await process_pending_translations(repository, bucket, provider,
                                                        fetcher=fetcher, diagnostics=first)
            self.assertEqual(result["failed"], 1)
            self.assertEqual(first[0]["summary_error"], "invalid_json")
            self.assertEqual(first[0]["translation_checkpoint"], "saved")
            result = await process_pending_translations(repository, bucket, provider,
                                                        fetcher=fetcher, diagnostics=second)
        self.assertEqual(result["completed"], 1)
        self.assertEqual(second[0]["translation_checkpoint"], "reused")
        self.assertEqual(provider.translations, 1)
        self.assertEqual(provider.summaries, 3)


    async def test_summary_checkpoint_resumes_sections_and_validates_identity(self):
        class Bucket:
            def __init__(self):
                self.objects = {}
            async def put(self, key, raw, **kwargs):
                self.objects[key] = raw
            async def get(self, key):
                raw = self.objects.get(key)
                if raw is None:
                    return None
                async def body():
                    return raw
                return SimpleNamespace(size=len(raw), arrayBuffer=body)

        class Provider:
            model = "test"
            def __init__(self):
                self.calls = []
                self.fail = True
            async def complete(self, instruction, text):
                self.calls.append(text)
                if self.fail and text == "B" * 48000:
                    raise RuntimeError("syntetisk avbrudd")
                return '{"title":"Tittel","summary":"Kort fortalt: Sammendrag."}'

        text = "A" * 48000 + "B" * 48000
        bucket, provider = Bucket(), Provider()
        identity = _checkpoint_identity("a" * 64, text, provider.model)
        with self.assertRaises(RuntimeError):
            await _summarize_document(provider, text, bucket=bucket, identity=identity, trace={})
        self.assertEqual(len(provider.calls), 2)
        self.assertEqual(len(bucket.objects), 1)
        provider.fail = False
        trace = {}
        result = await _summarize_document(provider, text, bucket=bucket, identity=identity, trace=trace)
        self.assertEqual(len(provider.calls), 4)
        self.assertEqual(trace["summary_checkpoints_reused"], 1)
        self.assertEqual(trace["summary_checkpoints_saved"], 2)
        trace = {}
        self.assertEqual(await _summarize_document(provider, text, bucket=bucket, identity=identity, trace=trace), result)
        self.assertEqual(len(provider.calls), 4)
        self.assertEqual(trace["summary_checkpoints_reused"], 3)
        self.assertTrue(all(not is_safe_translated_key(key) for key in bucket.objects))

        # Matching hash alone cannot bypass strict summary-format validation.
        key = next(iter(bucket.objects))
        raw = json.loads(bucket.objects[key])
        raw["response"] = '{"title":"A","summary":"B","extra":1}'
        raw["response_sha256"] = hashlib.sha256(raw["response"].encode()).hexdigest()
        bucket.objects[key] = json.dumps(raw).encode()
        await _summarize_document(provider, text, bucket=bucket, identity=identity)
        self.assertEqual(len(provider.calls), 5)
        other = _checkpoint_identity("a" * 64, text, "other-model")
        await _summarize_document(provider, text, bucket=bucket, identity=other)
        self.assertEqual(len(provider.calls), 8)

    async def test_summary_checkpoint_storage_failure_is_nonblocking(self):
        class Bucket:
            async def get(self, key):
                raise OSError("syntetisk R2-feil")
            async def put(self, key, raw, **kwargs):
                raise OSError("syntetisk R2-feil")

        class Provider:
            model = "test"
            async def complete(self, instruction, text):
                return '{"title":"Tittel","summary":"Kort fortalt: Sammendrag."}'

        identity = _checkpoint_identity("a" * 64, "Original", "test")
        trace = {}
        self.assertEqual(
            await _summarize_document(Provider(), "Original", bucket=Bucket(), identity=identity, trace=trace),
            ("Tittel", "Kort fortalt: Sammendrag."),
        )
        self.assertEqual(trace["summary_checkpoint_write_failures"], 1)


class FakeWorkersAI:
    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def run(self, model: str, inputs: dict[str, object]) -> object:
        self.calls.append((model, inputs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class WorkersAIProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_workers_ai_binding_is_used_without_api_key(self) -> None:
        ai = FakeWorkersAI({"response": "Norsk oversettelse"})
        provider = WorkersAIProvider(ai=ai, model=DEFAULT_WORKERS_AI_MODEL)

        result = await provider.complete("Oversett til norsk", "Texto português")

        self.assertEqual(result, "Norsk oversettelse")
        self.assertEqual(ai.calls[0][0], "@cf/google/gemma-4-26b-a4b-it")
        messages = ai.calls[0][1]["messages"]
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[1]["content"], "Texto português")
        self.assertEqual(ai.calls[0][1]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(ai.calls[0][1]["max_completion_tokens"], 4096)
        self.assertNotIn("max_tokens", ai.calls[0][1])
        self.assertNotIn("api_key", provider.__dataclass_fields__)

    async def test_chat_completion_response_and_truncation(self) -> None:
        provider = WorkersAIProvider(FakeWorkersAI({"choices": [{
            "finish_reason": "stop", "message": {"content": "Norsk tekst"}}]}), DEFAULT_WORKERS_AI_MODEL)
        self.assertEqual(await provider.complete("Oversett", "Texto"), "Norsk tekst")
        provider = WorkersAIProvider(FakeWorkersAI({"choices": [{
            "finish_reason": "length", "message": {"content": "Avkortet tekst"}}]}), DEFAULT_WORKERS_AI_MODEL)
        with self.assertRaisesRegex(RuntimeError, "fullførte ikke"):
            await provider.complete("Oversett", "Texto")

    async def test_summary_json_is_returned_unchanged(self) -> None:
        summary = '{"title":"Styreprotokoll","summary":"Kort fortalt: Vedtak."}'
        provider = WorkersAIProvider(
            ai=FakeWorkersAI({"response": summary}), model=DEFAULT_WORKERS_AI_MODEL
        )

        self.assertEqual(await provider.complete("Oppsummer", "Dokument"), summary)

    async def test_rate_limit_is_propagated_to_document_error_handling(self) -> None:
        provider = WorkersAIProvider(
            ai=FakeWorkersAI(RuntimeError("rate limit")),
            model=DEFAULT_WORKERS_AI_MODEL,
        )

        with self.assertRaisesRegex(RuntimeError, "rate limit"):
            await provider.complete("Oversett", "Dokument")

    async def test_invalid_workers_ai_response_fails_clearly(self) -> None:
        provider = WorkersAIProvider(
            ai=FakeWorkersAI({"unexpected": "value"}), model=DEFAULT_WORKERS_AI_MODEL
        )

        with self.assertRaisesRegex(RuntimeError, "tomt eller ugyldig"):
            await provider.complete("Oversett", "Dokument")


class AIProductionProbeTest(unittest.IsolatedAsyncioTestCase):
    async def test_synthetic_probe_uses_real_binding_without_document(self):
        ai = FakeWorkersAI({"choices": [{"finish_reason": "stop",
                         "message": {"content": "Selskapet har 123 aksjer."}}]})
        result = await probe_workers_ai(WorkersAIProvider(ai, DEFAULT_WORKERS_AI_MODEL))
        self.assertEqual(result, {"status": "ok", "binding_calls": 1})
        self.assertEqual(ai.calls[0][1]["max_completion_tokens"], 128)

    async def test_probe_failure_does_not_claim_any_document(self):
        class Repository:
            def __init__(self):
                self.writes = []
            async def first(self, query, parameters):
                if "SELECT sd.id" in query:
                    return {"id": 9}
                return {"pending": 7, "failed": 3, "exhausted": 1, "overdue": 7}
            async def run(self, *args):
                self.writes.append(args)
                raise AssertionError("No write permitted on failed probe")
            async def all(self, *args):
                raise AssertionError("No document selection permitted on failed probe")
        repository = Repository()
        ai = FakeWorkersAI(RuntimeError("InferenceError: 3036: daily quota secret"))
        result = await run_translation_queue(repository, SimpleNamespace(),
                                             WorkersAIProvider(ai, DEFAULT_WORKERS_AI_MODEL))
        self.assertEqual(result["selected"], 0)
        self.assertEqual(result["ai_probe"]["error"]["code"], 3036)
        self.assertEqual(result["ai_probe"]["error"]["category"], "quota")
        self.assertEqual(result["status"], "partial")
        self.assertNotIn("secret", str(result))
        self.assertEqual(repository.writes, [])


class OriginalFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_cvm_alternate_preserves_exact_filing_identity(self):
        from bemobi_cvm_rad import filing_identity
        url = ("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?"
               "CodigoInstituicao=1&Tela=ext&descTipo=IPE&numProtocolo=12&numSequencia=34&numVersao=2")
        alternate = _official_document_fallbacks(url)[0]
        self.assertNotEqual(url, alternate)
        self.assertEqual(filing_identity(url), filing_identity(alternate))
        calls = []

        async def fetcher(candidate, **kwargs):
            calls.append(candidate)
            if candidate == url:
                return SimpleNamespace(ok=False, status=526)
            async def body():
                return b"%PDF-1.4 test\n%%EOF"
            return SimpleNamespace(ok=True, headers={}, arrayBuffer=body)

        trace = {"downloads": []}
        self.assertEqual(await _download_original(url, None, fetcher, trace=trace), b"%PDF-1.4 test\n%%EOF")
        self.assertEqual(trace["downloads"], [{"route": "original", "result": "http_error", "http": 526},
                                              {"route": "official_alternative", "result": "ok"}])
        self.assertEqual(calls, [url, alternate])
        self.assertEqual(_official_document_fallbacks("https://example.com/a.pdf"), [])

    async def test_summary_is_bounded_and_all_sections_are_used(self):
        class Provider:
            def __init__(self):
                self.calls = []
            async def complete(self, instruction, text):
                self.calls.append(text)
                return '{"title":"Tittel","summary":"Kort fortalt: Sammendrag."}'
        provider = Provider()
        await _summarize_document(provider, "A" * 48_000 + "B" * 48_000)
        self.assertEqual(provider.calls[:2], ["A" * 48_000, "B" * 48_000])
        self.assertEqual(len(provider.calls), 3)
        self.assertTrue(all(len(x) <= 48_000 for x in provider.calls))


class TranslationRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_stale_processing_document_is_selected_but_recent_one_is_not(
        self,
    ) -> None:
        class Repository:
            def __init__(self) -> None:
                self.connection = sqlite3.connect(":memory:")
                self.connection.row_factory = sqlite3.Row
                self.connection.executescript("""
                    CREATE TABLE sources (id INTEGER PRIMARY KEY, code TEXT);
                    CREATE TABLE source_documents (
                        id INTEGER PRIMARY KEY,
                        source_id INTEGER,
                        url TEXT,
                        title TEXT,
                        published_at TEXT,
                        content_sha256 TEXT,
                        metadata_json TEXT,
                        translation_status TEXT,
                        translation_processed_at TEXT,
                        translation_attempts INTEGER NOT NULL DEFAULT 0
                    );
                    INSERT INTO sources VALUES (1, 'CVM');
                    INSERT INTO source_documents (id,source_id,url,title,published_at,content_sha256,translation_status,translation_processed_at) VALUES (
                        1, 1, 'https://example.com/old.pdf', 'Gammel', NULL, NULL,
                        'PROCESSING', strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 hours')
                    );
                    INSERT INTO source_documents (id,source_id,url,title,published_at,content_sha256,translation_status,translation_processed_at) VALUES (
                        2, 1, 'https://example.com/new.pdf', 'Ny', NULL, NULL,
                        'PROCESSING', strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    );
                    INSERT INTO source_documents
                        (id,source_id,url,title,translation_status,translation_processed_at,translation_attempts)
                        VALUES
                        (3,1,'https://example.com/failed.pdf','Feilet','FAILED',strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 hours'),1),
                        (4,1,'https://example.com/recent.pdf','Nylig','FAILED',strftime('%Y-%m-%dT%H:%M:%fZ','now'),1),
                        (5,1,'https://example.com/exhausted.pdf','Oppbrukt','FAILED',strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 hours'),3),
                        (6,1,'https://example.com/retry.pdf','Vent','PENDING',strftime('%Y-%m-%dT%H:%M:%fZ','now'),1);
                    INSERT INTO source_documents
                        (id,source_id,url,title,published_at,translation_status,translation_attempts)
                        VALUES (7,1,'https://example.com/queued.pdf','Ny kø',date('now'),'PENDING',0);
                    UPDATE source_documents SET published_at=date('now','-3 months') WHERE id=3;
                    """)

            async def all(self, query: str, parameters: tuple[object, ...]):
                rows = [dict(row) for row in self.connection.execute(query, parameters).fetchall()]
                self.selected = [row["id"] for row in rows]
                return rows

            async def run(self, query: str, parameters: tuple[object, ...]):
                return SimpleNamespace(meta=SimpleNamespace(changes=0))

        repository = Repository()
        result = await process_pending_translations(
            repository, SimpleNamespace(), FakeWorkersAI({"response": "ubrukt"})
        )

        self.assertEqual(result, {"selected": 3, "completed": 0, "failed": 0})
        self.assertEqual(repository.selected, [3, 1, 7])
        await process_pending_translations(repository, SimpleNamespace(),
                                           FakeWorkersAI({"response": "ubrukt"}), limit=1)
        self.assertEqual(repository.selected, [3])

    async def test_rate_limit_keeps_document_pending_for_next_run(self) -> None:
        class Repository:
            def __init__(self) -> None:
                self.updates: list[tuple[str, tuple[object, ...]]] = []

            async def all(self, query: str, parameters: tuple[object, ...]):
                return [
                    {
                        "id": 9,
                        "url": "https://example.com/document.pdf",
                        "title": "Dokument",
                        "published_at": "2026-09-09",
                        "content_sha256": None,
                    }
                ]

            async def first(self, query: str, parameters: tuple[object, ...]):
                return None

            async def run(self, query: str, parameters: tuple[object, ...]):
                self.updates.append((query, parameters))
                return SimpleNamespace(meta=SimpleNamespace(changes=1))

        async def fetcher(*args: object, **kwargs: object) -> SimpleNamespace:
            async def array_buffer() -> bytes:
                return b"%PDF test"

            return SimpleNamespace(ok=True, headers={}, arrayBuffer=array_buffer)

        repository = Repository()
        provider = WorkersAIProvider(
            ai=FakeWorkersAI(RuntimeError("rate limit")),
            model=DEFAULT_WORKERS_AI_MODEL,
        )
        diagnostics = []
        with patch(
            "bemobi_document_translation.extract_pdf_text",
            return_value="A companhia e os acionistas " * 10,
        ):
            result = await process_pending_translations(
                repository,
                SimpleNamespace(),
                provider,
                fetcher=fetcher,
                diagnostics=diagnostics,
            )

        self.assertEqual(result, {"selected": 1, "completed": 0, "failed": 1})
        self.assertEqual(diagnostics[0]["stage"], "translation")
        self.assertEqual(diagnostics[0]["ai_provider_calls"], 1)
        self.assertEqual(diagnostics[0]["ai_binding_calls"], 1)
        self.assertEqual(diagnostics[0]["ai_responses"], 0)
        self.assertEqual(diagnostics[0]["downloads"][0]["result"], "ok")
        final_query, final_parameters = repository.updates[-1]
        self.assertIn("translation_status='PENDING'", final_query)
        self.assertEqual(final_parameters, ("translation:WorkersAIError: ai_category=quota; ai_code=0; ai_http=0", 9))


class FakeRepository:
    def __init__(self, document_ids: list[int] | None = None) -> None:
        self.document_ids = [9] if document_ids is None else document_ids
        self.updates: list[tuple[str, tuple[object, ...]]] = []

    async def all(self, query: str, parameters: tuple[object, ...]):
        self.query = query
        self.parameters = parameters
        return [{"id": document_id} for document_id in self.document_ids]

    async def run(self, query: str, parameters: tuple[object, ...]):
        self.updates.append((query, parameters))


class BackfillTest(unittest.IsolatedAsyncioTestCase):
    async def test_backfill_respects_document_date_and_limit(self) -> None:
        repository = FakeRepository()
        count = await queue_translation_backfill(
            repository, document_id=9, after="2026-01-01", limit=1
        )
        self.assertEqual(count, 1)
        self.assertIn("sd.id=?", repository.query)
        self.assertIn("substr(sd.published_at,1,10)>=?", repository.query)
        self.assertEqual(repository.parameters, (9, "2026-01-01", 1))
        self.assertEqual(repository.updates[0][1], (9,))

    async def test_backfill_queues_one_hundred_documents_in_one_write(self) -> None:
        document_ids = list(range(1, 101))
        repository = FakeRepository(document_ids)

        count = await queue_translation_backfill(repository, limit=100)

        self.assertEqual(count, 100)
        self.assertEqual(len(repository.updates), 1)
        query, parameters = repository.updates[0]
        self.assertEqual(query.count("?"), 100)
        self.assertEqual(parameters, tuple(document_ids))


if __name__ == "__main__":
    unittest.main()


class ChunkValueRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_retry_preserves_exact_original_values(self):
        from bemobi_document_translation import translate_verified_chunk
        class Provider:
            async def complete(self, instruction, text):
                self.calls = getattr(self,"calls",0)+1
                assert text == "A companhia tem 123 ações, R$ 18,5."
                return "Selskapet har 124 aksjer." if self.calls == 1 else "Selskapet har 123 aksjer, R$ 18,5."
        trace={}
        result=await translate_verified_chunk(Provider(),"chunk-0001","A companhia tem 123 ações, R$ 18,5.",trace)
        self.assertIn("123",result)
        self.assertEqual(trace["value_chunk_retries"],1)

    async def test_failed_retry_rejects_instead_of_publishing(self):
        from bemobi_document_translation import translate_verified_chunk, ValuePreservationError
        class Provider:
            async def complete(self,instruction,text):
                return "Selskapet har 124 aksjer."
        trace={}
        with self.assertRaises(ValuePreservationError):
            await translate_verified_chunk(Provider(),"chunk-0001","A companhia tem 123 ações.",trace)
        self.assertEqual(trace["value_missing_count"],1)
        self.assertEqual(trace["value_chunk_retries"],1)


class BoundedDocumentProgressTest(unittest.IsolatedAsyncioTestCase):
    async def test_part_30_checks_framed_punctuation_before_saving_checkpoint(self):
        from unittest.mock import AsyncMock

        from bemobi_document_translation import _part_identity
        from bemobi_financial_rows import financial_row_signature

        class Bucket:
            def __init__(self):
                self.objects = {}

            async def put(self, key, raw, **metadata):
                self.objects[key] = raw

            async def get(self, key):
                if key in self.objects:
                    raw = self.objects[key]
                    return SimpleNamespace(size=len(raw), arrayBuffer=AsyncMock(return_value=raw))
                return None

        class Provider:
            model = "test"

            def __init__(self, framed):
                self.framed = framed
                self.calls = 0

            async def complete(self, instruction, payload):
                if self.calls == 5:
                    assert payload == source
                    return '{"title":"Regnskap","summary":"Oversikt over selskapets driftsinntekter."}'
                self.calls += 1
                if not payload.startswith("{"):
                    assert payload == "Receita"
                    return "Inntekt;"
                fields = json.loads(payload)
                assert list(fields.values()) == ["Receita"]
                if self.calls == 5:
                    assert "faste markøren QXZ" in instruction
                    return json.dumps({key: self.framed for key in fields})
                return json.dumps({key: "Inntekt;" for key in fields})

        prior_text = "A companhia informa que tem 123 ações."
        prefix = [(f"chunk-{n:04d}", prior_text) for n in range(1, 30)]
        pdf = b"%PDF test fixture"
        digest = hashlib.sha256(pdf).hexdigest()
        row = {"id": 252, "source_code": "CVM", "url": "https://example.invalid/test.pdf",
               "published_at": "2025-08-14", "translation_attempts": 2,
               "metadata_json": json.dumps({"translation_post_1295_retry_252": {
                   "verified_pdf_sha256": digest, "queued_at": "2026-12-19T13:00:00.000Z",
               }})}
        for second_suffix, framed, accepted in (
            ("\u00a0:", "Inntekt: QXZ", True),
            (" ;", "Inntekt: QXZ", False),
            ("\u00a0:", "Inntekt, QXZ", False),
            ("\u00a0:", "Inntekt 999: QXZ", False),
            ("\u00a0:", "-Inntekt: QXZ", False),
        ):
            with self.subTest(second_suffix=second_suffix, framed=framed):
                part = f"Receita :  -100  18,50\nReceita{second_suffix}  (100)  25,00"
                chunks = [*prefix, ("chunk-0030", part)]
                source = "\n\n".join(text for _, text in chunks)
                bucket, provider = Bucket(), Provider(framed)
                repo = SimpleNamespace(
                    all=AsyncMock(return_value=[row]), first=AsyncMock(return_value=None),
                    run=AsyncMock(return_value=SimpleNamespace(meta=SimpleNamespace(changes=1))),
                )
                identity = _checkpoint_identity(digest, source, provider.model)
                for previous in prefix:
                    await _write_translation_checkpoint(
                        bucket, _part_identity(identity, *previous), "Selskapet opplyser at det har 123 aksjer.",
                    )
                traces = []
                with (
                    patch("bemobi_translation_mirror.read_translation_mirror", new=AsyncMock(return_value=pdf)),
                    patch("bemobi_document_translation.extract_pdf_text", return_value=source),
                    patch("bemobi_document_translation.stable_chunks", return_value=chunks),
                ):
                    fetcher = AsyncMock(side_effect=AssertionError("No network in document fixture"))
                    result = await process_pending_translations(
                        repo, bucket, provider, limit=1, fetcher=fetcher, diagnostics=traces,
                    )
                fetcher.assert_not_awaited()
                self.assertEqual(provider.calls, 5)
                self.assertEqual(traces[0]["recovery_source_hash"], "match")
                part_identity = _part_identity(identity, *chunks[-1])
                saved = await _read_translation_checkpoint(bucket, part_identity, part)
                if accepted:
                    self.assertEqual(saved, part.replace("Receita", "Inntekt"))
                    self.assertEqual(financial_row_signature(saved), (("-100", "18,50"), ("(100)", "25,00")))
                    self.assertEqual(traces[0]["parts_reused"], 29)
                    self.assertEqual(traces[0]["pdf_readback"], "verified")
                    self.assertEqual(result["completed"], 1)
                else:
                    self.assertIsNone(saved)
                    self.assertNotIn(_checkpoint_key(part_identity), bucket.objects)
                    self.assertFalse(any(is_safe_translated_key(key) for key in bucket.objects))
                    self.assertEqual(traces[0]["numeric_frame_result"], "fragment_rejected")
                    self.assertEqual(result["failed"], 1)

    async def test_large_document_resumes_only_verified_parts(self):
        from bemobi_document_translation import _translate_document_parts

        class Bucket:
            def __init__(self):
                self.objects = {}
            async def put(self, key, raw, **kwargs):
                self.objects[key] = raw
            async def get(self, key):
                raw = self.objects.get(key)
                if raw is None:
                    return None
                async def body():
                    return raw
                return SimpleNamespace(size=len(raw), arrayBuffer=body)

        class Provider:
            model = "test"
            def __init__(self):
                self.calls = []
            async def complete(self, instruction, text):
                self.calls.append(text)
                return text.replace("A companhia", "Selskapet")

        chunks = [(f"chunk-{i:04d}", f"A companhia tem {i} ações.") for i in range(1, 9)]
        text = "\n\n".join(chunk for _, chunk in chunks)
        identity = _checkpoint_identity("a" * 64, text, "test")
        bucket, provider, trace = Bucket(), Provider(), {}
        with patch("bemobi_document_translation.MAX_NEW_CHUNKS_PER_CLAIM", 3):
            self.assertIsNone(await _translate_document_parts(bucket, identity, chunks, provider, trace))
            self.assertEqual(len(provider.calls), 3)
            self.assertEqual(trace["parts_saved"], 3)
            self.assertIsNone(await _translate_document_parts(bucket, identity, chunks, provider, trace))
            self.assertEqual(len(provider.calls), 6)
            self.assertEqual(trace["parts_reused"], 3)
            translated = await _translate_document_parts(bucket, identity, chunks, provider, trace)
        self.assertEqual(len(provider.calls), 8)
        self.assertEqual(trace["parts_reused"], 6)
        self.assertEqual(validate_preserved_values(text, translated), [])
        self.assertTrue(all(not is_safe_translated_key(key) for key in bucket.objects))
        # Tampered checkpoint must not be accepted even with a matching hash.
        key = next(iter(bucket.objects))
        raw = json.loads(bucket.objects[key])
        raw["translation"] = "Selskapet har 999 aksjer."
        raw["translation_sha256"] = hashlib.sha256(raw["translation"].encode()).hexdigest()
        bucket.objects[key] = json.dumps(raw).encode()
        await _translate_document_parts(bucket, identity, chunks, provider, {})
        self.assertEqual(len(provider.calls), 9)

    async def test_smaller_parts_recover_without_weakening_value_validation(self):
        from bemobi_document_translation import translate_verified_chunk
        original = ("A companhia informa R$ 123,45 e 12,4 % em 09/09/2026. " * 30).strip()
        class Provider:
            async def complete(self, instruction, text):
                if len(text) > 1000:
                    return "Selskapet har ingen verdier."
                return text.replace("A companhia", "Selskapet")
        trace = {}
        translated = await translate_verified_chunk(Provider(), "chunk-0001", original, trace)
        self.assertEqual(validate_preserved_values(original, translated), [])
        self.assertGreater(trace["value_chunk_splits"], 0)

    async def test_terminal_split_parts_can_recover_with_protected_values(self):
        from bemobi_document_translation import translate_verified_chunk
        original = ("A companhia informa R$ 123,45 e 12,4 % em 09/09/2026. " * 30).strip()

        class Provider:
            async def complete(self, instruction, text):
                markers = text.count("ZXQVALUE")
                if 0 < markers <= 30:
                    return text.replace("A companhia informa", "Selskapet opplyser")
                return "Selskapet har ingen verdier."

        trace = {}
        result = await translate_verified_chunk(Provider(), "chunk-0001", original, trace)
        self.assertEqual(validate_preserved_values(original, result), [])
        self.assertIn("Selskapet opplyser", result)
        self.assertGreater(trace["protected_value_leaf_recovered"], 0)
        self.assertLessEqual(trace["protected_value_leaf_attempts"], 4)

    async def test_terminal_protected_recovery_rejects_invented_numbers(self):
        from bemobi_document_translation import translate_verified_chunk, ValuePreservationError
        original = ("A companhia informa R$ 123,45 e 12,4 % em 09/09/2026. " * 30).strip()

        class Provider:
            async def complete(self, instruction, text):
                markers = text.count("ZXQVALUE")
                if 0 < markers <= 30:
                    return text.replace("A companhia informa", "Selskapet opplyser") + " 999"
                return "Selskapet har ingen verdier."

        trace = {}
        with self.assertRaises(ValuePreservationError):
            await translate_verified_chunk(Provider(), "chunk-0001", original, trace)
        self.assertGreater(trace["protected_value_leaf_attempts"], 0)
        self.assertNotIn("protected_value_leaf_recovered", trace)

    async def test_progress_releases_claim_without_consuming_failed_attempt(self):
        class Repository:
            def __init__(self):
                self.updates = []
            async def all(self, query, parameters):
                return [{"id": 9, "url": "https://example.com/a.pdf", "published_at": "2026-11-27",
                         "source_code": "CVM", "translation_attempts": 2}]
            async def first(self, query, parameters):
                return None
            async def run(self, query, parameters):
                self.updates.append((query, parameters))
                return SimpleNamespace(meta=SimpleNamespace(changes=1))

        class Provider:
            model = "test"
        async def fetcher(*args, **kwargs):
            async def body():
                return b"%PDF-test"
            return SimpleNamespace(ok=True, headers={}, arrayBuffer=body)
        repository, diagnostics = Repository(), []
        with patch("bemobi_document_translation.extract_pdf_text",
                   return_value="A companhia informa que tem 123 ações. " * 10), \
             patch("bemobi_document_translation._translate_document_parts", return_value=None):
            result = await process_pending_translations(repository, SimpleNamespace(), Provider(),
                                                        fetcher=fetcher, diagnostics=diagnostics)
        self.assertEqual(result, {"selected": 1, "completed": 0, "failed": 0, "deferred": 1})
        query, params = repository.updates[-1]
        self.assertIn("translation_attempts=translation_attempts-1", query)
        self.assertIn("translation_processed_at=NULL", query)
        self.assertIn("translation_status='PENDING'", query)
        self.assertEqual(params, (9, 3))
        self.assertEqual(diagnostics[0]["outcome"], "progress")


class TranslationQueueWarningPolicyTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE sources(id INTEGER PRIMARY KEY, code TEXT);
            INSERT INTO sources VALUES (1,'CVM'),(2,'BEMOBI_IR'),(3,'OTHER');
            CREATE TABLE source_documents(
                source_id INTEGER, translation_status TEXT, translation_attempts INTEGER,
                translation_processed_at TEXT, translation_error TEXT,
                published_at TEXT, metadata_json TEXT);
        """)

    def tearDown(self):
        self.db.close()

    def add(self, status="PENDING", *, source=1, attempts=0, error=None,
            staged=None, age="-30 days", processed=None, metadata=None):
        if metadata is None:
            metadata = "{}"
            if staged is not None:
                stamp = self.db.execute("SELECT datetime('now',?)", (staged,)).fetchone()[0]
                metadata = json.dumps({"translation_backfill_queued_at": stamp})
        stamp = None if processed is None else self.db.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now',?)", (processed,)).fetchone()[0]
        self.db.execute("""
            INSERT INTO source_documents VALUES(?,?,?,?,?,date('now',?),?)
        """, (source,status,attempts,stamp,error,age,metadata))

    async def first(self, sql, parameters):
        return dict(self.db.execute(sql, parameters).fetchone())

    async def test_fresh_historical_queue_does_not_warn(self):
        self.add(staged="-2 hours")
        self.add(staged="-3 hours", attempts=1, processed="-1 hour")
        self.add(age="-10 days", source=3)
        with patch("bemobi_document_translation.process_pending_translations",
                   return_value={"selected":0,"completed":0,"failed":0}):
            result = await run_translation_queue(self, object(), SimpleNamespace(model="test"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["queue"]["historical_pending"], 2)
        self.assertEqual(result["queue"]["overdue"], 0)

    async def test_real_failures_are_not_hidden_by_recent_staging(self):
        self.add(staged="-2 hours", attempts=1, error="AI error")
        self.add("FAILED", staged="-2 hours", attempts=3)
        self.add("PROCESSING", staged="-1 hour", processed="-7 hours")
        self.add("PROCESSING", staged="-1 hour", processed="-1 hour")
        queue = await translation_queue_health(self)
        self.assertEqual(queue["retry_pending"], 1)
        self.assertEqual(queue["failed"], 1)
        self.assertEqual(queue["exhausted"], 1)
        self.assertEqual(queue["overdue"], 1)
        self.assertEqual(queue["historical_pending"], 0)

    async def test_pending_retry_alone_warns(self):
        self.add(staged="-2 hours", attempts=1, error="AI error")
        with patch("bemobi_document_translation.process_pending_translations",
                   return_value={"selected":0,"completed":0,"failed":0}):
            result = await run_translation_queue(self, object(), SimpleNamespace(model="test"))
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["queue"]["retry_pending"], 1)

    async def test_old_staging_and_invalid_metadata_still_warn(self):
        self.add(staged="-25 hours")
        self.add()
        self.add(metadata="{broken")
        self.add(staged="+2 days")
        self.add(age="0 days", source=2)
        queue = await translation_queue_health(self)
        self.assertEqual(queue["overdue"], 4)
        self.assertEqual(queue["historical_pending"], 0)


class PublishedPdfIntegrityTest(unittest.IsolatedAsyncioTestCase):
    async def test_archived_pdf_must_be_valid_and_identical_on_readback(self):
        from bemobi_document_translation import archive_verified_translation, NumericOccurrenceError
        class Bucket:
            raw = None
            corrupt = False
            async def put(self, key, raw, **kwargs):
                self.raw = raw
            async def get(self, key):
                data = b"corrupt" if self.corrupt else self.raw
                async def body():
                    return data
                return SimpleNamespace(size=len(data), arrayBuffer=body)
        bucket = Bucket()
        key = "translated/bemobi/" + "a"*64 + "/bemobi-norsk.pdf"
        date = "2026-12-05"
        original = "Receita 100 200"
        invalid = render_norwegian_pdf("Rapport", date, "Inntekter 100 100 200")
        with self.assertRaises(NumericOccurrenceError):
            await archive_verified_translation(bucket, key, original, date, invalid)
        self.assertIsNone(bucket.raw)
        good = render_norwegian_pdf("Rapport", date, "Inntekter 100 200")
        await archive_verified_translation(bucket, key, original, date, good)
        self.assertEqual(bucket.raw, good)
        bucket.corrupt = True
        with self.assertRaisesRegex(ValueError, "Arkivert PDF"):
            await archive_verified_translation(bucket, key, original, date, good)

    async def test_verified_mirror_precedes_unstable_upstream_transport(self):
        from bemobi_document_translation import _download_original
        from unittest.mock import AsyncMock
        url = "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&Tela=ext&descTipo=IPE&numProtocolo=12&numSequencia=34&numVersao=2"
        fetcher = AsyncMock(side_effect=AssertionError("Upstream must not be used"))
        with patch("bemobi_translation_mirror.read_translation_mirror",
                   new=AsyncMock(return_value=b"%PDF verified")) as mirror:
            raw = await _download_original(url, object(), fetcher, delivery="2026-12-05")
        self.assertEqual(raw, b"%PDF verified")
        mirror.assert_awaited_once()
        fetcher.assert_not_awaited()


class RecoveryQueueSchedulingTest(unittest.IsolatedAsyncioTestCase):
    async def test_verified_repair_is_queued_before_untouched_ordinary_work(self):
        from unittest.mock import AsyncMock
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        repository = SimpleNamespace(first=AsyncMock(return_value={"id": 42}))
        events = []

        async def recover(*args):
            events.append("recovery")
            return {"status": "requeued", "document_id": 7538, "kind": "ready_repair"}

        async def process(*args, **kwargs):
            events.append("ordinary")
            self.assertEqual(kwargs["limit"], 2)
            return {"selected": 2, "completed": 1, "failed": 0, "deferred": 1}

        with patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock(return_value={"status":"ok"})), \
             patch("bemobi_translation_recovery.requeue_one_verified_ready", new=AsyncMock(side_effect=recover)), \
             patch("bemobi_translation_recovery.requeue_one_verified_failure", new=AsyncMock()) as failed, \
             patch("bemobi_document_translation.process_pending_translations", new=AsyncMock(side_effect=process)), \
             patch("bemobi_document_translation.translation_queue_health", new=AsyncMock(return_value={"failed":0,"exhausted":0,"overdue":0,"retry_pending":0})):
            result = await run_translation_queue(repository, object(), provider, limit=2)
        self.assertEqual(events, ["recovery", "ordinary"])
        self.assertEqual(result["numeric_recovery_campaign"]["document_id"], 7538)
        self.assertEqual(result["selected"], 2)
        failed.assert_not_awaited()

    async def test_empty_queue_without_repair_candidate_never_probes(self):
        from unittest.mock import AsyncMock
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        repository = SimpleNamespace(first=AsyncMock(return_value=None), all=AsyncMock(return_value=[]))
        with patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock()) as probe, \
             patch("bemobi_document_translation.process_pending_translations", new=AsyncMock(return_value={"selected":0,"completed":0,"failed":0})), \
             patch("bemobi_document_translation.translation_queue_health", new=AsyncMock(return_value={"failed":0,"exhausted":0,"overdue":0,"retry_pending":0})):
            result = await run_translation_queue(repository, object(), provider)
        probe.assert_not_awaited()
        self.assertEqual(result["ai_probe"]["status"], "not_run")
        self.assertNotIn("numeric_recovery_campaign", result)

    async def test_idle_candidate_with_failed_probe_never_requeues(self):
        from unittest.mock import AsyncMock
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        repository = SimpleNamespace(first=AsyncMock(return_value=None), all=AsyncMock(return_value=[{"id":7538}]))
        with patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock(return_value={"status":"error"})), \
             patch("bemobi_translation_recovery.requeue_one_verified_ready", new=AsyncMock()) as recover, \
             patch("bemobi_document_translation.process_pending_translations", new=AsyncMock()) as process, \
             patch("bemobi_document_translation.translation_queue_health", new=AsyncMock(return_value={"failed":1})):
            result = await run_translation_queue(repository, object(), provider)
        recover.assert_not_awaited()
        process.assert_not_awaited()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["selected"], 0)


class TargetedIdleRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_targeted_candidate_in_idle_queue_gets_probe_and_retry(self):
        from unittest.mock import AsyncMock
        from bemobi_translation_recovery import UNICODE_292_SELECT
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        for probe_status in ("ok", "error"):
            repository = SimpleNamespace(first=AsyncMock(return_value=None))
            async def all_rows(sql, params):
                return [{"id": 292}] if sql == UNICODE_292_SELECT else []
            repository.all = AsyncMock(side_effect=all_rows)
            with patch("bemobi_translation_recovery.unicode_292_retry_open", return_value=True), \
                 patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock(return_value={"status":probe_status})) as probe, \
                 patch("bemobi_translation_recovery.requeue_one_verified_ready", new=AsyncMock(return_value=None)), \
                 patch("bemobi_translation_recovery.requeue_one_verified_failure", new=AsyncMock(return_value={"status":"requeued","document_id":292,"kind":"unicode_retry_1181"})) as recover, \
                 patch("bemobi_document_translation.process_pending_translations", new=AsyncMock(return_value={"selected":1,"completed":0,"failed":0})) as process, \
                 patch("bemobi_document_translation.translation_queue_health", new=AsyncMock(return_value={"failed":1,"exhausted":1,"overdue":0,"retry_pending":0})):
                result = await run_translation_queue(repository, object(), provider, limit=1)
            probe.assert_awaited_once()
            repository.all.assert_any_await(UNICODE_292_SELECT, ())
            if probe_status == "ok":
                recover.assert_awaited_once()
                process.assert_awaited_once()
                self.assertEqual(result["numeric_recovery_campaign"]["document_id"],292)
            else:
                recover.assert_not_awaited()
                process.assert_not_awaited()
                self.assertEqual(result["selected"],0)

    async def test_expired_targeted_retry_does_not_trigger_idle_probe(self):
        from unittest.mock import AsyncMock
        from bemobi_translation_recovery import UNICODE_292_SELECT
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        repository = SimpleNamespace(first=AsyncMock(return_value=None), all=AsyncMock(return_value=[]))
        with patch("bemobi_translation_recovery.unicode_292_retry_open", return_value=False), \
             patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock()) as probe, \
             patch("bemobi_document_translation.process_pending_translations", new=AsyncMock(return_value={"selected":0,"completed":0,"failed":0})), \
             patch("bemobi_document_translation.translation_queue_health", new=AsyncMock(return_value={"failed":1,"exhausted":1,"overdue":0,"retry_pending":0})):
            await run_translation_queue(repository, object(), provider)
        probe.assert_not_awaited()
        self.assertFalse(any(call.args[0] == UNICODE_292_SELECT for call in repository.all.await_args_list))


class RecoverySourceDigestTest(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def marker(digest, day):
        return {"verified_pdf_sha256": digest,
                "queued_at": f"2026-12-{day:02d}T12:00:00.000Z"}

    def test_latest_verified_marker_wins_not_fixed_priority(self):
        from bemobi_document_translation import recovery_source_digest
        keys = ("translation_ready_repair_v1", "translation_numeric_recovery_v1",
                "translation_unicode_retry_1181", "translation_numeric_retry_1207")
        for newest in keys:
            with self.subTest(newest=newest):
                metadata = {k: self.marker("a" * 64, 6) for k in keys}
                metadata[newest] = self.marker("b" * 64, 9)
                self.assertEqual(recovery_source_digest(metadata), (newest, "b" * 64))
        self.assertEqual(recovery_source_digest({}), (None, None))
        self.assertEqual(recovery_source_digest({keys[0]: self.marker("a" * 64, 6)}),
                         (keys[0], "a" * 64))

    def test_invalid_or_conflicting_marker_fails_closed(self):
        from bemobi_document_translation import recovery_source_digest
        older = {"translation_ready_repair_v1": self.marker("a" * 64, 6)}
        for marker in (None, {}, self.marker("not-a-hash", 9),
                       {"verified_pdf_sha256": "b" * 64, "queued_at": "invalid"},
                       self.marker("b" * 64, 6)):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                recovery_source_digest({**older, "translation_numeric_retry_1207": marker})

    async def test_worker_reads_verified_mirror_and_never_accepts_old_digest(self):
        from unittest.mock import AsyncMock

        class Repository:
            def __init__(self, metadata):
                self.metadata = metadata
            async def all(self, query, parameters):
                return [{"id": 1475, "url": "https://example.com/a.pdf",
                         "source_code": "CVM", "published_at": "2026-08-27",
                         "translation_attempts": 2,
                         "metadata_json": json.dumps(self.metadata)}]
            async def first(self, query, parameters):
                return None
            async def run(self, query, parameters):
                return SimpleNamespace(meta=SimpleNamespace(changes=1))

        class Provider:
            model = "test"
            async def complete(self, instruction, text):
                raise AssertionError("No AI call before verified extraction")

        older, newer = b"%PDF-old", b"%PDF-new"
        metadata = {
            "translation_ready_repair_v1": self.marker(hashlib.sha256(older).hexdigest(), 6),
            "translation_numeric_retry_1207": self.marker(hashlib.sha256(newer).hexdigest(), 9),
        }
        for raw, expected_stage, expected_hash in (
            (newer, "pdf_extraction", "match"), (older, "deduplication", "mismatch"),
        ):
            with self.subTest(expected_hash=expected_hash):
                traces = []
                with patch("bemobi_translation_mirror.read_translation_mirror",
                           new=AsyncMock(return_value=raw)) as mirror, \
                     patch("bemobi_document_translation._download_original",
                           new=AsyncMock(side_effect=AssertionError("No upstream fallback"))) as download, \
                     patch("bemobi_document_translation.extract_pdf_text",
                           side_effect=ValueError("synthetic extraction stop")) as extract:
                    result = await process_pending_translations(
                        Repository(metadata), SimpleNamespace(), Provider(),
                        fetcher=AsyncMock(), diagnostics=traces,
                    )
                self.assertEqual(result["failed"], 1)
                self.assertEqual(traces[0]["stage"], expected_stage)
                self.assertEqual(traces[0]["recovery_source_hash"], expected_hash)
                self.assertEqual(traces[0]["recovery_source_marker"], "translation_numeric_retry_1207")
                self.assertEqual(traces[0]["ai_provider_calls"], 0)
                mirror.assert_awaited_once()
                download.assert_not_awaited()
                self.assertEqual(extract.call_count, int(expected_hash == "match"))


class PercentageWordsTest(unittest.TestCase):
    def test_pairs_require_explicit_consistent_original_and_preserve_digits(self):
        from bemobi_percentage_words import reconcile_percentage_words
        from bemobi_document_translation import numeric_occurrences_match, verified_duplicate_pdf

        source = "49% (quarenta e nove por cento) e 100% (cem por\ncento)"
        wrong = "49% (førtifem prosent av selskapet og 100% (hundre\nprosent)"
        correct = "49% (førtini prosent) av selskapet og 100% (hundre\nprosent)"
        self.assertTrue(numeric_occurrences_match(source, wrong))
        self.assertEqual(reconcile_percentage_words(source, wrong), correct)
        self.assertEqual(reconcile_percentage_words(source, correct), correct)
        for body, ok in ((wrong, False), (correct, True)):
            pdf = render_norwegian_pdf("Forslag", "2026-08-27", body)
            self.assertEqual(verified_duplicate_pdf(source, pdf, "2026-08-27"), ok)
        for unconfirmed in ("49%", "49% (quarenta e cinco por cento)", "45% (quarenta e cinco por cento)"):
            with self.assertRaises(ValueError):
                reconcile_percentage_words(unconfirmed, wrong)

    def test_other_rates_decimals_and_parenthetical_explanations(self):
        from bemobi_percentage_words import reconcile_percentage_words
        source = "23 % (vinte e três por cento) e 12,49% (FXN)"
        self.assertEqual(reconcile_percentage_words(source, "23 % (tjuefem prosent) og 12,49% (FXN)"),
                         "23 % (tjuetre prosent) og 12,49% (FXN)")
        for value in ("12,49% (førtifem prosent)", "12.49% (førtifem prosent)",
                      "49% (FXN)", "−49% (førtifem prosent)", "49% (ny andel)"):
            self.assertEqual(reconcile_percentage_words(source, value), value)

    def test_revision_key_still_requires_exact_source_and_fixed_filename(self):
        from bemobi_translation_keys import translated_object_key, matches_original
        digest = "a" * 64
        key = translated_object_key(digest, percent_revision=True)
        self.assertNotEqual(key, translated_object_key(digest))
        self.assertTrue(matches_original(key, digest))
        self.assertFalse(matches_original(key, "b" * 64))
        for bad in (key + "/xyz", key.replace("-pct-v1", "-v1"), key.replace("translated", "private"),
                    key.replace(digest, "../" + digest), key + "\n"):
            self.assertFalse(is_safe_translated_key(bad))


class PercentageRevisionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from datetime import datetime, timezone
        from bemobi_translation_keys import translated_object_key
        from bemobi_document_translation import TRANSLATOR_VERSION
        from bemobi_1475_revision import publish_verified_revision

        self.now = datetime(2026, 12, 16, 19, tzinfo=timezone.utc)
        self.raw = b"exact verified CVM original"
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.key = translated_object_key(self.digest)
        self.revised = translated_object_key(self.digest, percent_revision=True)
        source = "49% (quarenta e nove por cento) do capital da 7AZ."
        text = "49% (førtifem prosent av aksjekapitalen i 7AZ."
        self.old = render_norwegian_pdf("Forslag", "2026-08-27", text)
        self.identity = _checkpoint_identity(self.digest, source, DEFAULT_WORKERS_AI_MODEL)
        self.files = {self.key: self.old, _checkpoint_key(self.identity): json.dumps({
            "identity": self.identity, "translation": text,
            "translation_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }).encode()}
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE sources(id INTEGER, code TEXT);
            INSERT INTO sources VALUES(1,'CVM');
            CREATE TABLE source_documents(id INTEGER PRIMARY KEY, document_type TEXT, source_id INTEGER, url TEXT,
             published_at TEXT, metadata_json TEXT, content_sha256 TEXT, translated_pdf_key TEXT, norwegian_title TEXT,
             translation_processed_at TEXT, translator_model TEXT, translator_version TEXT,
             translation_status TEXT, summary_status TEXT, translation_error TEXT, translation_attempts INTEGER);
        """)
        url = ("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&descTipo=IPE"
               "&numProtocolo=1562202&numSequencia=1086908&numVersao=1")
        meta = {"is_latest_version": True, "translation_text_only_retry_1245": {
            "verified_pdf_sha256": self.digest, "queued_at": "2026-12-12T11:00:00.000Z"}}
        db.execute("""INSERT INTO source_documents VALUES(1475,'CVM_IPE_METADATA',1,?,
            '2026-08-27',?,?,?,'Forslag','2026-12-12T12:34:00.000Z',?,?,'READY','READY',NULL,3)""",
            (url, json.dumps(meta), self.digest, self.key, DEFAULT_WORKERS_AI_MODEL, TRANSLATOR_VERSION))
        self.enterContext(patch("bemobi_1475_revision.SOURCE_TEXT_SHA256", hashlib.sha256(source.encode()).hexdigest()))
        self.enterContext(patch("bemobi_1475_revision.PREVIOUS_PDF_SHA256", hashlib.sha256(self.old).hexdigest()))
        self.enterContext(patch("bemobi_1475_revision.extract_pdf_text", return_value=source))
        self.mirror = self.enterContext(patch("bemobi_1475_revision.read_translation_mirror", return_value=self.raw))
        self.publish = publish_verified_revision
        self.repository = SimpleNamespace(first=self.first, run=self.update_pointer)
        self.writes = []

    async def first(self, sql, args):
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    async def update_pointer(self, sql, args):
        return SimpleNamespace(meta=SimpleNamespace(changes=self.db.execute(sql, args).rowcount))

    async def get(self, key):
        async def body():
            return self.files[key]
        return SimpleNamespace(arrayBuffer=body, size=len(self.files[key]))

    async def put(self, key, content, **kwargs):
        self.writes.append(key)
        self.files[key] = content

    async def test_switch_only_after_readback_and_preserve_old_pdf_and_attempts(self):
        from bemobi_document_translation import verified_pdf_body
        result = await self.publish(self.repository, self, now=self.now)
        self.assertEqual(result["status"], "published")
        self.assertIsNone(await self.publish(self.repository, self, now=self.now))
        row = self.db.execute("SELECT * FROM source_documents").fetchone()
        self.assertEqual(row["translated_pdf_key"], self.revised)
        self.assertEqual(row["translation_status"], "READY")
        self.assertEqual(row["translation_attempts"], 3)
        self.assertEqual(self.writes, [self.revised])
        self.assertEqual(self.files[self.key], self.old)
        self.assertIn("49% (førtini prosent)", verified_pdf_body(self.files[self.revised], "2026-08-27"))
        revision = json.loads(row["metadata_json"])["translation_percentage_revision"]
        self.assertEqual(revision["previous_key"], self.key)
        self.assertEqual(revision["published_sha256"], hashlib.sha256(self.files[self.revised]).hexdigest())

    async def test_no_publication_if_original_checkpoint_or_public_pdf_changed(self):
        self.assertIsNone(await self.publish(self.repository, self, now=self.now.replace(day=19)))
        self.mirror.return_value = b"different"
        self.assertEqual((await self.publish(self.repository, self, now=self.now))["status"], "source_mismatch")
        self.mirror.return_value = self.raw
        self.files[self.key] = b"newer PDF"
        self.assertEqual((await self.publish(self.repository, self, now=self.now))["status"], "previous_pdf_mismatch")
        self.files[self.key] = self.old
        self.files[_checkpoint_key(self.identity)] = b"{}"
        self.assertEqual((await self.publish(self.repository, self, now=self.now))["status"], "checkpoint_mismatch")
        self.assertFalse(self.writes)

    async def test_bad_readback_or_concurrent_update_keeps_old_pointer(self):
        async def corrupt(key, content, **kwargs):
            self.files[key] = b"damaged"
        with patch.object(self, "put", new=corrupt), self.assertRaises(ValueError):
            await self.publish(self.repository, self, now=self.now)
        async def concurrent(key, content, **kwargs):
            self.files[key] = content
            self.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-16T19:01:00.000Z'")
        with patch.object(self, "put", new=concurrent):
            self.assertEqual((await self.publish(self.repository, self, now=self.now))["status"], "row_changed")
        self.assertEqual(self.db.execute("SELECT translated_pdf_key FROM source_documents").fetchone()[0], self.key)
        self.assertEqual(self.files[self.key], self.old)
