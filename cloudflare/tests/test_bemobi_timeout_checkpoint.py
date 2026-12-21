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


@pytest.mark.parametrize("scenario", ["continuation", "microbatch", "standard_deadline"])
def test_exact_253_probe_saves_checkpoint_but_never_requeues(scenario):
    microbatch = scenario != "continuation"
    standard = scenario == "standard_deadline"
    import hashlib
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock, patch

    from bemobi_253_progress_probe import (
        CONTINUATION, MICROBATCH, STANDARD_DEADLINE, TRIAL, _BoundedProvider,
        run_253_progress_probe, safe_progress_result,
    )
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
            resumed = Model(WorkersAIError("timeout")) if microbatch else Model()
            if microbatch:
                resumed.calls.append(())  # first model call of the continuation times out
            with patch.object(WorkersAIProvider, "complete", new=resumed.complete):
                result = await probe()
                if microbatch:
                    assert result["status"] == "timeout" and result["calls"] == 1
                    assert await _read_translation_checkpoint(bucket, checkpoint, SOURCE) is None
                else:
                    assert result["status"] == "part_verified"
                    assert resumed.calls == stopped.calls[1:]
                    assert await probe() is None
            if standard:
                async def local_deadline(self, prompt, payload):
                    self.calls = 1
                    self.limit = "local_deadline"
                    raise TimeoutError

                with patch.object(_BoundedProvider, "complete", new=local_deadline):
                    assert (await probe())["limit"] == "local_deadline"
                single = Model()

                async def complete(self, prompt, payload):
                    assert self.max_output_tokens == 512
                    return await single.complete(prompt, payload)

                with patch.object(WorkersAIProvider, "complete", new=complete):
                    assert (await probe())["status"] == "partial_saved"
                    assert len(single.calls) == 1 and len(single.calls[0]) == 4
                    assert single.calls[0] == stopped.calls[1][:4]
                    assert await probe() is None
            elif microbatch:
                small = Model()
                with patch.object(WorkersAIProvider, "complete", new=small.complete):
                    repo.add(252, status="PENDING", attempts=2)
                    assert await probe() is None and not small.calls
                    repo.db.execute("DELETE FROM source_documents WHERE id=252")
                    assert (await probe())["status"] == "part_verified"
                    assert len(small.calls) == 4 and all(len(batch) == 4 for batch in small.calls)
                    assert tuple(key for batch in small.calls for key in batch) == stopped.calls[1]
                    assert await probe() is None
        result = await _read_translation_checkpoint(bucket, checkpoint, SOURCE)
        if standard:
            assert result is None
        else:
            assert result == SOURCE.replace("Receita", "Inntekt")
            assert financial_row_signature(result) == financial_row_signature(SOURCE)
        assert before == tuple(repo.db.execute("SELECT * FROM source_documents").fetchone())
        expected = {TRIAL, CONTINUATION}
        if microbatch:
            expected.add(MICROBATCH)
        if standard:
            expected.add(STANDARD_DEADLINE)
        assert {row[0] for row in repo.db.execute("SELECT key FROM runtime_state")} == expected
        assert safe_progress_result({"status": "part_verified", "calls": 1, "raw": "PRIVATE"}) == {
            "status": "part_verified", "calls": 1,
        }

    asyncio.run(run())


def test_scoped_small_batches_checkpoint_before_later_timeout():
    from bemobi_document_translation import translate_text_only_chunk

    class SizeSensitiveModel(Model):
        async def complete(self, instruction, payload):
            data = json.loads(payload)
            assert len(data) <= 4
            return await super().complete(instruction, payload)

    async def run():
        checkpoint = None

        async def save(fragments):
            nonlocal checkpoint
            checkpoint = dict(fragments)

        first = SizeSensitiveModel(WorkersAIError("timeout"))
        with pytest.raises(WorkersAIError):
            await translate_text_only_chunk(
                first, "chunk-0013", SOURCE, {},
                numeric_batch_fields=4, save_timeout_progress=save,
            )
        assert checkpoint is not None and len(checkpoint) == 4
        before = checkpoint.copy()
        second = SizeSensitiveModel(WorkersAIError("timeout"))
        second.calls.append(())  # first call of the resumed run times out
        with pytest.raises(WorkersAIError):
            await translate_text_only_chunk(
                second, "chunk-0013", SOURCE, {}, resumed_fragments=checkpoint,
                numeric_batch_fields=4, save_timeout_progress=save,
            )
        assert checkpoint == before and not (set(second.calls[-1]) & set(before))
        final = SizeSensitiveModel()
        result = await translate_text_only_chunk(
            final, "chunk-0013", SOURCE, {}, resumed_fragments=checkpoint,
            numeric_batch_fields=4, save_timeout_progress=save,
        )
        assert result == SOURCE.replace("Receita", "Inntekt")
        assert numeric_occurrences_match(SOURCE, result)
        assert financial_row_signature(SOURCE) == financial_row_signature(result)
        assert not set(before).intersection(key for batch in final.calls for key in batch)

    asyncio.run(run())


