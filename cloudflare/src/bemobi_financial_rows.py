"""Conservative row-based translation of extracted financial tables.

Numeric cell suffixes never enter the model prompt. This is not a PDF layout
parser: ambiguous rows are left to the existing text translation path.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

MAX_SEGMENTS = 64
MAX_RECOVERY_BATCHES = 4
MAX_INPUT_CHARACTERS = 12_000
MAX_RESPONSE_CHARACTERS = 32_000
TABLE_REJECTIONS = frozenset({
    "payload_limit", "response_shape", "invalid_json_fence", "invalid_json",
    "duplicate_json_key", "json_extra_data", "key_mismatch", "segment_shape",
    "segment_values", "row_line_break", "row_values",
})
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


class DuplicateTableKey(ValueError):
    pass


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateTableKey("Duplikat i tabellsvar")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("Ugyldig JSON-konstant")


def _table_response(raw):
    """Permit only a complete object or a complete JSON code fence."""
    if not isinstance(raw, str) or len(raw) > MAX_RESPONSE_CHARACTERS:
        return None, "response_shape", None
    raw = raw.strip().removeprefix("\ufeff").strip()
    fenced = re.fullmatch(r"\x60{3}(?:json)?[ \t]*\r?\n(.*?)\r?\n\x60{3}", raw,
                         re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    elif raw.startswith("\x60" * 3):
        return None, "invalid_json_fence", None
    try:
        output = json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except DuplicateTableKey:
        return None, "duplicate_json_key", None
    except json.JSONDecodeError as exc:
        return None, "json_extra_data" if exc.msg == "Extra data" else "invalid_json", None
    except (TypeError, ValueError, RecursionError):
        return None, "invalid_json", None
    if not isinstance(output, dict):
        return None, "key_mismatch", None
    return output, None, "fenced" if fenced else "plain"


async def _translate_batch(provider, segments: list[Segment], *, validate, values,
                           trace: dict | None = None) -> str | None:
    def reject(reason):
        if trace is not None:
            trace["table_batch_rejection"] = reason
        return None

    # IDs are only JSON keys, never copied into the output. The model translates
    # text fields; the immutable cell suffixes remain in program memory.
    inputs = {f"segment_{index}": segment.source for index, segment in enumerate(segments)
              if segment.source.strip()}
    payload = json.dumps(inputs, ensure_ascii=False)
    if len(payload) > MAX_INPUT_CHARACTERS:
        return reject("payload_limit")
    if inputs:
        raw = await provider.complete(
            "Oversett hver tekstverdi i JSON-objektet fra portugisisk eller engelsk til norsk bokmål. "
            "Behold nøyaktig de samme nøklene. Oversett alt, inkludert regnskapsbetegnelser, "
            "uten å legge til, fjerne eller endre tall, datoer, navn eller betydning. "
            "Behold avsnitt. Radetiketter skal være på én linje. Returner nøyaktig ett "
            "gyldig JSON-objekt med strengverdier og korrekt JSON-escaping. "
            "Ingen Markdown, kodegjerder, kommentarer eller tekst utenfor objektet.",
            payload,
        )
        output, reason, envelope = _table_response(raw)
        if reason is not None:
            return reject(reason)
        if set(output) != set(inputs):
            return reject("key_mismatch")
    else:
        output = {}
    result = []
    for index, segment in enumerate(segments):
        if not segment.source.strip():
            result.append(segment.source + segment.suffix)
            continue
        translated = output[f"segment_{index}"]
        if not isinstance(translated, str) or not translated.strip() or len(translated) > MAX_INPUT_CHARACTERS:
            return reject("segment_shape")
        translated = translated.strip()
        if validate(segment.source, translated):
            return reject("segment_values")
        if segment.row:
            # Every existing numeric occurrence in the label must survive;
            # a label cannot invent extra cells, lines or values.
            if re.search(r"[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", translated):
                return reject("row_line_break")
            if values(segment.source) != values(translated):
                return reject("row_values")
        result.append(translated + segment.suffix)
    if trace is not None:
        trace.pop("table_batch_rejection", None)
        if inputs:
            trace["table_json_envelope"] = envelope
    return "\n".join(result)


async def translate_financial_rows(provider, segments: list[Segment], *, validate, values,
                                   trace: dict | None = None) -> str | None:
    """Retry invalid structured output in bounded groups of intact segments."""
    result = await _translate_batch(provider, segments, validate=validate, values=values, trace=trace)
    if result is not None:
        return result

    count = sum(bool(segment.source.strip()) for segment in segments)
    if not 2 <= count <= MAX_SEGMENTS:
        return None
    # At most four smaller JSON requests; never split a numeric row or a
    # prose segment. Blank/numeric-only rows are copied in their original order.
    size = (count + MAX_RECOVERY_BATCHES - 1) // MAX_RECOVERY_BATCHES
    batches: list[list[Segment]] = []
    batch: list[Segment] = []
    fields = 0
    for segment in segments:
        if segment.source.strip() and fields == size:
            batches.append(batch)
            batch, fields = [], 0
        batch.append(segment)
        fields += bool(segment.source.strip())
    if batch:
        batches.append(batch)
    if not 2 <= len(batches) <= MAX_RECOVERY_BATCHES:
        return None
    rendered = []
    for batch in batches:
        if trace is not None:
            trace["table_batch_attempts"] = trace.get("table_batch_attempts", 0) + 1
        part = await _translate_batch(provider, batch, validate=validate, values=values, trace=trace)
        if part is None:
            return None
        rendered.append(part)
    if trace is not None:
        trace["table_batch_recovered"] = trace.get("table_batch_recovered", 0) + 1
    return "\n".join(rendered)
