from __future__ import annotations

import asyncio
import json

import pytest

from bemobi_document_translation import translate_verified_chunk, validate_preserved_values
from bemobi_financial_rows import financial_row_signature, numeric_row, plan_financial_rows

ORIGINAL = (
    "Resultados\n"
    "Receita líquida  R$ 1.234,50   (R$ 98,70)  12,5 %\n"
    "Custos  -123,45  123,45  -\n"
    "  123,45   123,45\n"
    "A companhia informa que o conselho aprovou a proposta."
)


def test_financial_cells_are_copied_not_generated():
    class Provider:
        async def complete(self, instruction, text):
            data = json.loads(text)
            assert not any("123,45" in value or "1.234,50" in value or "98,70" in value for value in data.values())
            mapping = {
                "Resultados": "Resultater",
                "Receita líquida": "Nettoinntekt",
                "Custos": "Kostnader",
                "A companhia informa que o conselho aprovou a proposta.": "Selskapet opplyser at styret vedtok forslaget.",
            }
            # Key order is immaterial; the renderer uses the original row order.
            return json.dumps({key: mapping[value] for key, value in reversed(list(data.items()))})
    trace = {}
    translated = asyncio.run(translate_verified_chunk(Provider(), "chunk-0001", ORIGINAL, trace))
    assert translated == ORIGINAL.replace("Resultados", "Resultater").replace("Receita líquida", "Nettoinntekt").replace("Custos", "Kostnader").replace("A companhia informa que o conselho aprovou a proposta.", "Selskapet opplyser at styret vedtok forslaget.")
    assert not validate_preserved_values(ORIGINAL, translated)
    assert financial_row_signature(ORIGINAL) == financial_row_signature(translated)
    assert trace["table_rows_preserved"] == 3
    assert "table_fallbacks" not in trace


def test_ambiguous_prose_not_classified_as_table():
    assert plan_financial_rows("O conselho aprovou a proposta em 2026.") is None
    assert plan_financial_rows("Receita 100 200") is None
    assert numeric_row("Margem 12,5 %") is None
    assert numeric_row("Custos  -123,45  123,45  -") == ("Custos", "  -123,45  123,45  -")


@pytest.mark.parametrize("bad", ["{}", '{"segment_0":"X","segment_0":"Y"}', '[]', "not json"])
def test_invalid_structured_answer_cannot_bypass_row_validation(bad):
    class Provider:
        async def complete(self, instruction, text):
            if text.startswith("{"):
                return bad
            # Return all unique values but collapse table rows, or alter signs.
            return ORIGINAL.replace("\n", " ").replace("-123,45", "123,45")
    with pytest.raises(ValueError):
        asyncio.run(translate_verified_chunk(Provider(), "chunk-0001", ORIGINAL, {}))


def test_labels_may_not_invent_numbers():
    from bemobi_financial_rows import translate_financial_rows
    import re
    class Provider:
        async def complete(self, instruction, text):
            data = json.loads(text)
            # Every batch containing the affected row is corrupted; intact
            # preceding batches must not crash the synthetic provider.
            for key, value in data.items():
                if value == "Custos":
                    data[key] = "Kostnader 999"
            return json.dumps(data)
    plan = plan_financial_rows(ORIGINAL)
    result = asyncio.run(translate_financial_rows(Provider(), plan, validate=validate_preserved_values,
                                                  values=lambda value: re.findall(r"\d+", value)))
    assert result is None


def test_large_invalid_json_recovers_in_bounded_intact_batches():
    original = ("Resultados\n" + "\n".join(
        "Receita líquida  -123,45  (R$ 98,70)  12,5 %" for _ in range(22)
    ) + "\n  123,45  123,45\n\nCustos  -456,78  456,78")
    class Provider:
        calls = []
        async def complete(self, instruction, text):
            data = json.loads(text)
            self.calls.append(len(data))
            assert all("123,45" not in item and "98,70" not in item and
                       "456,78" not in item for item in data.values())
            if len(data) > 6:
                return "{}"
            return json.dumps({key: value.replace("Receita líquida", "Nettoinntekt")
                               .replace("Resultados", "Resultater").replace("Custos", "Kostnader")
                               for key, value in data.items()})
    provider = Provider()
    trace = {}
    result = asyncio.run(translate_verified_chunk(provider, "chunk-0001", original, trace))
    assert result == original.replace("Receita líquida", "Nettoinntekt").replace("Resultados", "Resultater").replace("Custos", "Kostnader")
    assert financial_row_signature(result) == financial_row_signature(original)
    assert provider.calls == [24, 6, 6, 6, 6]
    assert trace["table_batch_attempts"] == 4
    assert trace["table_batch_recovered"] == 1
    assert "table_fallbacks" not in trace


