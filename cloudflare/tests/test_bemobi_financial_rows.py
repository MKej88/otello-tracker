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
            data[next(key for key, value in data.items() if value == "Custos")] = "Kostnader 999"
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
