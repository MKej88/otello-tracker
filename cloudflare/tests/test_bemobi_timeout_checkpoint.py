import asyncio
import hashlib
import json
import string
from types import SimpleNamespace

import pytest
from bemobi_document_translation import (
    WorkersAIError,
    _checkpoint_identity,
    _numeric_progress_bytes,
    _translate_document_parts,
    numeric_occurrences_match,
)
from bemobi_financial_rows import financial_row_signature
from bemobi_translation_keys import is_safe_translated_key

SOURCE = "\n".join(
    f"Receita {a}{b}  -{n + 1}  {n + 100}"
    for n, (a, b) in enumerate((a, b) for a in "AB" for b in string.ascii_uppercase[:16])
)
TRACE = {"document_id": 253, "recovery_source_marker": "translation_format_retry_1612"}


class Bucket:
    def __init__(self):
        self.objects = {}

    async def put(self, key, raw, **kwargs):
        self.objects[key] = raw

    async def get(self, key):
        raw = self.objects.get(key)
        if raw is None:
            return None

        async def buffer():
            return raw

        return SimpleNamespace(size=len(raw), arrayBuffer=buffer)


class Model:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def complete(self, instruction, payload):
        data = json.loads(payload)
        self.calls.append(tuple(data))
        if len(self.calls) == 2 and self.error:
            raise self.error
        return json.dumps({k: v.replace("Receita", "Inntekt") for k, v in data.items()})


@pytest.mark.parametrize("tamper", [False, True])
def test_retry_after_second_batch_timeout_reuses_only_valid_fragments(tamper):
    async def run():
        bucket = Bucket()
        identity = _checkpoint_identity("a" * 64, SOURCE, "fake-model")
        chunks = [("chunk-0013", SOURCE)]
        first = Model(WorkersAIError("timeout"))
        with pytest.raises(WorkersAIError):
            await _translate_document_parts(bucket, identity, chunks, first, dict(TRACE))
        assert len(first.calls) == 2
        assert len(bucket.objects) == 1
        key, raw = next(iter(bucket.objects.items()))
        assert key.startswith("private/bemobi/translation-checkpoints/")
        assert not is_safe_translated_key(key)
        assert "numeric_progress_policy" in json.loads(raw)["identity"]
        if tamper:
            obj = json.loads(raw)
            obj["fragments"]["segment_0"] = "Inntekt 999"
            obj["fragments_sha256"] = hashlib.sha256(_numeric_progress_bytes(obj["fragments"])).hexdigest()
            bucket.objects[key] = json.dumps(obj).encode()
        second = Model()
        actual = await _translate_document_parts(bucket, identity, chunks, second, dict(TRACE))
        assert second.calls == (first.calls if tamper else first.calls[1:])
        assert actual == SOURCE.replace("Receita", "Inntekt")
        assert numeric_occurrences_match(SOURCE, actual)
        assert len(financial_row_signature(SOURCE)) > 1
        assert financial_row_signature(SOURCE) == financial_row_signature(actual)

    asyncio.run(run())


@pytest.mark.parametrize(("doc", "part", "marker", "category"), [
    (296, "chunk-0013", "translation_format_retry_1612", "timeout"),
    (253, "chunk-0014", "translation_format_retry_1612", "timeout"),
    (253, "chunk-0013", "other", "timeout"),
    (253, "chunk-0013", "translation_format_retry_1612", "quota"),
])
def test_other_documents_chunks_and_external_failures_do_not_write_progress(doc, part, marker, category):
    async def run():
        bucket = Bucket()
        identity = _checkpoint_identity("a" * 64, SOURCE, "fake-model")
        model = Model(WorkersAIError(category))
        with pytest.raises(WorkersAIError) as error:
            await _translate_document_parts(
                bucket, identity, [(part, SOURCE)], model,
                {"document_id": doc, "recovery_source_marker": marker},
            )
        assert error.value.category == category and not bucket.objects

    asyncio.run(run())


