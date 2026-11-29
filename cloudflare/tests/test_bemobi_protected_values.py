import asyncio
import re

from bemobi_document_translation import (
    _protected_value_input, _restore_protected_values, translate_verified_chunk,
    validate_preserved_values, ValuePreservationError,
)


def test_marker_order_and_duplicates_are_strict():
    masked, values = _protected_value_input("Receita R$ 18,50\nMargem 12,4 %\nTotal R$ 18,50")
    assert values == ["R$ 18,50", "12,4 %", "R$ 18,50"]
    assert _restore_protected_values(masked, values) == "Receita R$ 18,50\nMargem 12,4 %\nTotal R$ 18,50"
    tags = re.findall(r"ZXQVALUE[A-Z]{4}QXZ", masked)
    assert _restore_protected_values(masked.replace(tags[0], tags[1]), values) is None
    assert _restore_protected_values(masked + " 999", values) is None
    assert _restore_protected_values(masked.replace(tags[0], ""), values) is None


def test_protected_retry_recovers_values_without_model_recreating_them():
    original = "Receita R$ 18,50\nMargem 12,4 %\nData 09/09/2026"
    class Provider:
        async def complete(self, instruction, text):
            if "ZXQVALUE" in text:
                return text.replace("Receita", "Inntekt").replace("Margem", "Margin").replace("Data", "Dato")
            return "Inntekt mangler."
    trace = {}
    translated = asyncio.run(translate_verified_chunk(Provider(), "chunk-0001", original, trace))
    assert validate_preserved_values(original, translated) == []
    assert translated == "Inntekt R$ 18,50\nMargin 12,4 %\nDato 09/09/2026"
    assert trace["protected_value_recovered"] == 1


def test_protected_retry_rejects_moved_table_values():
    from bemobi_document_translation import _translate_protected_values
    class Provider:
        async def complete(self, instruction, text):
            return text.replace("\n", " ")
    assert asyncio.run(_translate_protected_values(Provider(), "Receita R$ 18,50\nMargem 12,4 %")) is None