def test_recovery_never_returns_partial_table_or_invented_cells():
    from bemobi_financial_rows import translate_financial_rows
    import re
    class Provider:
        calls = 0
        async def complete(self, instruction, text):
            self.calls += 1
            data = json.loads(text)
            if self.calls == 1:
                return "{}"
            if self.calls == 3:
                return json.dumps({key: value + " 999" for key, value in data.items()})
            return json.dumps(data)
    trace = {}
    result = asyncio.run(translate_financial_rows(Provider(), plan_financial_rows(ORIGINAL),
        validate=validate_preserved_values, values=lambda value: re.findall(r"\d+", value), trace=trace))
    assert result is None
    assert trace["table_batch_attempts"] == 2
    assert "table_batch_recovered" not in trace


IMMUTABLE_ORIGINAL = (
    "Receita líquida  R$ 1.234,50   (R$ 98,70)\n"
    "Custos  -123,45  123,45\n"
    "Margem  12,5 %"
)
IMMUTABLE_LABELS = {"Receita líquida": "Nettoinntekt", "Custos": "Kostnader", "Margem": "Margin"}
IMMUTABLE_EXPECTED = (
    "Nettoinntekt  R$ 1.234,50   (R$ 98,70)\n"
    "Kostnader  -123,45  123,45\n"
    "Margin  12,5 %"
)


def test_terminal_recovery_copies_numeric_rows_without_model_markers():
    class Provider:
        def __init__(self):
            self.calls = []

        async def complete(self, instruction, text):
            self.calls.append(text)
            if text.startswith("{"):
                data = json.loads(text)
                assert set(data.values()) == set(IMMUTABLE_LABELS)
                assert all(not any(c.isdigit() for c in v) for v in data.values())
                return json.dumps({k: IMMUTABLE_LABELS[v] for k, v in reversed(list(data.items()))})
            if "ZXQVALUE" in text:
                # Observed production failure: correct markers, wrong row grouping.
                return text.replace("\n", " ")
            return "Selskapet har ingen verdier."

    provider, trace = Provider(), {}
    result = asyncio.run(translate_verified_chunk(
        provider, "chunk-0001-1-1", IMMUTABLE_ORIGINAL, trace, depth=2))
    assert result == IMMUTABLE_EXPECTED
    assert financial_row_signature(result) == financial_row_signature(IMMUTABLE_ORIGINAL)
    assert not validate_preserved_values(IMMUTABLE_ORIGINAL, result)
    assert len(provider.calls) == 4
    assert trace["immutable_row_attempts"] == 1
    assert trace["immutable_row_recovered"] == 1
    assert "protected_value_leaf_recovered" not in trace


@pytest.mark.parametrize("mutation", ["digit", "newline", "duplicate", "missing", "extra", "marker", "sign"])
def test_immutable_recovery_rejects_invalid_model_output(mutation):
    from bemobi_document_translation import _translate_immutable_value_rows

    class Provider:
        async def complete(self, instruction, text):
            data = json.loads(text)
            out = {k: IMMUTABLE_LABELS[v] for k, v in data.items()}
            first = next(iter(out))
            if mutation == "digit":
                out[first] += " 999"
            elif mutation == "newline":
                out[first] += "\nEkstra"
            elif mutation == "duplicate":
                return json.dumps(out)[:-1] + ", " + json.dumps(first) + ': "Duplikat"}'
            elif mutation == "missing":
                del out[first]
            elif mutation == "extra":
                out["unexpected"] = "Uventet"
            elif mutation == "marker":
                out[first] += " ZXQVALUEAAAAQXZ"
            elif mutation == "sign":
                out[first] += "-"
            return json.dumps(out)

    assert asyncio.run(_translate_immutable_value_rows(Provider(), IMMUTABLE_ORIGINAL)) is None


