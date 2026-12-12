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
    ("Receita 100", "Inntekt."),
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
