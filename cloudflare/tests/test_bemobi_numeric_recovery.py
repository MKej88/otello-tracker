from __future__ import annotations

import asyncio
import json
import re

import pytest

from bemobi_document_translation import (
    _VALUE_RE, numeric_occurrences_match, translate_verified_chunk,
)
from bemobi_financial_rows import financial_row_signature
from bemobi_numeric_recovery import MAX_CALLS, recover_numeric_text


def recover(provider, text, trace):
    return asyncio.run(recover_numeric_text(provider, text, value_pattern=_VALUE_RE,
                       row_signature=financial_row_signature, trace=trace))


def test_copies_repeated_values_signed_cells_and_row_layout():
    text = "Receita  -100  100\nCustos  100  (100)\nMargem  12,5 %\nReceita  100  100"

    class Provider:
        async def complete(self, instruction, payload):
            values = json.loads(payload)
            assert all(not re.search(r"\d", value) for value in values.values())
            assert list(values.values()).count("Receita") == 1
            return json.dumps({k: {"Receita": "Inntekt", "Custos": "Kostnader",
                                  "Margem": "Margin"}[v] for k, v in values.items()})

    result = recover(Provider(), text, {})
    assert result == text.replace("Receita", "Inntekt").replace("Custos", "Kostnader").replace("Margem", "Margin")
    assert financial_row_signature(result) == financial_row_signature(text)
    assert numeric_occurrences_match(text, result)


def test_rejected_batch_is_split_and_bounded():
    text = "\n".join(f"Receita {chr(65+i)} 100" for i in range(12))

    class Provider:
        calls = 0

        async def complete(self, instruction, payload):
            self.calls += 1
            values = json.loads(payload)
            if len(values) > 6:
                return "{}"
            return json.dumps({k: v.replace("Receita", "Inntekt") for k, v in values.items()})

    provider = Provider()
    trace = {}
    assert recover(provider, text, trace) == text.replace("Receita", "Inntekt")
    assert provider.calls == trace["numeric_recovery_calls"] == 3


@pytest.mark.parametrize("bad", ["Inntekt 999", "Inntekt\nNy", "-Inntekt", "ZXQVALUEAAAAQXZ", ""])
def test_invalid_fragment_never_publishes(bad):
    class Provider:
        calls = 0

        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return bad
            return json.dumps({key: bad for key in json.loads(payload)})

    provider = Provider()
    assert recover(provider, "Receita 100\nCustos 100", {}) is None
    assert provider.calls <= MAX_CALLS


def test_occurrence_check_rejects_lost_duplicates_and_invented_numbers():
    assert not numeric_occurrences_match("100 100 200", "100 200")
    assert not numeric_occurrences_match("100 200", "100 200 999")
    assert numeric_occurrences_match("100 200", "200 100")


def test_root_recovers_when_model_loses_duplicate_value():
    class Provider:
        async def complete(self, instruction, payload):
            if payload.startswith("{"):
                return json.dumps({k: v.replace("Receita", "Inntekt")
                                   for k, v in json.loads(payload).items()})
            return "Inntekt 100"

    trace = {}
    result = asyncio.run(translate_verified_chunk(Provider(), "chunk-0001",
                                                "Receita 100 e 100", trace))
    assert result == "Inntekt 100 e 100"
    assert trace["numeric_recovery_successes"] == 1


def test_table_recovery_restores_rows_when_ordinary_translation_fails():
    text = "Receita  100  200\nCustos  -300  400"

    class Provider:
        async def complete(self, instruction, payload):
            if "fragmentene" in instruction:
                return json.dumps({k: v.replace("Receita", "Inntekt").replace("Custos", "Kostnader")
                                   for k, v in json.loads(payload).items()})
            if payload.startswith("{"):
                return "{}"
            return "Inntekt 100 200 -300 400"

    result = asyncio.run(translate_verified_chunk(Provider(), "chunk-0001", text, {}))
    assert result == "Inntekt  100  200\nKostnader  -300  400"