def test_immutable_recovery_keeps_numeric_only_lines_and_exact_separators():
    from bemobi_document_translation import _translate_immutable_value_rows

    original = "Receita 123,45\r\n\r\n  -456,78   (123,45)\r\nMargem 12,5 %"

    class Provider:
        async def complete(self, instruction, text):
            data = json.loads(text)
            return json.dumps({k: v.replace("Receita", "Inntekt").replace("Margem", "Margin")
                               for k, v in data.items()})

    result = asyncio.run(_translate_immutable_value_rows(Provider(), original))
    assert result == original.replace("Receita", "Inntekt").replace("Margem", "Margin")


def test_immutable_recovery_does_not_call_ai_for_single_line_or_excess_segments():
    from bemobi_document_translation import _translate_immutable_value_rows

    class Provider:
        async def complete(self, instruction, text):
            raise AssertionError("Unexpected AI call")

    assert asyncio.run(_translate_immutable_value_rows(Provider(), "Receita 123,45")) is None
    assert asyncio.run(_translate_immutable_value_rows(
        Provider(), "\n".join("Receita 123,45" for _ in range(65)))) is None


def test_immutable_recovery_reports_bounded_rejection_without_raw_output():
    from bemobi_document_translation import _translate_immutable_value_rows

    class Provider:
        async def complete(self, instruction, text):
            return "private invalid provider output"

    trace = {}
    result = asyncio.run(_translate_immutable_value_rows(Provider(), IMMUTABLE_ORIGINAL, trace))
    assert result is None
    assert trace == {"immutable_row_rejection": "invalid_json"}
    trace = {}
    result = asyncio.run(_translate_immutable_value_rows(Provider(), "Receita 123,45", trace))
    assert result is None
    assert trace == {"immutable_row_rejection": "source_ineligible"}


@pytest.mark.parametrize("fence", ["plain", "json", "JSON", "bare", "bom"])
def test_immutable_recovery_accepts_only_complete_json_envelope(fence):
    from bemobi_document_translation import _translate_immutable_value_rows

    class Provider:
        async def complete(self, instruction, text):
            assert "Ingen Markdown" in instruction
            raw = json.dumps({k: IMMUTABLE_LABELS[v] for k, v in json.loads(text).items()})
            if fence == "plain":
                return raw
            if fence == "bom":
                return "\ufeff" + raw
            return "```" + ("" if fence == "bare" else fence) + "\n" + raw + "\n```"

    trace = {}
    result = asyncio.run(_translate_immutable_value_rows(Provider(), IMMUTABLE_ORIGINAL, trace))
    assert result == IMMUTABLE_EXPECTED
    assert trace["immutable_json_envelope"] == ("plain" if fence in ("plain", "bom") else "fenced")
    assert "immutable_row_rejection" not in trace


@pytest.mark.parametrize("mutation,reason", [
    ("prefix", "invalid_json"), ("suffix", "json_extra_data"),
    ("unclosed", "invalid_json_fence"), ("two_objects", "json_extra_data"),
    ("duplicate", "duplicate_json_key"), ("trailing_comma", "invalid_json"),
    ("nonfinite", "invalid_json"), ("fenced_digit", "fragment_digit"),
    ("fenced_missing", "key_mismatch"),
])
def test_immutable_json_envelope_never_bypasses_validation(mutation, reason):
    from bemobi_document_translation import _translate_immutable_value_rows

    class Provider:
        async def complete(self, instruction, text):
            out = {k: IMMUTABLE_LABELS[v] for k, v in json.loads(text).items()}
            key = next(iter(out))
            raw = json.dumps(out)
            if mutation == "prefix":
                return "Her er oversettelsen:\n" + raw
            if mutation == "suffix":
                return raw + "\nForklaring"
            if mutation == "unclosed":
                return "```json\n" + raw
            if mutation == "two_objects":
                return raw + raw
            if mutation == "duplicate":
                return "```json\n" + raw[:-1] + ", " + json.dumps(key) + ': "Duplikat"}\n```'
            if mutation == "trailing_comma":
                return raw[:-1] + ",}"
            if mutation == "nonfinite":
                return '{"segment_0":NaN}'
            if mutation == "fenced_digit":
                out[key] += " 999"
            else:
                del out[key]
            return "```json\n" + json.dumps(out) + "\n```"

    trace = {}
    assert asyncio.run(_translate_immutable_value_rows(Provider(), IMMUTABLE_ORIGINAL, trace)) is None
    assert trace == {"immutable_row_rejection": reason}