def test_small_batches_save_partial_response_before_attempt_budget_is_hit():
    from bemobi_253_progress_probe import _BoundedProvider
    from bemobi_document_translation import translate_text_only_chunk

    class PartialModel(Model):
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                self.calls.append(())
                return payload.replace("Receita", "Inntekt")
            values = json.loads(await super().complete(instruction, payload))
            if len(self.calls) == 2:
                return json.dumps(dict(list(values.items())[:-1]))
            return json.dumps(values)

    async def run():
        checkpoints = []

        async def save(fragments):
            checkpoints.append(dict(fragments))

        model = PartialModel()
        bounded = _BoundedProvider(model)
        with pytest.raises(WorkersAIError) as error:
            await translate_text_only_chunk(
                bounded, "chunk-0013", SOURCE, {}, numeric_batch_fields=4,
                save_timeout_progress=save,
            )
        assert error.value.category == "timeout"
        assert bounded.calls == len(model.calls) == 4
        assert [len(saved) for saved in checkpoints] == [4, 7, 8, 12]

        corrupted = dict(checkpoints[-1], segment_0="Inntekt 999")
        clean_model = Model()
        from bemobi_document_translation import NumericOccurrenceError
        with pytest.raises(NumericOccurrenceError):
            await translate_text_only_chunk(
                clean_model, "chunk-0013", SOURCE, {}, resumed_fragments=corrupted,
                numeric_batch_fields=4, save_timeout_progress=save,
            )
        assert not clean_model.calls
        result = await translate_text_only_chunk(
            clean_model, "chunk-0013", SOURCE, {}, resumed_fragments=checkpoints[-1],
            numeric_batch_fields=4, save_timeout_progress=save,
        )
        assert result == SOURCE.replace("Receita", "Inntekt")
        assert numeric_occurrences_match(SOURCE, result)
        assert financial_row_signature(SOURCE) == financial_row_signature(result)

    asyncio.run(run())


@pytest.mark.parametrize("doc", [252, 253, 296])
def test_fragment_resume_preserves_source_after_timeout(doc):
    class Punctuation(Model):
        async def complete(self, instruction, payload):
            result = json.loads(await super().complete(instruction, payload))
            return json.dumps({key: text + "." for key, text in result.items()})

    async def run():
        trace = {"document_id": doc, "recovery_source_marker": "translation_fragment_resume_983"}
        bucket = Bucket()
        identity = _checkpoint_identity("a" * 64, SOURCE, "fake-model")
        chunks = [("chunk-0013", SOURCE)]
        first = Punctuation(WorkersAIError("timeout"))
        assert await _translate_document_parts(bucket, identity, chunks, first, trace) is None
        assert len(first.calls[0]) == (4 if doc == 253 else 8 if doc == 296 else 12)
        second = Punctuation()
        result = await _translate_document_parts(bucket, identity, chunks, second, trace)
        assert result == SOURCE.replace("Receita", "Inntekt")
        assert first.calls[1] == second.calls[0]
        assert all(set(first.calls[0]).isdisjoint(batch) for batch in second.calls)

    asyncio.run(run())


def test_fragment_time_budget_yields_only_with_readable_progress(monkeypatch):
    async def run():
        trace = {"document_id": 296, "recovery_source_marker": "translation_fragment_resume_983"}
        bucket = Bucket()
        identity = _checkpoint_identity("a" * 64, SOURCE, "fake-model")
        chunks = [("chunk-0003", SOURCE)]
        clock = iter([0, 101])
        monkeypatch.setattr("bemobi_document_translation.monotonic", lambda: next(clock))
        first = Model()
        assert await _translate_document_parts(bucket, identity, chunks, first, trace) is None
        assert len(first.calls) == 1
        monkeypatch.setattr("bemobi_document_translation.monotonic", lambda: 0)
        second = Model()
        result = await _translate_document_parts(bucket, identity, chunks, second, trace)
        assert result == SOURCE.replace("Receita", "Inntekt")
        assert all(set(first.calls[0]).isdisjoint(batch) for batch in second.calls)

    asyncio.run(run())


def test_fragment_batch_restores_only_source_wrappers():
    class Wrapper(Model):
        async def complete(self, instruction, payload):
            result = json.loads(await super().complete(instruction, payload))
            return json.dumps({key: "«" + text + "»." for key, text in result.items()})

    trace = {"document_id": 253, "recovery_source_marker": "translation_fragment_resume_983"}
    identity = _checkpoint_identity("a"*64, SOURCE, "fake-model")
    model = Wrapper()
    result = asyncio.run(_translate_document_parts(Bucket(), identity, [("chunk-0019", SOURCE)], model, trace))
    assert len(model.calls[0]) == 8
    assert result == SOURCE.replace("Receita", "Inntekt")


def test_large_report_yields_after_two_new_parts():
    async def run():
        trace = {"document_id": 296, "recovery_source_marker": "translation_fragment_resume_983"}
        chunks = [(f"chunk-{i:04d}", f"Receita {i}") for i in range(1, 4)]
        identity = _checkpoint_identity("a"*64, SOURCE, "fake-model")
        bucket, model = Bucket(), Model()
        assert await _translate_document_parts(bucket, identity, chunks, model, trace) is None
        assert trace["parts_saved"] == 2
        result = await _translate_document_parts(bucket, identity, chunks, model, trace)
        assert trace["parts_reused"] == 2
        assert result == "Inntekt 1\n\nInntekt 2\n\nInntekt 3"

    asyncio.run(run())
