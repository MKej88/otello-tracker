"""Conservative row-based translation of extracted financial tables.

Numeric cell suffixes never enter the model prompt. This is not a PDF layout
parser: ambiguous rows are left to the existing text translation path.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

MAX_SEGMENTS = 64
MAX_INPUT_CHARACTERS = 12_000
# Keep signs, parentheses, decimal/thousands punctuation, currency and percent.
_NUMBER = r"[+\-\u2212]?(?:(?:R\$|BRL|USD|US\$|EUR|NOK)[ \t]*)?[+\-\u2212]?\d+(?:[.,]\d+)*(?:[ \t]*%)?"
_CELL = rf"(?:\({_NUMBER}\)|{_NUMBER}|[-\u2013\u2014])"
_SUFFIX = re.compile(rf"(?:^|[ \t]+)(?P<cells>{_CELL}(?:[ \t]+{_CELL})+)[ \t]*$", re.IGNORECASE)
_CELL_RE = re.compile(_CELL, re.IGNORECASE)


@dataclass(frozen=True)
class Segment:
    source: str
    suffix: str = ""
    row: bool = False


def numeric_row(line: str) -> tuple[str, str] | None:
    match = _SUFFIX.search(line)
    if match is None:
        return None
    label, suffix = line[:match.start()], line[match.start():]
    # A true table candidate has at least two numeric cells. Do not classify
    # ordinary long prose with numbers at the end as a financial row.
    cells = _CELL_RE.findall(match["cells"])
    if sum(any(char.isdigit() for char in cell) for cell in cells) < 2:
        return None
    if len(label) > 160 or (label and not any(char.isalpha() for char in label)):
        return None
    return label, suffix


def financial_row_signature(text: str) -> tuple[tuple[str, ...], ...]:
    rows = []
    for line in text.split("\n"):
        found = numeric_row(line)
        if found is not None:
            # Preserve every occurrence and sign, but allow horizontal layout
            # spacing differences between labels and cells in the fallback.
            rows.append(tuple(re.sub(r"[ \t]+", "", cell) for cell in _CELL_RE.findall(found[1])))
    return tuple(rows)


def plan_financial_rows(text: str) -> list[Segment] | None:
    lines = text.split("\n")
    detected = [numeric_row(line) for line in lines]
    # Require more than one candidate row: avoid treating an isolated prose
    # line or a single date/year pair as a table.
    if sum(row is not None for row in detected) < 2:
        return None
    segments: list[Segment] = []
    prose: list[str] = []

    def flush():
        if prose:
            segments.append(Segment("\n".join(prose)))
            prose.clear()

    for line, found in zip(lines, detected, strict=True):
        if found is None and line.strip():
            prose.append(line)
            continue
        flush()
        if found is None:
            segments.append(Segment("", line))
        else:
            label, suffix = found
            segments.append(Segment(label, suffix, True))
    flush()
    if sum(bool(segment.source.strip()) for segment in segments) > MAX_SEGMENTS:
        return None
    return segments


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplikat i tabellsvar")
        result[key] = value
    return result


async def translate_financial_rows(provider, segments: list[Segment], *, validate, values) -> str | None:
    # IDs are only JSON keys, never copied into the output. The model translates
    # text fields; the immutable cell suffixes remain in program memory.
    inputs = {f"segment_{index}": segment.source for index, segment in enumerate(segments)
              if segment.source.strip()}
    payload = json.dumps(inputs, ensure_ascii=False)
    if len(payload) > MAX_INPUT_CHARACTERS:
        return None
    if inputs:
        raw = await provider.complete(
            "Oversett hver tekstverdi i JSON-objektet fra portugisisk eller engelsk til norsk bokmål. "
            "Behold nøyaktig de samme nøklene. Oversett alt, inkludert regnskapsbetegnelser, "
            "uten å legge til, fjerne eller endre tall, datoer, navn eller betydning. "
            "Behold avsnitt. Radetiketter skal være på én linje. Returner kun ett JSON-objekt.",
            payload,
        )
        try:
            output = json.loads(raw, object_pairs_hook=_unique_pairs)
        except (TypeError, ValueError):
            return None
        if not isinstance(output, dict) or set(output) != set(inputs):
            return None
    else:
        output = {}
    result = []
    for index, segment in enumerate(segments):
        if not segment.source.strip():
            result.append(segment.source + segment.suffix)
            continue
        translated = output[f"segment_{index}"]
        if not isinstance(translated, str) or not translated.strip() or len(translated) > MAX_INPUT_CHARACTERS:
            return None
        translated = translated.strip()
        if validate(segment.source, translated):
            return None
        if segment.row:
            # Every existing numeric occurrence in the label must survive;
            # a label cannot invent extra cells, lines or values.
            if "\n" in translated or "\r" in translated or values(segment.source) != values(translated):
                return None
        result.append(translated + segment.suffix)
    return "\n".join(result)