@pytest.mark.parametrize("value,reason", [
    ("  ", "fragment_empty"),
    ("-Nettoinntekt", "fragment_nonalpha_edge"),
    ("Nettoinntekt 12", "fragment_digit"),
    ("Netto\ninntekt", "fragment_line_break"),
    ("Netto ZXQVALUEAAAAQXZ", "fragment_reserved_marker"),
])
def test_immutable_fragment_rejections_are_precise_without_raw_text(value, reason):
    from bemobi_document_translation import _translate_immutable_value_rows

    class Provider:
        async def complete(self, instruction, text):
            out = {k: IMMUTABLE_LABELS[v] for k, v in json.loads(text).items()}
            out[next(iter(out))] = value
            return json.dumps(out)

    trace = {}
    assert asyncio.run(_translate_immutable_value_rows(Provider(), IMMUTABLE_ORIGINAL, trace)) is None
    assert trace == {"immutable_row_rejection": reason}


@pytest.mark.parametrize("envelope", ["plain", "json", "JSON", "bare", "bom"])
def test_table_complete_json_envelopes_preserve_exact_numeric_cells(envelope):
    class Provider:
        async def complete(self, instruction, text):
            data = json.loads(text)
            raw = json.dumps({k: v.replace("Receita líquida", "Nettoinntekt")
                              .replace("Custos", "Kostnader").replace("Resultados", "Resultater")
                              for k, v in data.items()})
            if envelope == "plain":
                return raw
            if envelope == "bom":
                return "\ufeff" + raw
            return "\x60" * 3 + ("" if envelope == "bare" else envelope) + "\n" + raw + "\n" + "\x60" * 3

    trace = {}
    translated = asyncio.run(translate_verified_chunk(Provider(), "chunk-0001", ORIGINAL, trace))
    assert financial_row_signature(translated) == financial_row_signature(ORIGINAL)
    assert "Nettoinntekt" in translated and "Kostnader" in translated
    assert trace["table_rows_preserved"] == 3
    assert trace["table_json_envelope"] == ("plain" if envelope in ("plain", "bom") else "fenced")
    assert "table_fallbacks" not in trace


@pytest.mark.parametrize("mutation,reason", [
    ("prefix", "invalid_json"), ("suffix", "json_extra_data"),
    ("unclosed", "invalid_json_fence"), ("duplicate", "duplicate_json_key"),
    ("nonfinite", "invalid_json"), ("extra", "key_mismatch"),
    ("missing", "key_mismatch"), ("numeric", "row_values"),
    ("newline", "row_line_break"),
])
def test_table_json_envelope_does_not_bypass_row_checks(mutation, reason):
    from bemobi_financial_rows import translate_financial_rows
    import re

    class Provider:
        async def complete(self, instruction, text):
            data = json.loads(text)
            # Test one intact row, independent of the bounded batch retry.
            key = next(iter(data))
            raw = json.dumps(data)
            fence = "\x60" * 3
            if mutation == "prefix":
                return "Forklaring: " + raw
            if mutation == "suffix":
                return raw + " Forklaring"
            if mutation == "unclosed":
                return fence + "json\n" + raw
            if mutation == "duplicate":
                return raw[:-1] + ", " + json.dumps(key) + ': "Duplikat"}'
            if mutation == "nonfinite":
                return '{"segment_0":NaN}'
            if mutation == "extra":
                data["unexpected"] = "Uventet"
            elif mutation == "missing":
                del data[key]
            elif mutation == "numeric":
                data[key] += " 999"
            elif mutation == "newline":
                data[key] += "\u2028Ny rad"
            return fence + "json\n" + json.dumps(data) + "\n" + fence

    from bemobi_financial_rows import Segment
    trace = {}
    result = asyncio.run(translate_financial_rows(
        Provider(), [Segment("Custos", "  123,45  456,78", True)],
        validate=validate_preserved_values, values=lambda value: re.findall(r"\d+", value),
        trace=trace,
    ))
    assert result is None
    assert trace["table_batch_rejection"] == reason