def test_exact_253_probe_saves_checkpoint_but_never_requeues():
    import hashlib
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock, patch

    from bemobi_253_progress_probe import CONTINUATION, TRIAL, run_253_progress_probe, safe_progress_result
    from bemobi_document_translation import (
        DEFAULT_WORKERS_AI_MODEL, TRANSLATION_ATTEMPT_POLICY, WorkersAIProvider,
        _part_identity, _read_translation_checkpoint, _write_translation_checkpoint,
    )
    from test_bemobi_translation_recovery_policy import Repository

    async def run():
        repo, bucket = Repository(), Bucket()
        stamp = "2026-12-20T08:02:55.591Z"
        error = "translation:WorkersAIError: ai_category=timeout; ai_code=0; ai_http=0"
        repo.add(253, processed=stamp, error=error)
        raw = b"synthetic verified original"
        digest = hashlib.sha256(raw).hexdigest()
        chunks = [(f"chunk-{i:04d}", SOURCE if i == 13 else f"Receita {100 + i}") for i in range(1, 63)]
        chars = len("\n\n".join(part for _, part in chunks))
        chunks[-1] = (chunks[-1][0], chunks[-1][1] + "A" * (197529 - chars))
        document = "\n\n".join(part for _, part in chunks)
        url = ("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1"
               "&descTipo=IPE&numProtocolo=1444927&numSequencia=987654&numVersao=1")
        marker = {"verified_pdf_sha256": digest, "queued_at": "2026-12-17T09:00:00.000Z"}
        meta = {"is_latest_version": True, "translation_attempt_policy": TRANSLATION_ATTEMPT_POLICY,
                "translation_format_retry_1612": marker, "hash_scope": "CVM_IPE_METADATA_ROW",
                "translation_timeout_resume_253": dict(marker, verified_prefix_parts=12,
                    previous_processed_at="2026-12-17T17:03:09.909Z")}
        repo.db.execute("UPDATE source_documents SET published_at='2025-11-13', metadata_json=?, url=?, content_sha256=?",
                        (json.dumps(meta), url, "f" * 64))
        before = tuple(repo.db.execute("SELECT * FROM source_documents").fetchone())
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        identity = _checkpoint_identity(digest, document, provider.model)
        async def probe(now=datetime(2026, 12, 20, tzinfo=UTC)):
            return await run_253_progress_probe(repo, bucket, provider, now=now)
        with patch("bemobi_253_progress_probe.read_translation_mirror", new=AsyncMock(return_value=raw)) as read, \
             patch("bemobi_253_progress_probe.extract_pdf_text", return_value=document), \
             patch("bemobi_253_progress_probe.stable_chunks", return_value=chunks):
            stopped = Model(WorkersAIError("timeout"))
            with patch.object(WorkersAIProvider, "complete", new=stopped.complete):
                assert await probe(datetime(2026, 12, 24, tzinfo=UTC)) is None
                read.assert_not_awaited()
                assert await probe() is None  # an unverified prefix cannot reach the model
                assert not stopped.calls
                for part, text in chunks[:12]:
                    await _write_translation_checkpoint(
                        bucket, _part_identity(identity, part, text), text.replace("Receita", "Inntekt")
                    )
                repo.add(252, status="PENDING", attempts=2)
                assert await probe() is None
                assert not stopped.calls
                repo.db.execute("DELETE FROM source_documents WHERE id=252")
                assert (await probe())["status"] == "partial_saved"
                assert len(stopped.calls) == 2
                checkpoint = _part_identity(identity, *chunks[12])
                assert await _read_translation_checkpoint(bucket, checkpoint, SOURCE) is None
            resumed = Model()
            with patch.object(WorkersAIProvider, "complete", new=resumed.complete):
                assert (await probe())["status"] == "part_verified"
                assert resumed.calls == stopped.calls[1:]
                assert await probe() is None
        result = await _read_translation_checkpoint(bucket, checkpoint, SOURCE)
        assert result == SOURCE.replace("Receita", "Inntekt")
        assert financial_row_signature(result) == financial_row_signature(SOURCE)
        assert before == tuple(repo.db.execute("SELECT * FROM source_documents").fetchone())
        assert {row[0] for row in repo.db.execute("SELECT key FROM runtime_state")} == {TRIAL, CONTINUATION}
        assert safe_progress_result({"status": "part_verified", "calls": 1, "raw": "PRIVATE"}) == {
            "status": "part_verified", "calls": 1,
        }

    asyncio.run(run())