def test_dense_table_without_structured_plan_still_requires_signed_row_layout():
    text = "\n".join("Receita  100  200" for _ in range(65))

    class Provider:
        async def complete(self, instruction, payload):
            if payload.startswith("{"):
                return json.dumps({k: "Inntekt" for k in json.loads(payload)})
            if "ZXQVALUE" in payload:
                return payload.replace("Receita", "Inntekt")
            return payload.replace("Receita", "Inntekt").replace("\n", " ")

    result = asyncio.run(translate_verified_chunk(Provider(), "chunk-0001", text, {}))
    assert financial_row_signature(result) == financial_row_signature(text)


def test_dense_unique_fragments_and_strict_single_field_fallback():
    text = "\n".join("Receita " + chr(65+i//26) + chr(65+i%26) + " 100" for i in range(110))

    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return payload.replace("Receita", "Inntekt")
            values=json.loads(payload)
            return json.dumps({key:("Inntekt 999" if value=="Receita AA"
                                    else value.replace("Receita","Inntekt")) for key,value in values.items()})
    trace={}
    result=recover(Provider(),text,trace)
    assert result==text.replace("Receita","Inntekt")
    assert trace["numeric_recovery_calls"]<=MAX_CALLS
    assert numeric_occurrences_match(text,result)


def test_non_decimal_unicode_digits_are_copied_without_sending_to_model():
    text = "Receita² margem 12,5 %\nCustos₁ 100  200\nNota³ 100"

    class Provider:
        async def complete(self, instruction, payload):
            values = json.loads(payload)
            assert all(not any(ch.isdigit() for ch in value) for value in values.values())
            return json.dumps({key: value.replace("Receita", "Inntekt")
                               .replace("Custos", "Kostnader").replace("Nota", "Merknad")
                               .replace("margem", "margin")
                               for key, value in values.items()})

    trace = {}
    result = recover(Provider(), text, trace)
    assert result == "Inntekt² margin 12,5 %\nKostnader₁ 100  200\nMerknad³ 100"
    assert numeric_occurrences_match(text, result)
    assert financial_row_signature(text) == financial_row_signature(result)
    assert "numeric_recovery_rejection" not in trace


def test_model_cannot_add_non_decimal_unicode_digits():
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return "Inntekt²"
            return json.dumps({key: "Inntekt²" for key in json.loads(payload)})

    assert recover(Provider(), "Receita 100", {}) is None


def test_dense_fragment_capacity_preserves_all_values():
    from bemobi_numeric_recovery import MAX_UNIQUE_FRAGMENTS

    # Distinct alphabetic labels, no generated digits in the fragments.
    text = "\n".join(chr(65+i//26) + chr(65+i%26) + " 100" for i in range(300))

    class Provider:
        async def complete(self, instruction, payload):
            return payload

    trace = {}
    assert 256 < 300 <= MAX_UNIQUE_FRAGMENTS
    assert recover(Provider(), text, trace) == text
    assert trace["numeric_recovery_calls"] <= MAX_CALLS


def test_single_field_strict_json_retry():
    class Provider:
        calls = 0

        async def complete(self, instruction, payload):
            self.calls += 1
            if self.calls == 1:
                return "{}"
            if self.calls == 2:
                return '"Inntekt"'
            return json.dumps({key: "Inntekt" for key in json.loads(payload)})

    provider = Provider()
    trace = {}
    assert recover(provider, "Receita 100", trace) == "Inntekt 100"
    assert provider.calls == trace["numeric_recovery_calls"] == 3


def test_single_field_json_retry_still_rejects_invalid_content():
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return '"Inntekt"'
            return json.dumps({key: "Inntekt 999" for key in json.loads(payload)})

    trace = {}
    assert recover(Provider(), "Receita 100", trace) is None
    assert trace["numeric_recovery_calls"] <= MAX_CALLS


def test_missing_batch_fields_reuse_only_valid_requested_fields():
    text = "Receita 100\nCustos 200\nMargem 300"
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            if self.calls == 1:
                values = json.loads(payload)
                return json.dumps({key: value.replace("Receita", "Inntekt").replace("Custos", "Kostnader")
                                   for key, value in values.items() if value != "Margem"})
            assert payload == "Margem"
            return "Margin"
    provider = Provider()
    trace = {}
    assert recover(provider, text, trace) == "Inntekt 100\nKostnader 200\nMargin 300"
    assert provider.calls == 2 and trace["numeric_recovery_partial_fields"] == 2
    assert "numeric_recovery_batch_detail" not in trace


def test_unknown_keys_invalidate_entire_batch():
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            values = json.loads(payload)
            if self.calls == 1:
                return json.dumps({**{key: "Feil" for key in values}, "extra": "Feil"})
            return payload
    trace = {}
    assert recover(Provider(), "Receita 100\nCustos 200", trace) == "Receita 100\nCustos 200"
    assert trace.get("numeric_recovery_partial_fields", 0) == 0


def test_numeric_failure_reports_safe_reason_and_root_chunk():
    class Provider:
        async def complete(self, instruction, payload):
            if payload.startswith("{"):
                return json.dumps({key: "Inntekt 999" for key in json.loads(payload)})
            return "Inntekt 999"
    trace = {}
    with pytest.raises(ValueError):
        asyncio.run(translate_verified_chunk(Provider(), "chunk-0007", "Receita 100", trace))
    assert trace["numeric_recovery_failed_chunk"] == "chunk-0007"
    assert trace["numeric_recovery_rejection"] == "invalid_batch"
    assert trace["numeric_recovery_batch_detail"] == "fragment_digit"
    assert trace["numeric_recovery_batch_phase"] == "single_json"
    assert "999" not in str(trace)


@pytest.mark.parametrize("source,wrapped,expected", [
    ("Receita 100", '"Inntekt"', "Inntekt 100"),
    ("Receita: 100", "Inntekt:", "Inntekt: 100"),
    ("Receita. 100", "Inntekt.", "Inntekt. 100"),
    ("Receita 100", "Inntekte\u0301", "Inntekté 100"),
])
def test_single_json_edge_recovery_is_bounded_and_preserves_original(source, wrapped, expected):
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return wrapped
            return json.dumps({k: wrapped for k in json.loads(payload)})
    provider = Provider()
    trace = {}
    assert recover(provider, source, trace) == expected
    assert provider.calls == 3
    assert trace["numeric_recovery_edge_recovered"] == 1
    assert numeric_occurrences_match(source, expected)
    assert financial_row_signature(source) == financial_row_signature(expected)


@pytest.mark.parametrize("source,wrapped", [
    ("Receita: 100\nReceita 200", "Inntekt:"),
    ("Receita 100", "-Inntekt"),
    ("Receita 100", "(Inntekt)"),
    ("Receita 100", '"Inntekt 999"'),
    ("Receita 100", '"Inntekt\\nNy"'),
    ("Receita 100", '"Inntekt\nNy"'),
    ("Receita 100", '"Inntekt\\rNy"'),
    ("Receita 100", '"Inntekt\\vNy"'),
    ("Receita 100", '"Inntekt\\fNy"'),
    ("Receita 100", '"ZXQVALUEAAAAQXZ"'),
    ("Receita 100", '""Inntekt""'),
])
def test_single_json_edge_recovery_rejects_nonredundant_or_unsafe_content(source, wrapped):
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return wrapped
            return json.dumps({k: wrapped for k in json.loads(payload)})
    trace = {}
    assert recover(Provider(), source, trace) is None
    assert trace.get("numeric_recovery_edge_recovered", 0) == 0
    assert trace["numeric_recovery_calls"] <= MAX_CALLS


@pytest.mark.parametrize("bad", ["Inntekt\\nNy", "Inntekt\\rNy", "Inntekt\nNy"])
def test_unwrapped_line_break_representation_is_rejected(bad):
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return bad
            return json.dumps({key: bad for key in json.loads(payload)})
    trace = {}
    assert recover(Provider(), "Receita 100", trace) is None
    assert trace["numeric_recovery_batch_detail"] == "fragment_line_break"


def test_edge_probe_records_categories_not_response():
    from bemobi_1475_edge_probe import probe_block, safe_result
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return "-Inntekt"
            return json.dumps({key: "-Inntekt" for key in json.loads(payload)})
    result = asyncio.run(probe_block(Provider(), "Receita 100"))
    assert result == {
        "status": "rejected", "calls": 3,
        "numeric_edge_first_class": "punctuation", "numeric_edge_last_class": "letter",
        "numeric_recovery_batch_detail": "fragment_nonalpha_edge",
        "numeric_recovery_batch_phase": "single_json",
    }
    assert "Inntekt" not in str(result)
    assert safe_result({"status": "rejected", "numeric_edge_first_class": "private",
                        "calls": 999, "raw": "private"}) == {"status": "rejected"}


def test_edge_probe_acceptance_has_no_translation_text():
    from bemobi_1475_edge_probe import probe_block
    class Provider:
        async def complete(self, instruction, payload):
            return json.dumps({key: "Inntekt" for key in json.loads(payload)})
    assert asyncio.run(probe_block(Provider(), "Receita 100")) == {"status": "accepted", "calls": 1}


def test_edge_probe_requires_atomic_claim_and_exact_source(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import hashlib
    import bemobi_1475_edge_probe as module
    from bemobi_document_translation import WorkersAIProvider, DEFAULT_WORKERS_AI_MODEL

    async def scenario():
        raw = b"verified"
        digest = hashlib.sha256(raw).hexdigest()
        metadata = {"translation_edge_retry_1475": {"verified_pdf_sha256": digest,
                    "queued_at": "2026-12-12T14:30:00.000Z"}}
        row = {"url": "official", "metadata_json": json.dumps(metadata)}
        source = "a" * 75519
        chunks = [("chunk-0002", "Receita 100")] + [(f"other-{i}", "x") for i in range(23)]
        monkeypatch.setattr(module, "read_translation_mirror", AsyncMock(return_value=raw))
        monkeypatch.setattr(module, "extract_pdf_text", lambda value: source)
        monkeypatch.setattr(module, "stable_chunks", lambda value: chunks)
        mocked_probe = AsyncMock(return_value={"status": "accepted", "calls": 1})
        monkeypatch.setattr(module, "probe_block", mocked_probe)
        repo = SimpleNamespace(all=AsyncMock(return_value=[row]), run=AsyncMock(
            return_value=SimpleNamespace(meta=SimpleNamespace(changes=0))))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 12, tzinfo=timezone.utc)
        assert await module.run_edge_probe(repo, None, provider, now=now) is None
        mocked_probe.assert_not_called()
        repo.run.return_value = SimpleNamespace(meta=SimpleNamespace(changes=1))
        assert await module.run_edge_probe(repo, None, provider, now=now) == {"status": "accepted", "calls": 1}
        mocked_probe.assert_awaited_once_with(provider, "Receita 100")
        assert repo.run.await_args.args[0] == module.SAVE
        assert "Receita" not in str(repo.run.await_args.args)
        repo.all.return_value = []
        assert await module.run_edge_probe(repo, None, provider, now=now) is None
        assert mocked_probe.await_count == 1
        repo.all.return_value = [row]
        monkeypatch.setattr(module, "read_translation_mirror", AsyncMock(return_value=b"wrong"))
        assert await module.run_edge_probe(repo, None, provider, now=now) is None
        assert await module.run_edge_probe(repo, None, provider,
                                          now=datetime(2026,12,23,tzinfo=timezone.utc)) is None
        assert mocked_probe.await_count == 1

    asyncio.run(scenario())


def test_trailing_punctuation_gets_one_validated_format_retry():
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return "Inntekt."
            assert all(v == "Receita" for v in json.loads(payload).values())
            if self.calls == 4:
                assert "Siste tegn INNE" in instruction
            return json.dumps({k: "Inntekt" if self.calls == 4 else "Inntekt."
                               for k in json.loads(payload)})
    provider = Provider()
    trace = {}
    assert recover(provider, "Receita 100", trace) == "Inntekt 100"
    assert provider.calls == trace["numeric_recovery_calls"] == 4
    assert "numeric_recovery_rejection" not in trace


@pytest.mark.parametrize("bad", ["Inntekt:", "Inntekt..", "Inntekt?", "Inntekt!", "Inntekt 999", "-Inntekt", "Inntekt\\nNy", "ZXQVALUEAAAAQXZ"])
def test_format_retry_never_accepts_invalid_result(bad):
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return "Inntekt."
            return json.dumps({k: bad if self.calls == 4 else "Inntekt."
                               for k in json.loads(payload)})
    provider = Provider()
    trace = {}
    assert recover(provider, "Receita 100", trace) is None
    assert provider.calls == (5 if bad in {"Inntekt:", "Inntekt..", "Inntekt?", "Inntekt!"} else 4)
    assert trace["numeric_recovery_calls"] <= MAX_CALLS


def test_batch_reuses_strictly_validated_redundant_edges_without_extra_calls():
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            assert "Dette er fragmenter" in instruction
            translations = {"Receita": "Inntekt:", "Custos": '"Kostnader"',
                            "Margem": "Margin"}
            return json.dumps({key: translations[value] for key, value in json.loads(payload).items()})
    provider = Provider()
    trace = {}
    source = "Receita: 100\nCustos 200\nMargem 300"
    expected = "Inntekt: 100\nKostnader 200\nMargin 300"
    assert recover(provider, source, trace) == expected
    assert provider.calls == 1
    assert trace["numeric_recovery_edge_recovered"] == 2
    assert numeric_occurrences_match(source, expected)
    assert financial_row_signature(source) == financial_row_signature(expected)


@pytest.mark.parametrize("bad", ["Inntekt:", "-Inntekt", "Inntekt 999", "Inntekt\\nNy",
                                 '"Inntekt 999"', "ZXQVALUEAAAAQXZ"])
def test_multifield_recovery_does_not_accept_unsafe_edges_or_values(bad):
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return bad
            return json.dumps({key: bad if value == "Receita" else "Kostnader"
                               for key, value in json.loads(payload).items()})
    trace = {}
    assert recover(Provider(), "Receita 100\nCustos 200", trace) is None
    assert trace.get("numeric_recovery_edge_recovered", 0) == 0
    assert trace["numeric_recovery_calls"] <= MAX_CALLS


def test_budget_probe_uses_exact_new_failure_and_only_block_twelve(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import hashlib
    import bemobi_1475_edge_probe as module
    from bemobi_document_translation import WorkersAIProvider, DEFAULT_WORKERS_AI_MODEL

    async def scenario():
        raw = b"verified"
        digest = hashlib.sha256(raw).hexdigest()
        metadata = {"translation_format_retry_1475": {"verified_pdf_sha256": digest,
                    "queued_at": "2026-12-12T20:00:43.000Z"}}
        row = {"url": "official", "metadata_json": json.dumps(metadata)}
        chunks = [("chunk-0012", "Receita 100")] + [(f"other-{i}", "x") for i in range(23)]
        monkeypatch.setattr(module, "read_translation_mirror", AsyncMock(return_value=raw))
        monkeypatch.setattr(module, "extract_pdf_text", lambda value: "a" * 75519)
        monkeypatch.setattr(module, "stable_chunks", lambda value: chunks)
        mocked_probe = AsyncMock(return_value={"status": "accepted", "calls": 1})
        monkeypatch.setattr(module, "probe_block", mocked_probe)
        repo = SimpleNamespace(all=AsyncMock(return_value=[row]), run=AsyncMock(
            return_value=SimpleNamespace(meta=SimpleNamespace(changes=1))))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 13, tzinfo=timezone.utc)
        assert "2026-12-12T22:02:47.151Z" in module.BUDGET_SELECT
        assert "json_extract(value,'$.status')='accepted'" in module.BUDGET_SELECT
        assert "numeric_edge_first_class" not in module.BUDGET_SELECT
        assert await module.run_budget_probe(repo, None, provider, now=now) == {"status": "accepted", "calls": 1}
        repo.all.assert_awaited_once_with(module.BUDGET_SELECT, (module.BUDGET_KEY, module.KEY))
        mocked_probe.assert_awaited_once_with(provider, "Receita 100")
        assert repo.run.await_args.args[0] == module.SAVE
        assert "Receita" not in str(repo.run.await_args.args)
        repo.run.return_value = SimpleNamespace(meta=SimpleNamespace(changes=0))
        assert await module.run_budget_probe(repo, None, provider, now=now) is None
        assert mocked_probe.await_count == 1

    asyncio.run(scenario())


def test_text_only_primary_never_sends_source_numbers_to_provider():
    from bemobi_document_translation import translate_text_only_chunk

    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            fields = json.loads(payload)
            assert all(not any(ch.isnumeric() for ch in value) for value in fields.values())
            assert all("ZXQVALUE" not in value for value in fields.values())
            return json.dumps({key: value.replace("Receita", "Inntekt")
                               .replace("Custos", "Kostnader").replace("Nota", "Merknad")
                               for key, value in fields.items()})

    source = "Receita  -100  R$ 18,50\nCustos  (100)  12,5 %\nNota½ 09/09/2026"
    expected = source.replace("Receita", "Inntekt").replace("Custos", "Kostnader").replace("Nota", "Merknad")
    trace = {}
    provider = Provider()
    assert asyncio.run(translate_text_only_chunk(provider, "chunk-0001", source, trace)) == expected
    assert provider.calls == 1
    assert trace["numeric_recovery_successes"] == 1


@pytest.mark.parametrize("source", ["-100  12,5 %\n(100)  09/09/2026", "R$ 100", "BRL 200", "½"])
def test_text_only_primary_copies_number_only_content_without_ai(source):
    from bemobi_document_translation import translate_text_only_chunk

    class Provider:
        async def complete(self, instruction, payload):
            raise AssertionError("Tallblokken skal ikke sendes til AI")

    assert asyncio.run(translate_text_only_chunk(Provider(), "chunk-0001", source, {})) == source


def test_text_only_primary_handles_unicode_numbers_without_decimal_values():
    from bemobi_document_translation import translate_text_only_chunk

    class Provider:
        async def complete(self, instruction, payload):
            fields = json.loads(payload)
            assert all(not any(ch.isnumeric() for ch in value) for value in fields.values())
            return json.dumps({key: value.replace("Nota", "Merknad") for key, value in fields.items()})

    assert asyncio.run(translate_text_only_chunk(Provider(), "chunk-0001", "Nota½", {})) == "Merknad½"


def test_text_only_primary_fails_closed_without_sending_original_numbers():
    from bemobi_document_translation import translate_text_only_chunk, NumericOccurrenceError

    class Provider:
        async def complete(self, instruction, payload):
            if payload.startswith("{"):
                fields = json.loads(payload)
                assert all(not any(ch.isnumeric() for ch in value) for value in fields.values())
                return json.dumps({key: "Inntekt 999" for key in fields})
            assert not any(ch.isnumeric() for ch in payload)
            return "Inntekt 999"

    trace = {}
    with pytest.raises(NumericOccurrenceError):
        asyncio.run(translate_text_only_chunk(Provider(), "chunk-0001", "Receita 100", trace))
    assert trace["numeric_recovery_failed_chunk"] == "chunk-0001"


@pytest.mark.parametrize("last,source,expected", [
    ("Inntekt.", "Receita 100", "Inntekt 100"),
    ("Inntekt:", "Receita: 100", "Inntekt: 100"),
    ('"Inntekt"', "Receita 100", "Inntekt 100"),
    ("Inntekte\u0301", "Receita 100", "Inntekté 100"),
])
def test_final_format_retry_reuses_safe_normalization(last, source, expected):
    class Provider:
        calls = 0

        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return "Inntekt."
            return json.dumps({key: last if self.calls == 4 else "Inntekt."
                               for key in json.loads(payload)})
    provider = Provider()
    trace = {}
    assert recover(provider, source, trace) == expected
    assert provider.calls == 4
    assert trace["numeric_recovery_edge_recovered"] == 1
    assert numeric_occurrences_match(source, expected)
    assert financial_row_signature(source) == financial_row_signature(expected)


def test_final_format_retry_does_not_change_financial_row():
    class Provider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return "Inntekt."
            return json.dumps({key: "Inntekt." if fragment == "Receita" else fragment
                               for key, fragment in json.loads(payload).items()})

    source = "Receita  -100  R$ 18,50\nMargem  12,5 %\nReceita  (100)"
    expected = source.replace("Receita", "Inntekt")
    trace = {}
    assert recover(Provider(), source, trace) == expected
    assert numeric_occurrences_match(source, expected)
    assert financial_row_signature(source) == financial_row_signature(expected)


@pytest.mark.parametrize("framed,expected", [
    ("Inntekt QXZ", "Inntekt 100"),
    ("Inntekt: QXZ", None),
    ("Inntekt QXZ QXZ", None),
    ("Inntekt 999 QXZ", None),
    ("-Inntekt QXZ", None),
    ("Inntekt", None),
])
def test_persistent_punctuation_uses_strict_suffix_protocol(framed, expected):
    class Provider:
        calls = 0
        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return "Inntekt:"
            fields = json.loads(payload)
            assert all(value == "Receita" for value in fields.values())
            if self.calls == 5:
                assert "faste markøren QXZ" in instruction
            return json.dumps({key: framed if self.calls == 5 else "Inntekt:"
                               for key in fields})

    provider = Provider()
    trace = {}
    source = "Receita 100"
    result = recover(provider, source, trace)
    assert result == expected
    assert trace["numeric_frame_result"] == (
        "accepted" if expected is not None else
        "marker_rejected" if framed.count("QXZ") != 1 else "fragment_rejected"
    )
    if framed == "Inntekt: QXZ":
        assert trace["numeric_frame_last_class"] == "punctuation"
    assert provider.calls == 5
    assert trace["numeric_recovery_calls"] <= MAX_CALLS
    if expected is not None:
        assert numeric_occurrences_match(source, result)
        assert financial_row_signature(source) == financial_row_signature(result)
    else:
        assert trace.get("numeric_recovery_edge_recovered", 0) == 0


@pytest.mark.parametrize("first_suffix,second_suffix,accepted", [
    (":", ":", True),
    (" :", "\u00a0:", True),
    ("\t:", " :", True),
    (" :", "", False),
    (" :", " (:", False),
    (" :", " ;", False),
])
def test_framed_reply_can_only_remove_punctuation_already_present_in_every_slot(
        first_suffix, second_suffix, accepted):
    from bemobi_document_translation import (
        NumericOccurrenceError,
        translate_text_only_chunk,
    )

    class Provider:
        calls = 0

        async def complete(self, instruction, payload):
            self.calls += 1
            if not payload.startswith("{"):
                return "Inntekt;"
            fields = json.loads(payload)
            assert list(fields.values()) == ["Receita"]
            if self.calls == 5:
                assert "faste markøren QXZ" in instruction
                return json.dumps({key: "Inntekt: QXZ" for key in fields})
            return json.dumps({key: "Inntekt;" for key in fields})

    source = f"Receita{first_suffix}  -100  18,50\nReceita{second_suffix}  (100)  25,00"
    provider = Provider()
    trace = {}
    if accepted:
        actual = asyncio.run(translate_text_only_chunk(provider, "chunk-0030", source, trace))
        assert actual == source.replace("Receita", "Inntekt")
        assert numeric_occurrences_match(source, actual)
        assert financial_row_signature(source) == financial_row_signature(actual)
        assert trace["numeric_frame_result"] == "accepted"
        assert trace["numeric_recovery_edge_recovered"] == 1
    else:
        with pytest.raises(NumericOccurrenceError):
            asyncio.run(translate_text_only_chunk(provider, "chunk-0030", source, trace))
        assert trace["numeric_frame_result"] == "fragment_rejected"
        assert trace["numeric_recovery_failed_chunk"] == "chunk-0030"
    assert provider.calls == 5


@pytest.mark.parametrize("costs,other,period", [
    ("Custos dos serviços prestados e\nmercadorias revendidas",
     "Outras receitas (despesas) operacionais,\nlíquidas", "exercício"),
    ("Custos dos serviços prestados e mercadorias\nrevendidas",
     "Outras receitas (despesas) operacionais, líquidas", "período"),
])
def test_income_statement_labels_do_not_require_generated_punctuation(costs, other, period):
    # The two line layouts occur in annual and quarterly CVM statements.
    text = f"""Receita líquida 22  120  100
{costs} 23  (60)  (45)
Lucro bruto  60  55
Despesas gerais e administrativas 24  (10)  (5)
Resultado de equivalência patrimonial 12  8  8
{other}  4  3
Lucro operacional  62  61
Receitas financeiras 25  5  5
Despesas financeiras 25  (7)  (6)
Lucro antes do imposto de renda e da
contribuição social  60  60
Imposto de renda e contribuição social 27  (10)  (10)
Lucro líquido do {period}  50  50
Atribuível aos controladores  45  40
Atribuível aos não controladores  5  10
Lucro básico por ação 20.5  1,39  1,00
Lucro diluído por ação 20.5  1,39  1,00"""
    result = recover(None, text, {})
    assert result.startswith("Netto driftsinntekter 22  120  100")
    assert "Andre inntekter (kostnader) fra driften, netto" in result.replace("\n", " ")
    assert "Tilordnet ikke-kontrollerende eierinteresser  5  10" in result
    assert result.count("\n") == text.count("\n")
    assert financial_row_signature(result) == financial_row_signature(text)
    assert numeric_occurrences_match(text, result)


def test_income_statement_preserves_reference_and_checks_unknown_rows():
    envelope = "Docusign Envelope ID: ABCDEF12-ABCD-1234-ABCD-FEDCBA987654"
    source = ("Receita líquida  80  90\nLucro bruto  40  50\nLucro operacional  35  45\n"
              "Receita líquida ajustada  75  85\n" + envelope)

    class Provider:
        async def complete(self, instruction, payload):
            fields = json.loads(payload)
            assert list(fields.values()) == ["Receita líquida ajustada"]
            return json.dumps({key: "Justerte nettoinntekter" for key in fields})

    result = recover(Provider(), source, {})
    assert result.endswith("Justerte nettoinntekter  75  85\n" + envelope)
    assert numeric_occurrences_match(source, result)
    assert financial_row_signature(result) == financial_row_signature(source)


def test_an_isolated_income_label_still_goes_to_the_model():
    class Provider:
        async def complete(self, instruction, payload):
            assert json.loads(payload) == {"segment_0": "Lucro bruto"}
            return '{"segment_0":"Bruttofortjeneste"}'

    assert recover(Provider(), "Lucro bruto 10", {}) == "Bruttofortjeneste 10"
