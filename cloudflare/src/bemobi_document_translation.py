from __future__ import annotations

import asyncio
from collections import Counter
from time import monotonic
import hashlib
import io
import inspect
import json
import re
from urllib.parse import urlencode, urlsplit
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Protocol

from pypdf import PdfReader

from bemobi_translation_keys import is_safe_translated_key, translated_object_key
from bemobi_percentage_words import reconcile_percentage_words
from bounded_response import read_response_bytes
from bemobi_financial_rows import (
    financial_row_signature, plan_financial_rows, translate_financial_rows,
)

MAX_PDF_BYTES = 30 * 1024 * 1024
MAX_CHUNK_CHARACTERS = 4_000
MAX_SUMMARY_CHARACTERS = 48_000
# Bound total source size separately from the amount of new AI work per claim.
MAX_DOCUMENT_CHUNKS = 120
MAX_NEW_CHUNKS_PER_CLAIM = 6
MAX_AI_CALLS_BEFORE_YIELD = 16
MAX_SECONDS_BEFORE_YIELD = 150
MIN_SPLIT_CHARACTERS = 600
MAX_VALUE_SPLIT_DEPTH = 2
MAX_CHECKPOINT_BYTES = 4 * 1024 * 1024
MAX_SUMMARY_RESPONSE_CHARS = 16_384
TRANSLATOR_VERSION = "bemobi-nb-v2"
# Separate from checkpoint identity: keep verified legacy checkpoints reusable.
TRANSLATION_ATTEMPT_POLICY = "numeric-recovery-v2"
DEFAULT_WORKERS_AI_MODEL = "@cf/google/gemma-4-26b-a4b-it"
STALE_PROCESSING_HOURS = 6
MAX_TRANSLATION_ATTEMPTS = 3
RETRY_DELAY_HOURS = 6

# Both nightly and half-hour workers use the same atomic claim predicate.
_ELIGIBLE = """(
    (translation_status='PENDING' AND translation_attempts < 3
        AND (translation_attempts=0 OR translation_processed_at IS NULL
             OR translation_processed_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')))
    OR (translation_status='FAILED' AND translation_attempts < 3
        AND (translation_processed_at IS NULL OR translation_processed_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')))
    OR (translation_status='PROCESSING'
        AND (translation_processed_at IS NULL OR translation_processed_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')))
)"""
_VALUE_RE = re.compile(
    r"(?:R\$|BRL)\s*[\d.,]+|\d+(?:[.,]\d+)?\s*%|"
    r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b|\b\d[\d.,]*\b",
    re.IGNORECASE,
)
_RETRYABLE_EXTERNAL_ERROR_RE = re.compile(
    r"(?:rate[ -]?limit|out of capacity|HTTP (?:408|429|5\d\d)\b)", re.IGNORECASE
)


# Only fixed, documented provider codes and categories are emitted in diagnostics.
AI_ERROR_CODES = frozenset({3003, 3006, 3007, 3008, 3023, 3036, 3039, 3040, 3041, 3042,
                            5004, 5005, 5007, 5016, 5018, 5019, 5028, 5035})
_AI_CODE_CATEGORY = {
    3003: "invalid_request", 3006: "request_too_large", 3007: "timeout", 3008: "timeout",
    3023: "account_access", 3036: "quota", 3040: "capacity", 3041: "account_access",
    3042: "model_unavailable", 5007: "model_unavailable", 5016: "account_access",
    5018: "account_access", 5019: "invalid_request", 5028: "model_unavailable", 5035: "account_access",
    3039: "invalid_request", 5004: "invalid_request", 5005: "invalid_request",
}


class WorkersAIError(RuntimeError):
    def __init__(self, category: str, *, code: int | None = None, http: int | None = None,
                 detail: str = "Workers AI-kall feilet"):
        self.category = category
        self.code = code
        self.http = http
        super().__init__(detail)


def _classify_ai_exception(exc: Exception) -> WorkersAIError:
    # Never print the provider message, which may contain document text or credentials.
    message = str(exc)
    code = getattr(exc, "code", None)
    if type(code) is not int or code not in AI_ERROR_CODES:
        # Cloudflare's error strings may prefix a numeric internal code.
        match = re.search(r"(?i)(?:inferenceerror|aigatewayerror|aierror|error(?: code)?|code)\s*[:=]?\s*(\d{4})\b", message)
        code = int(match[1]) if match and int(match[1]) in AI_ERROR_CODES else None
    http = getattr(exc, "status", None)
    if type(http) is not int or not 400 <= http <= 599:
        match = re.search(r"(?i)\bHTTP\s+([45]\d\d)\b", message)
        http = int(match[1]) if match else None
    lower = message.lower()
    category = _AI_CODE_CATEGORY.get(code)
    if category is None:
        if isinstance(exc, TimeoutError) or http == 408 or "timeout" in lower:
            category = "timeout"
        elif "rate limit" in lower or "rate-limit" in lower or "quota" in lower or "neurons" in lower:
            category = "quota"
        elif "capacity" in lower or http == 429:
            category = "capacity"
        elif http in (401, 403):
            category = "account_access"
        elif http in (404, 410) or "no such model" in lower or "model deprecated" in lower:
            category = "model_unavailable"
        elif http == 413:
            category = "request_too_large"
        elif http == 400:
            category = "invalid_request"
        elif http is not None and http >= 500:
            category = "provider_error"
        else:
            category = "binding_error"
    return WorkersAIError(category, code=code, http=http,
                          detail="rate limit" if category == "quota" else "Workers AI-kall feilet")


def _ai_error_info(exc: Exception) -> dict[str, Any]:
    error = exc if isinstance(exc, WorkersAIError) else _classify_ai_exception(exc)
    return {"category": error.category, "code": error.code, "http": error.http}


class TranslationProvider(Protocol):
    model: str

    async def complete(self, instruction: str, text: str) -> str: ...


@dataclass(frozen=True)
class WorkersAIProvider:
    """Adapter for den native Workers AI-bindingen i Cloudflare-runtime."""

    ai: Any
    model: str
    trace: dict[str, Any] | None = None
    max_output_tokens: int = 4096

    async def complete(self, instruction: str, text: str) -> str:
        inputs = {
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": text},
            ],
            "temperature": 0,
            "max_tokens": self.max_output_tokens,
        }
        if self.model == DEFAULT_WORKERS_AI_MODEL:
            inputs.pop("max_tokens")
            inputs["max_completion_tokens"] = self.max_output_tokens
            inputs["chat_template_kwargs"] = {"enable_thinking": False}
        # Native bindings expect a JavaScript object, not a Python dict proxy/Map.
        try:
            from js import Object
            from pyodide.ffi import to_js
        except ImportError:
            payload = inputs  # CPython tests
        else:
            payload = to_js(inputs, dict_converter=Object.fromEntries)
        if self.trace is not None:
            self.trace["ai_binding_calls"] += 1
        try:
            result = self.ai.run(self.model, payload)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=90)
        except Exception as exc:
            raise _classify_ai_exception(exc) from exc
        if not isinstance(result, dict):
            # JSON round-trip converts nested JS arrays/objects reliably.
            try:
                from js import JSON
                result = json.loads(str(JSON.stringify(result)))
            except ImportError:
                converter = getattr(result, "to_py", None)
                if callable(converter):
                    result = converter()
        if not isinstance(result, dict):
            raise WorkersAIError("invalid_response", detail="Workers AI returnerte et ugyldig svarformat")
        response = result.get("response")
        if isinstance(result.get("choices"), list) and result["choices"]:
            choice = result["choices"][0]
            if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
                finish = choice.get("finish_reason") if isinstance(choice, dict) else None
                raise WorkersAIError("truncated" if finish == "length" else "invalid_response",
                                     detail="Workers AI fullførte ikke tekstgenereringen")
            message = choice.get("message")
            response = message.get("content") if isinstance(message, dict) else None
        if not isinstance(response, str) or not response.strip():
            raise WorkersAIError("empty_response", detail="Workers AI returnerte et tomt eller ugyldig svar")
        return response.strip()



def detect_language(text: str) -> str:
    """Deterministisk innholdsbasert språkvalg for portugisisk, engelsk og norsk."""
    words = re.findall(r"[a-zà-ÿ]+", text.casefold())
    markers = {
        "pt": {"de", "da", "do", "dos", "para", "ações", "companhia", "administração"},
        "en": {"the", "and", "of", "for", "shares", "company", "board"},
        "nb": {"og", "av", "for", "aksjer", "selskapet", "styret", "ikke"},
    }
    scores = {
        language: sum(word in terms for word in words)
        for language, terms in markers.items()
    }
    language, score = max(scores.items(), key=lambda item: item[1])
    return language if score >= 2 else "unknown"


def extract_pdf_text(payload: bytes) -> str:
    reader = PdfReader(io.BytesIO(payload))
    pages = [str(page.extract_text() or "").strip() for page in reader.pages]
    return "\n\n".join(page for page in pages if page).strip()


def _legacy_stable_chunks(
    text: str, limit: int = MAX_CHUNK_CHARACTERS
) -> list[tuple[str, str]]:
    paragraphs = re.split(r"\n\s*\n", text.strip())
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        parts = [
            paragraph[index : index + limit]
            for index in range(0, len(paragraph), limit)
        ]
        for part in parts:
            candidate = f"{current}\n\n{part}".strip()
            if current and len(candidate) > limit:
                chunks.append(current)
                current = part
            else:
                current = candidate
    if current:
        chunks.append(current)
    return [(f"chunk-{index:04d}", chunk) for index, chunk in enumerate(chunks, 1)]


def _ordered_normalized_values(text: str) -> list[str]:
    return [re.sub(r"\s+", "", value).casefold() for value in _VALUE_RE.findall(text)]


def _value_safe_chunks(text: str, limit: int) -> list[tuple[str, str]] | None:
    """Split only at whitespace outside recognized financial values."""
    from bisect import bisect_right

    text = text.strip()
    spans = [(match.start(), match.end()) for match in _VALUE_RE.finditer(text)]
    starts = [start for start, _ in spans]
    chunks = []
    start = 0
    while start < len(text):
        if len(text) - start <= limit:
            chunks.append(text[start:])
            break
        end = start + limit
        boundary = None
        for match in re.finditer(r"\s+", text[start:end + 1]):
            offset = start + match.start()
            index = bisect_right(starts, offset) - 1
            if offset > start and not (index >= 0 and spans[index][0] < offset < spans[index][1]):
                boundary = offset
        if boundary is None:
            return None
        chunks.append(text[start:boundary].strip())
        start = boundary
        while start < len(text) and text[start].isspace():
            start += 1
    joined = "\n\n".join(chunks)
    if (not chunks or any(len(chunk) > limit for chunk in chunks)
            or _ordered_normalized_values(text) != _ordered_normalized_values(joined)
            or re.sub(r"\s+", "", text) != re.sub(r"\s+", "", joined)):
        return None
    return [(f"chunk-{i:04d}", chunk) for i, chunk in enumerate(chunks, 1)]


def stable_chunks(text: str, limit: int = MAX_CHUNK_CHARACTERS) -> list[tuple[str, str]]:
    if limit < 1:
        raise ValueError("Ugyldig tekstblokkgrense")
    legacy = _legacy_stable_chunks(text, limit)
    # Preserve existing chunk identities/checkpoints wherever possible.
    if _ordered_normalized_values(text) == _ordered_normalized_values(
            "\n\n".join(chunk for _, chunk in legacy)):
        return legacy
    safe = _value_safe_chunks(text, limit)
    return safe if safe is not None else legacy


def validate_preserved_values(original: str, translated: str) -> list[str]:
    def normalize(value: str) -> str:
        return re.sub(r"\s+", "", value).casefold()

    source = {normalize(value) for value in _VALUE_RE.findall(original)}
    target = {normalize(value) for value in _VALUE_RE.findall(translated)}
    return sorted(source - target)


def numeric_occurrences_match(original: str, translated: str) -> bool:
    """Compare occurrences, not sets; allow ordinary prose to change word order."""
    return Counter(_ordered_normalized_values(original)) == Counter(_ordered_normalized_values(translated))


class NumericOccurrenceError(ValueError):
    pass


class FinancialRowPreservationError(ValueError):
    pass


class ValuePreservationError(ValueError):
    def __init__(self, missing_count: int):
        self.missing_count = missing_count
        super().__init__(f"verdikontroll feilet ({missing_count} mangler)")


def _split_for_value_recovery(chunk: str) -> tuple[str, str] | None:
    """Split near the midpoint without cutting a recognized financial value."""
    if len(chunk) < MIN_SPLIT_CHARACTERS:
        return None
    middle = len(chunk) // 2
    spans = [(match.start(), match.end()) for match in _VALUE_RE.finditer(chunk)]
    candidates = [match.start() for match in re.finditer(r"\s+", chunk)
                  if len(chunk) // 4 <= match.start() <= len(chunk) * 3 // 4
                  and not any(start < match.start() < end for start, end in spans)]
    if not candidates:
        return None
    boundary = min(candidates, key=lambda offset: (abs(offset - middle), offset))
    left, right = chunk[:boundary].strip(), chunk[boundary:].strip()
    if not left or not right or validate_preserved_values(chunk, left + "\n\n" + right):
        return None
    return left, right


def _protected_value_input(chunk: str) -> tuple[str, list[str]]:
    """Use ordered alphabetic markers so financial values never depend on AI arithmetic."""
    if "ZXQVALUE" in chunk.upper():
        raise ValueError("Dokumentet inneholder reserverte verdimarkører")
    values: list[str] = []

    def replace_value(match):
        index = len(values)
        values.append(match.group())
        # Alphabetic, fixed-width index; no numeric values inside the markers.
        return "ZXQVALUE" + "".join(chr(65 + index // 26**power % 26) for power in (3,2,1,0)) + "QXZ"

    return _VALUE_RE.sub(replace_value, chunk), values


def _restore_protected_values(response: str, values: list[str]) -> str | None:
    expected = ["ZXQVALUE" + "".join(chr(65 + i // 26**power % 26) for power in (3,2,1,0)) + "QXZ"
                for i in range(len(values))]
    markers = re.findall(r"ZXQVALUE[A-Z]{4}QXZ", response)
    if markers != expected:
        return None
    remainder = re.sub(r"ZXQVALUE[A-Z]{4}QXZ", "", response)
    # Reject invented numbers or corrupted marker fragments.
    if _VALUE_RE.search(remainder) or "ZXQVALUE" in remainder.upper() or "QXZ" in remainder.upper():
        return None
    mapping = dict(zip(expected, values, strict=True))
    return re.sub(r"ZXQVALUE[A-Z]{4}QXZ", lambda m: mapping[m.group()], response)


async def _translate_protected_values(provider, chunk: str) -> str | None:
    if "ZXQVALUE" in chunk.upper():
        return None
    masked, values = _protected_value_input(chunk)
    if not values:
        return None
    translated = await provider.complete(
        _TRANSLATE_INSTRUCTION + "\nAlle ZXQVALUE...QXZ-markører representerer originalens tallverdier. "
        "Behold hver markør nøyaktig én gang, i samme rekkefølge og samme sammenheng. "
        "Behold tabellrader, ikke flytt verdier mellom rader. Ikke legg til tall. "
        "Oversett teksten omkring markørene.", masked,
    )
    # Require the same value-marker groups on each numeric row. Reflow of
    # purely textual lines is fine, but moving values across rows is not.
    def row_markers(text: str) -> list[list[str]]:
        return [markers for line in text.splitlines()
                if (markers := re.findall(r"ZXQVALUE[A-Z]{4}QXZ", line))]

    if row_markers(masked) != row_markers(translated):
        return None
    restored = _restore_protected_values(translated, values)
    if restored is None or validate_preserved_values(chunk, restored):
        return None
    # Exact ordered occurrences, not only the previous set-based check.
    def normalize(value: str) -> str:
        return re.sub(r"\s+", "", value).casefold()

    if [normalize(v) for v in _VALUE_RE.findall(chunk)] != [normalize(v) for v in _VALUE_RE.findall(restored)]:
        return None
    return restored


async def _translate_immutable_value_rows(provider, chunk: str, trace: dict | None = None) -> str | None:
    """Last-resort translation: copy values, line breaks and adjacent punctuation.

    The model receives only text fragments, never numerical cells or markers.
    One bounded request; reconstruct in source order, irrespective of JSON order.
    """
    if trace is not None:
        trace.pop("immutable_json_envelope", None)

    def reject(reason: str) -> None:
        if trace is not None:
            trace["immutable_row_rejection"] = reason
        return None

    if ("ZXQVALUE" in chunk.upper() or len(chunk) > MAX_CHUNK_CHARACTERS
            or sum(bool(_VALUE_RE.search(line)) for line in chunk.splitlines()) < 2):
        return reject("source_ineligible")
    # Also protect digits outside the existing financial regex (e.g. 3T26).
    # Every separator is immutable; the original line layout is reconstructed.
    separators = r"\r\n|[\r\n\v\f\x1c-\x1e\x85\u2028\u2029]"
    pieces = re.split(r"(" + _VALUE_RE.pattern + r"|\d+|" + separators + r")",
                      chunk, flags=re.IGNORECASE)
    inputs = {}
    edges = {}
    for index in range(0, len(pieces), 2):
        part = pieces[index]
        letters = [i for i, char in enumerate(part) if char.isalpha()]
        if not letters:
            continue
        start, end = letters[0], letters[-1] + 1
        key = f"segment_{index}"
        inputs[key] = part[start:end]
        edges[key] = (index, part[:start], part[end:])
    if not inputs or len(inputs) > 64:
        return reject("segment_limit")
    payload = json.dumps(inputs, ensure_ascii=False)
    if len(payload) > 12_000:
        return reject("payload_limit")

    class DuplicateJSONKey(ValueError):
        pass

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise DuplicateJSONKey("Duplikat i radoversettelse")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("Ugyldig JSON-konstant")

    raw = await provider.complete(
        "Oversett tekstfragmentene i JSON-objektet til norsk bokmål. "
        "Fragmentene følger originalens rekkefølge; tall og skilletegn mellom "
        "fragmentene settes tilbake automatisk. Behold nøyaktig de samme nøklene. "
        "Oversett hvert fragment uten å legge til tall, linjeskift, markører "
        "eller nye opplysninger. Returner nøyaktig ett gyldig JSON-objekt med "
        "strengverdier, doble anførselstegn rundt alle nøkler og verdier, og "
        "korrekt JSON-escaping. Ingen Markdown, kodegjerder, kommentarer, "
        "forklaring, etterfølgende komma eller tekst utenfor objektet.",
        payload,
    )
    if not isinstance(raw, str) or len(raw) > 16_000:
        return reject("response_shape")
    # Only a complete envelope is permitted, as for the existing summary
    # parser. Never extract a JSON substring or repair its internal syntax.
    raw = raw.strip().removeprefix("\ufeff").strip()
    fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", raw,
                         re.DOTALL | re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    elif raw.startswith("```"):
        return reject("invalid_json_fence")
    try:
        output = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except DuplicateJSONKey:
        return reject("duplicate_json_key")
    except json.JSONDecodeError as exc:
        return reject("json_extra_data" if exc.msg == "Extra data" else "invalid_json")
    except (TypeError, ValueError, RecursionError):
        return reject("invalid_json")
    if not isinstance(output, dict) or set(output) != set(inputs):
        return reject("key_mismatch")
    for key, (index, prefix, suffix) in edges.items():
        value = output[key]
        if not isinstance(value, str):
            return reject("fragment_type")
        value = value.strip()
        # Same rejection predicate, with fixed reasons instead of raw text.
        if not value:
            return reject("fragment_empty")
        if any(char.isdigit() for char in value):
            return reject("fragment_digit")
        if re.search(separators, value):
            return reject("fragment_line_break")
        if "ZXQVALUE" in value.upper() or "QXZ" in value.upper():
            return reject("fragment_reserved_marker")
        if not value[0].isalpha() or not value[-1].isalpha():
            return reject("fragment_nonalpha_edge")
        pieces[index] = prefix + value + suffix
    restored = "".join(pieces)
    # Exact ordered matches per line and globally, not merely a set of values.
    def row_values(text):
        return [_VALUE_RE.findall(line) for line in text.splitlines()]
    if row_values(chunk) != row_values(restored):
        return reject("row_values_mismatch")
    if _VALUE_RE.findall(chunk) != _VALUE_RE.findall(restored):
        return reject("ordered_values_mismatch")
    if financial_row_signature(chunk) != financial_row_signature(restored):
        return reject("financial_signature_mismatch")
    if validate_preserved_values(chunk, restored):
        return reject("missing_values")
    if trace is not None:
        trace.pop("immutable_row_rejection", None)
        trace["immutable_json_envelope"] = "fenced" if fenced else "plain"
    return restored


async def _translate_verified_chunk_legacy(provider, chunk_id: str, chunk: str, trace: dict,
                                   *, depth: int = 0) -> str:
    # A confidently identified table is handled before ordinary AI translation:
    # the model never sees its numeric cells and the program copies them exactly.
    table_plan = plan_financial_rows(chunk) if depth == 0 else None
    table_signature = financial_row_signature(chunk) if table_plan is not None else ()

    def table_ok(value: str) -> bool:
        return not table_signature or financial_row_signature(value) == table_signature

    def ordered_values(value: str) -> list[str]:
        return [re.sub(r"\s+", "", item).casefold() for item in _VALUE_RE.findall(value)]

    if table_plan is not None:
        trace["table_attempts"] = trace.get("table_attempts", 0) + 1
        rendered = await translate_financial_rows(
            provider, table_plan, validate=validate_preserved_values, values=ordered_values, trace=trace,
        )
        if rendered is not None and table_ok(rendered) and not validate_preserved_values(chunk, rendered):
            trace["table_rows_preserved"] = trace.get("table_rows_preserved", 0) + len(table_signature)
            return rendered
        trace["table_fallbacks"] = trace.get("table_fallbacks", 0) + 1

    # Keep the exact existing value-preservation policy. Retry the entire
    # affected chunk, not just the missing numbers, to preserve their context.
    # Do not include a numbered artificial chunk identifier in the AI input.
    translated = await provider.complete(_TRANSLATE_INSTRUCTION, chunk)
    missing = validate_preserved_values(chunk, translated)
    if missing or not table_ok(translated):
        trace["value_chunk_retries"] = trace.get("value_chunk_retries", 0) + 1
        translated = await provider.complete(
            _TRANSLATE_INSTRUCTION + "\nForrige svar manglet tall eller datoer. "
            "Kontroller hele originalen linje for linje. Behold tall, skilletegn, "
            "valutamerker, prosenttegn og datoer nøyaktig som i originalen. "
            "Ikke legg til en liste med manglende verdier; oversett alt i riktig sammenheng.",
            chunk,
        )
        missing = validate_preserved_values(chunk, translated)
    if (missing or not table_ok(translated)) and depth == 0:
        trace["protected_value_attempts"] = trace.get("protected_value_attempts", 0) + 1
        protected = await _translate_protected_values(provider, chunk)
        if protected is not None and table_ok(protected):
            trace["protected_value_recovered"] = trace.get("protected_value_recovered", 0) + 1
            return protected
    if (missing or not table_ok(translated)) and depth < MAX_VALUE_SPLIT_DEPTH:
        parts = _split_for_value_recovery(chunk)
        if parts is not None:
            trace["value_chunk_splits"] = trace.get("value_chunk_splits", 0) + 1
            translated = "\n\n".join([
                await translate_verified_chunk(provider, f"{chunk_id}-{index}", part, trace, depth=depth + 1)
                for index, part in enumerate(parts, 1)
            ])
            missing = validate_preserved_values(chunk, translated)
    # The full-chunk marker attempt can fail simply because of the number
    # of markers. Previously every split child lost access to that recovery.
    # Allow one protected attempt on a terminal child, never on all nodes.
    # With depth 2 this adds at most four calls per affected original chunk.
    if depth > 0 and missing and (
        depth >= MAX_VALUE_SPLIT_DEPTH or _split_for_value_recovery(chunk) is None
    ):
        trace["protected_value_leaf_attempts"] = trace.get("protected_value_leaf_attempts", 0) + 1
        protected = await _translate_protected_values(provider, chunk)
        if protected is not None and table_ok(protected):
            trace["protected_value_leaf_recovered"] = trace.get("protected_value_leaf_recovered", 0) + 1
            return protected
        # Preserve original rows and values without asking AI to reproduce markers.
        # Only terminal multiline failures qualify; at most four extra calls per chunk.
        if sum(bool(_VALUE_RE.search(line)) for line in chunk.splitlines()) >= 2:
            trace["immutable_row_attempts"] = trace.get("immutable_row_attempts", 0) + 1
            immutable = await _translate_immutable_value_rows(provider, chunk, trace)
            if immutable is not None and table_ok(immutable):
                trace["immutable_row_recovered"] = trace.get("immutable_row_recovered", 0) + 1
                return immutable
            if immutable is not None:
                trace["immutable_row_rejection"] = "parent_table_signature_mismatch"
    if missing:
        trace["value_missing_count"] = len(missing)
        trace["value_failed_chunk"] = chunk_id
        # Private structured trace: no literal numbers, original text or personal IDs in logs.
        trace["value_missing_kinds"] = {
            "currency": sum(v.startswith(("r$", "brl")) for v in missing),
            "percent": sum(v.endswith("%") for v in missing),
            "date": sum(bool(re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", v)) for v in missing),
        }
        trace["value_missing_kinds"]["other"] = len(missing) - sum(trace["value_missing_kinds"].values())
        raise ValuePreservationError(len(missing))
    if not table_ok(translated):
        trace["table_rows_unverified"] = len(table_signature)
        raise FinancialRowPreservationError("Finansielle tabellrader kunne ikke verifiseres")
    return translated


async def translate_verified_chunk(provider, chunk_id: str, chunk: str, trace: dict,
                                   *, depth: int = 0) -> str:
    # Keep the proven fast path, including the existing bounded split strategy.
    # Recover a complete root chunk if any child fails; never publish a partial
    # translation or ask the model to recreate numeric values in recovery.
    if depth:
        return await _translate_verified_chunk_legacy(provider, chunk_id, chunk, trace, depth=depth)
    try:
        translated = await _translate_verified_chunk_legacy(provider, chunk_id, chunk, trace)
        if not numeric_occurrences_match(chunk, translated):
            raise NumericOccurrenceError("Tallforekomster kunne ikke verifiseres")
        signature = financial_row_signature(chunk)
        if len(signature) >= 2 and financial_row_signature(translated) != signature:
            raise FinancialRowPreservationError("Finansielle tabellrader kunne ikke verifiseres")
        return translated
    except (ValuePreservationError, FinancialRowPreservationError, NumericOccurrenceError, WorkersAIError) as exc:
        # Retry a malformed or truncated response with smaller fragments, not
        # a provider-wide quota, outage, access or configuration failure.
        if isinstance(exc, WorkersAIError) and exc.category not in {
            "truncated", "request_too_large", "invalid_response", "empty_response",
        }:
            raise
        if not _VALUE_RE.search(chunk):
            raise
        from bemobi_numeric_recovery import recover_numeric_text
        trace["numeric_recovery_attempts"] = trace.get("numeric_recovery_attempts", 0) + 1
        recovered = await recover_numeric_text(
            provider, chunk, value_pattern=_VALUE_RE,
            row_signature=financial_row_signature, trace=trace,
        )
        if recovered is None or not numeric_occurrences_match(chunk, recovered):
            trace["numeric_recovery_failed_chunk"] = chunk_id
            raise
        trace.pop("numeric_recovery_failed_chunk", None)
        trace["numeric_recovery_successes"] = trace.get("numeric_recovery_successes", 0) + 1
        # Keep aggregate attempt counters; do not misreport a recovered child as
        # the final failed chunk of this successful root.
        for key in ("value_missing_count", "value_missing_kinds", "value_failed_chunk",
                    "table_rows_unverified", "immutable_row_rejection"):
            trace.pop(key, None)
        return recovered



async def translate_text_only_chunk(provider, chunk_id: str, chunk: str, trace: dict, *,
                                    resumed_fragments=None, save_timeout_progress=None,
                                    numeric_batch_fields=None) -> str:
    """Oversett tekst; originalens numeriske innhold genereres aldri av modellen."""
    if not any(ch.isalpha() for ch in chunk):
        return chunk
    if not any(ch.isnumeric() for ch in chunk):
        translated = await translate_verified_chunk(provider, chunk_id, chunk, trace)
        if any(ch.isnumeric() for ch in translated):
            raise NumericOccurrenceError("Tallforekomster kunne ikke verifiseres")
        return translated

    from bemobi_numeric_recovery import recover_numeric_text
    trace["numeric_recovery_attempts"] = trace.get("numeric_recovery_attempts", 0) + 1
    translated = await recover_numeric_text(
        provider, chunk, value_pattern=_VALUE_RE,
        row_signature=financial_row_signature, trace=trace,
        resumed_fragments=resumed_fragments, save_timeout_progress=save_timeout_progress,
        numeric_batch_fields=numeric_batch_fields,
    )
    if translated is None or not numeric_occurrences_match(chunk, translated):
        trace["numeric_recovery_failed_chunk"] = chunk_id
        raise NumericOccurrenceError("Tallforekomster kunne ikke verifiseres")
    trace.pop("numeric_recovery_failed_chunk", None)
    trace["numeric_recovery_successes"] = trace.get("numeric_recovery_successes", 0) + 1
    return translated


def _is_retryable_external_error(error: Exception) -> bool:
    if isinstance(error, WorkersAIError):
        return error.category in {"quota", "capacity", "timeout", "provider_error", "binding_error"}
    return isinstance(error, (ConnectionError, TimeoutError)) or (
        isinstance(error, RuntimeError)
        and _RETRYABLE_EXTERNAL_ERROR_RE.search(str(error)) is not None
    )


def _pdf_escape(text: str) -> bytes:
    return (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .encode("cp1252", errors="replace")
    )


def render_norwegian_pdf(title: str, published_at: str, body: str) -> bytes:
    """Lag en enkel PDF 1.4 uten ny runtime-avhengighet."""
    header = [
        "Bemobi Mobile Tech S.A.",
        title,
        published_at[:10],
        "",
        "UOFFISIELL NORSK OVERSETTELSE",
        "Denne oversettelsen er generert automatisk for å gjøre dokumentet lettere",
        "tilgjengelig. Originaldokumentet fra Bemobi/CVM er den",
        "autoritative kilden.",
        "",
    ]
    lines = header[:]
    for paragraph in body.splitlines():
        words = paragraph.split()
        line = ""
        for word in words:
            if len(line) + len(word) + 1 > 92:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    pages = [lines[index : index + 48] for index in range(0, len(lines), 48)] or [[]]
    objects: list[bytes] = []
    page_ids = [4 + index * 2 for index in range(len(pages))]
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = b" ".join(f"{page_id} 0 R".encode() for page_id in page_ids)
    objects.append(
        b"<< /Type /Pages /Kids ["
        + kids
        + b"] /Count "
        + str(len(pages)).encode()
        + b" >>"
    )
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    for page_id, page_lines in zip(page_ids, pages, strict=True):
        content_id = page_id + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>".encode()
        )
        commands = [b"BT /F1 10 Tf 50 790 Td 13 TL"]
        commands.extend(b"(" + _pdf_escape(line) + b") Tj T*" for line in page_lines)
        commands.append(b"ET")
        stream = b"\n".join(commands)
        objects.append(
            b"<< /Length "
            + str(len(stream)).encode()
            + b" >>\nstream\n"
            + stream
            + b"\nendstream"
        )
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    result.extend(
        b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    )
    result.extend(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    )
    return bytes(result)


def verified_pdf_body(payload: bytes, published_at: str) -> str | None:
    """Extract only a readable, correctly labelled translation body."""
    try:
        reader = PdfReader(io.BytesIO(payload), strict=True)
        if reader.is_encrypted or not reader.pages:
            return None
        text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        header, marker, body = text.partition("autoritative kilden.")
        if (not marker or "UOFFISIELL NORSK OVERSETTELSE" not in header
                or "Bemobi Mobile Tech S.A." not in header
                or not published_at[:10] or published_at[:10] not in header
                or not body.strip()):
            return None
        return body.strip()
    except Exception:
        return None


def verified_duplicate_pdf(original: str, payload: bytes, published_at: str) -> bool:
    """Reject legacy READY artifacts whose body does not preserve source numbers."""
    body = verified_pdf_body(payload, published_at)
    if not body:
        return False
    try:
        if reconcile_percentage_words(original, body) != body:
            return False
    except ValueError:
        return False
    return bool(original.strip()
                and not validate_preserved_values(original, body)
                and numeric_occurrences_match(original, body))


async def archive_verified_translation(bucket, key: str, original: str,
                                       published_at: str, pdf: bytes) -> None:
    """Do not publish READY until the actual R2 PDF passes integrity checks."""
    from bemobi_cvm_mirror import _read

    if not is_safe_translated_key(key) or not verified_duplicate_pdf(original, pdf, published_at):
        raise NumericOccurrenceError("Generert PDF består ikke sluttkontrollen")
    await bucket.put(key, pdf, http_metadata={"contentType": "application/pdf"})
    readback = await _read(bucket, key, MAX_PDF_BYTES)
    if readback != pdf:
        raise ValueError("Arkivert PDF avviker fra verifisert PDF")


_TRANSLATE_INSTRUCTION = """Oversett hele dokumentdelen fra portugisisk eller engelsk til norsk bokmål. Bevar overskrifter, avsnitt, nummerering og tabellstruktur. Ikke endre, utelat eller tolke tall, valuta, prosenter, datoer, selskapsnavn, personnavn eller registreringsnumre. Bruk konsekvent: juros sobre capital próprio = renter på egenkapital (JCP), programa de recompra de ações = tilbakekjøpsprogram for aksjer, fato relevante = vesentlig melding, assembleia geral = generalforsamling, conselho de administração = styret. Returner bare oversettelsen."""
_SUMMARY_INSTRUCTION = """Skriv på norsk bokmål en faktabasert investorsammendrag på 2–5 korte setninger, innledet med «Kort fortalt:». Ta bare med hendelser, beløp, datoer og Otello-effekt som dokumentet gir dekning for. Skill tydelig mellom fakta, beregning og tolkning. Ikke klassifiser vesentlighet og ikke finn på tall. Returner nøyaktig ett JSON-objekt med strengfeltene title og summary. Ingen Markdown, kodegjerder eller forklaring utenfor objektet. Escape anførselstegn og linjeskift som gyldig JSON."""


class SummaryFormatError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _unique_json_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SummaryFormatError("duplicate_field", "Workers AI-oppsummeringen har duplikate JSON-felt")
        result[key] = value
    return result


def parse_summary_response(payload: str) -> tuple[str, str]:
    if not isinstance(payload, str) or len(payload) > MAX_SUMMARY_RESPONSE_CHARS:
        raise SummaryFormatError("size_or_type", "Workers AI-oppsummeringen har ugyldig størrelse eller type")
    payload = payload.strip().lstrip("\ufeff").strip()
    # Accept one complete JSON code fence, never search arbitrary prose for a JSON fragment.
    fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", payload, re.DOTALL | re.IGNORECASE)
    if fenced:
        payload = fenced.group(1).strip()
    try:
        summary = json.loads(payload, object_pairs_hook=_unique_json_fields)
    except json.JSONDecodeError as exc:
        raise SummaryFormatError("invalid_json", "Workers AI-oppsummeringen er ikke gyldig JSON") from exc
    if not isinstance(summary, dict):
        raise SummaryFormatError("not_object", "Workers AI-oppsummeringen er ikke et JSON-objekt")

    title = summary.get("title")
    norwegian_summary = summary.get("summary")
    if not isinstance(title, str) or not title.strip():
        raise SummaryFormatError("invalid_title", "Workers AI-oppsummeringen mangler et gyldig title-felt")
    if not isinstance(norwegian_summary, str) or not norwegian_summary.strip():
        raise SummaryFormatError("invalid_summary", "Workers AI-oppsummeringen mangler et gyldig summary-felt")
    if set(summary) != {"title", "summary"}:
        raise SummaryFormatError("unexpected_fields", "Workers AI-oppsummeringen har uventede JSON-felt")
    if len(title) > 500 or len(norwegian_summary) > 5000:
        raise SummaryFormatError("size_or_type", "Workers AI-oppsummeringen overskrider lengdegrensen")
    return title.strip(), norwegian_summary.strip()


def _checkpoint_identity(content_hash: str, text: str, model: str) -> dict[str, str]:
    if not re.fullmatch(r"[0-9a-f]{64}", content_hash):
        raise ValueError("Ugyldig innholdshash")
    return {"pdf_sha256": content_hash, "source_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "model": model, "version": TRANSLATOR_VERSION}


def _checkpoint_key(identity: dict[str, str]) -> str:
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    # Deliberately outside the public translated-PDF allowlist.
    return f"private/bemobi/translation-checkpoints/v1/{identity['pdf_sha256']}/{digest}.json"


async def _read_translation_checkpoint(bucket, identity, original: str) -> str | None:
    from bemobi_cvm_mirror import _read

    try:
        raw = await _read(bucket, _checkpoint_key(identity), MAX_CHECKPOINT_BYTES)
    except Exception:
        return None
    return _validated_checkpoint(raw, identity, original)


def _validated_checkpoint(raw: bytes, identity: dict, original: str) -> str | None:
    try:
        checkpoint = json.loads(raw)
        translated = checkpoint["translation"]
        if (checkpoint["identity"] != identity or not isinstance(translated, str)
                or not translated.strip()
                or hashlib.sha256(translated.encode()).hexdigest() != checkpoint["translation_sha256"]
                or validate_preserved_values(original, translated)
                or not numeric_occurrences_match(original, translated)):
            return None
        # Existing verified text checkpoints can be reused, but recognized table
        # parts must also pass the newly introduced signed cell/row control.
        signature = financial_row_signature(original)
        if "part" in identity and len(signature) >= 2:
            if signature != financial_row_signature(translated):
                return None
        return translated
    except Exception:
        return None


def _part_identity(identity, chunk_id: str, chunk: str) -> dict[str, str]:
    return {
        **identity, "part": chunk_id,
        "part_text_sha256": hashlib.sha256(chunk.encode()).hexdigest(),
        "part_policy": "bounded-v1",
    }


_MAX_NUMERIC_PROGRESS_BYTES = 128 * 1024
_NUMERIC_PROGRESS_IO_SECONDS = 5


def _numeric_progress_bytes(fragments: dict) -> bytes:
    return json.dumps(fragments, ensure_ascii=False, sort_keys=True).encode()


async def _read_numeric_timeout_progress(bucket, identity):
    from bemobi_cvm_mirror import _read

    try:
        raw = await asyncio.wait_for(
            _read(bucket, _checkpoint_key(identity), _MAX_NUMERIC_PROGRESS_BYTES),
            timeout=_NUMERIC_PROGRESS_IO_SECONDS,
        )
        data = json.loads(raw)
        fragments = data["fragments"]
        if (data["identity"] == identity and isinstance(fragments, dict)
                and data["fragments_sha256"] == hashlib.sha256(_numeric_progress_bytes(fragments)).hexdigest()):
            return fragments
    except Exception:
        pass
    return None


async def _write_numeric_timeout_progress(bucket, identity, fragments):
    try:
        raw = json.dumps({
            "identity": identity, "fragments": fragments,
            "fragments_sha256": hashlib.sha256(_numeric_progress_bytes(fragments)).hexdigest(),
        }, ensure_ascii=False).encode()
        if len(raw) <= _MAX_NUMERIC_PROGRESS_BYTES:
            await asyncio.wait_for(
                bucket.put(_checkpoint_key(identity), raw, http_metadata={"contentType": "application/json"}),
                timeout=_NUMERIC_PROGRESS_IO_SECONDS,
            )
    except Exception:
        # An optional checkpoint must not hide the original provider error.
        pass


class _FragmentYield(Exception):
    """Stop at a verified fragment checkpoint before the invocation expires."""


async def _translate_document_parts(bucket, identity, chunks, provider, trace) -> str | None:
    """Persist verified parts and do bounded new work; None means durable progress."""
    translations = []
    new = reused = 0
    started = monotonic()
    initial_calls = trace.get("ai_provider_calls", 0)
    # Give the first missing part of 250 its own invocation. Only a subsequent
    # read that revalidates the entire prefix through 20 restores its usual
    # budget. Keep the existing single-part ceiling for 253 and 296.
    campaign = trace.get("recovery_source_marker") == "translation_format_retry_1612"
    doc = trace.get("document_id")
    incremental = trace.get("recovery_source_marker") == "translation_fragment_resume_983" and doc in (252, 253, 296)
    max_new = 1 if campaign and doc in (250, 253, 296) else MAX_NEW_CHUNKS_PER_CLAIM
    large_report = incremental and doc == 296
    if large_report:
        max_new = 2
    yield_after = 55 if large_report else MAX_SECONDS_BEFORE_YIELD
    for chunk_id, chunk in chunks:
        part_identity = _part_identity(identity, chunk_id, chunk)
        translated = await _read_translation_checkpoint(bucket, part_identity, chunk)
        if translated is not None:
            reused += 1
            if campaign and doc == 250 and not new and reused == 20 and chunk_id == "chunk-0020":
                max_new = MAX_NEW_CHUNKS_PER_CLAIM
        else:
            # Yield only at a durable boundary. A difficult chunk may exceed
            # the soft threshold, but cannot prevent the next tick resuming.
            if new >= max_new or (new and (
                trace.get("ai_provider_calls", 0) - initial_calls >= MAX_AI_CALLS_BEFORE_YIELD
                or monotonic() - started >= yield_after
            )):
                trace.update(parts_saved=new, parts_reused=reused,
                             parts_total=len(chunks), translation_checkpoint="progress")
                return None
            if incremental or (campaign and doc == 253 and chunk_id == "chunk-0013"):
                # Separate private object: a partial response is never a completed part.
                partial = {**part_identity, "numeric_progress_policy": "timeout-v1"}
                resumed = await _read_numeric_timeout_progress(bucket, partial)

                async def save_timeout_progress(fragments):
                    await _write_numeric_timeout_progress(bucket, partial, fragments)
                    if incremental and monotonic() - started >= min(100, yield_after):
                        if await _read_numeric_timeout_progress(bucket, partial) == fragments:
                            raise _FragmentYield()

                small = incremental and doc == 253 and chunk_id == "chunk-0013"
                batch_size = 4 if small else (8 if doc in (253, 296) else 12)
                adapter = provider
                if small and isinstance(provider, _ObservedProvider) and isinstance(provider.provider, WorkersAIProvider):
                    adapter = replace(provider, provider=replace(provider.provider, max_output_tokens=512))
                try:
                    translated = await translate_text_only_chunk(
                        adapter, chunk_id, chunk, trace, resumed_fragments=resumed,
                        save_timeout_progress=save_timeout_progress,
                        numeric_batch_fields=batch_size if incremental else None,
                    )
                except (_FragmentYield, WorkersAIError, TimeoutError) as exc:
                    if not incremental or (isinstance(exc, WorkersAIError) and exc.category != "timeout"):
                        raise
                    saved = await _read_numeric_timeout_progress(bucket, partial)
                    if not saved or len(saved) <= len(resumed or {}):
                        raise
                    trace.update(parts_saved=new, parts_reused=reused, parts_total=len(chunks),
                                 translation_checkpoint="progress")
                    return None
            else:
                translated = await translate_text_only_chunk(provider, chunk_id, chunk, trace)
            # Progress is not acknowledged unless this verified part is durable.
            await _write_translation_checkpoint(bucket, part_identity, translated)
            new += 1
        translations.append(translated)
    trace.update(parts_saved=new, parts_reused=reused, parts_total=len(chunks))
    return "\n\n".join(translations)


async def _write_translation_checkpoint(bucket, identity, translated: str) -> None:
    checkpoint = {"identity": identity, "translation": translated,
                  "translation_sha256": hashlib.sha256(translated.encode()).hexdigest()}
    raw = json.dumps(checkpoint, ensure_ascii=False).encode()
    if len(raw) > MAX_CHECKPOINT_BYTES:
        raise ValueError("Mellomlagret oversettelse er for stor")
    await bucket.put(_checkpoint_key(identity), raw, http_metadata={"contentType": "application/json"})


def _official_document_fallbacks(url: str) -> list[str]:
    """Transport alternatives only; never substitute a different filing."""
    from bemobi_cvm_rad import CANONICAL, DOWNLOAD, filing_identity
    from bemobi_web_refresh import _official_mziq_document_fallbacks

    identity = filing_identity(url)
    if identity:
        protocol, sequence, version = identity
        canonical = CANONICAL if urlsplit(url).path != urlsplit(CANONICAL).path else DOWNLOAD
        return [canonical + "?" + urlencode({
            "CodigoInstituicao": 1, "Tela": "99" if canonical == CANONICAL else "ext",
            "descTipo": "IPE", "numProtocolo": protocol, "numSequencia": sequence,
            "numVersao": version,
        })]
    return _official_mziq_document_fallbacks(url)


async def _download_original(url: str, bucket: Any, downloader: Any,
                             *, trace: dict[str, Any] | None = None,
                             delivery: str | None = None, document_id: int | None = None) -> bytes:
    from bemobi_cvm_rad import filing_identity
    from bemobi_verified_mirror import PINNED_Q3_DOCUMENTS, read_verified_q3_document

    if document_id == 7540 and bucket is not None:
        from bemobi_7540_normalization import read_7540_normalization
        attempt = {"route": "normalized_r2", "result": "error"}
        if trace is not None:
            trace["downloads"].append(attempt)
        # This incident must use only the independently verified processing copy.
        # Do not silently fall back to the rejected padded transport body.
        payload = await read_7540_normalization(bucket, url, delivery=delivery, document_id=document_id)
        attempt["result"] = "ok"
        return payload

    # A verified mirror fixes the exact source bytes across ordinary attempts.
    # Otherwise upstream PDF transport changes can invalidate durable checkpoints.
    identity = filing_identity(url)
    if identity and bucket is not None:
        from bemobi_translation_mirror import read_translation_mirror
        attempt = {"route": "queue_r2", "result": "error"}
        if trace is not None:
            trace["downloads"].append(attempt)
        try:
            payload = await read_translation_mirror(bucket, url, delivery=delivery)
            attempt["result"] = "ok"
            return payload
        except Exception:
            pass

    original_error = None
    for index, candidate in enumerate([url, *_official_document_fallbacks(url)]):
        attempt = {"route": "original" if index == 0 else "official_alternative", "result": "error"}
        if trace is not None:
            trace["downloads"].append(attempt)
        try:
            response = await downloader(candidate, headers={"Accept": "application/pdf"})
            status = getattr(response, "status", None)
            if type(status) is int and 100 <= status <= 599:
                attempt["http"] = status
            if not bool(getattr(response, "ok", False)):
                attempt["result"] = "http_error"
                raise RuntimeError(f"originaldokument HTTP {getattr(response, 'status', 'ukjent')}")
            payload = await read_response_bytes(response, max_bytes=MAX_PDF_BYTES, label="Bemobi PDF")
            if not payload.startswith(b"%PDF"):
                attempt["result"] = "not_pdf"
                raise ValueError("Originaldokumentet er ikke en PDF")
            if filing_identity(url) and b"%%EOF" not in payload[-2048:]:
                raise ValueError("CVM-PDF krever verifisert behandlingskopi")
            attempt["result"] = "ok"
            return payload
        except Exception as exc:
            if original_error is None:
                original_error = exc
    # Existing private R2 copies are pinned to exact official CVM filing IDs and hashes.
    identity = filing_identity(url)
    if identity and bucket is not None:
        for kind, document in PINNED_Q3_DOCUMENTS.items():
            if identity == filing_identity(document["url"]):
                attempt = {"route": "verified_r2", "result": "error"}
                if trace is not None:
                    trace["downloads"].append(attempt)
                try:
                    payload, _ = await read_verified_q3_document(bucket, kind)
                    attempt["result"] = "ok"
                    return payload
                except Exception:
                    pass
    raise original_error


async def _summary_once_with_retry(provider: TranslationProvider, text: str) -> tuple[str, str]:
    # Retry format errors once, using the original text rather than an invalid response.
    try:
        return parse_summary_response(await provider.complete(_SUMMARY_INSTRUCTION, text))
    except SummaryFormatError:
        return parse_summary_response(await provider.complete(
            _SUMMARY_INSTRUCTION + '\nForrige svar kunne ikke valideres. Svar kun med gyldig JSON: '
            '{"title":"Norsk tittel","summary":"Kort fortalt: Norsk sammendrag."}', text))


# Separate from the full-translation cache: summaries are deliberately selective
# and must not be accepted as verified translations. Bind each saved response
# to the PDF, extracted text, model, prompt, policy, stage and exact AI input.
SUMMARY_CHECKPOINT_POLICY = "summary-v1"


async def _summary_with_checkpoint(provider, text, *, bucket, identity, trace, stage):
    if bucket is None or identity is None:
        return await _summary_once_with_retry(provider, text)
    from bemobi_cvm_mirror import _read

    summary_identity = {
        **identity,
        "summary_policy": SUMMARY_CHECKPOINT_POLICY,
        "summary_prompt_sha256": hashlib.sha256(_SUMMARY_INSTRUCTION.encode()).hexdigest(),
        "summary_stage": stage,
        "summary_input_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }
    key = _checkpoint_key(summary_identity)
    try:
        raw = await _read(bucket, key, MAX_SUMMARY_RESPONSE_CHARS * 4 + 4096)
        record = json.loads(raw)
        response = record["response"]
        if (record["identity"] == summary_identity
                and isinstance(response, str)
                and hashlib.sha256(response.encode()).hexdigest() == record["response_sha256"]):
            result = parse_summary_response(response)
            if trace is not None:
                trace["summary_checkpoints_reused"] = trace.get("summary_checkpoints_reused", 0) + 1
            return result
    except Exception:
        # Missing, invalid or unavailable cache: use the original strict AI path.
        pass

    title, summary = await _summary_once_with_retry(provider, text)
    response = json.dumps({"title": title, "summary": summary}, ensure_ascii=False)
    record = {"identity": summary_identity, "response": response,
              "response_sha256": hashlib.sha256(response.encode()).hexdigest()}
    try:
        await bucket.put(key, json.dumps(record, ensure_ascii=False).encode(),
                         http_metadata={"contentType": "application/json"})
        if trace is not None:
            trace["summary_checkpoints_saved"] = trace.get("summary_checkpoints_saved", 0) + 1
    except Exception:
        # Cache availability must never block a valid document publication.
        if trace is not None:
            trace["summary_checkpoint_write_failures"] = trace.get("summary_checkpoint_write_failures", 0) + 1
    return title, summary


async def _summarize_document(provider: TranslationProvider, text: str, *,
                              bucket=None, identity=None, trace=None) -> tuple[str, str]:
    async def summarize(value, stage):
        return await _summary_with_checkpoint(
            provider, value, bucket=bucket, identity=identity, trace=trace, stage=stage,
        )

    if len(text) <= MAX_SUMMARY_CHARACTERS:
        return await summarize(text, "document")
    # Summarize all sections, never silently truncate a long financial filing.
    summaries = []
    for chunk_id, chunk in stable_chunks(text, limit=MAX_SUMMARY_CHARACTERS):
        title, summary = await summarize(chunk, "section:" + chunk_id)
        summaries.append(title + "\n" + summary)
    combined = "\n\n".join(summaries)
    if len(combined) > MAX_SUMMARY_CHARACTERS:
        raise ValueError("Deloppsummeringene overskrider sikker lengdegrense")
    return await summarize(combined, "combined")


@dataclass
class _ObservedProvider:
    provider: TranslationProvider
    trace: dict[str, Any]

    @property
    def model(self) -> str:
        return self.provider.model

    async def complete(self, instruction: str, text: str) -> str:
        self.trace["ai_provider_calls"] += 1
        response = await self.provider.complete(instruction, text)
        self.trace["ai_responses"] += 1
        return response


def _new_trace(document_id: int, source: Any, provider: TranslationProvider) -> dict[str, Any]:
    return {
        "document_id": document_id, "source": source if source in ("CVM", "BEMOBI_IR") else "unknown",
        "stage": "claim", "outcome": "error", "downloads": [],
        "ai_provider_calls": 0, "ai_binding_calls": 0, "ai_responses": 0,
        "native_binding": isinstance(provider, WorkersAIProvider),
    }


# Each recovery writer records the digest of its own verified source and a
# UTC queued_at timestamp. Earlier markers remain as audit history, not as
# authority for a later recovery attempt.
_RECOVERY_SOURCE_MARKERS = (
    "translation_ready_repair_v1",
    "translation_numeric_recovery_v1",
    "translation_unicode_retry_1181",
    "translation_numeric_retry_1207",
    "translation_hash_retry_1475",
    "translation_batch_retry_1475",
    "translation_edge_retry_1475",
    "translation_format_retry_1475",
    "translation_text_only_retry_1245",
    "translation_format_retry_1612",
    "translation_post_1295_retry_252",
    "translation_fragment_resume_983",
)


def recovery_source_digest(metadata: dict[str, Any]) -> tuple[str | None, str | None]:
    candidates: list[tuple[str, str, str]] = []
    for key in _RECOVERY_SOURCE_MARKERS:
        if key not in metadata:
            continue
        marker = metadata[key]
        if not isinstance(marker, dict):
            raise ValueError("Ugyldig verifisert kampanjemarkør")
        digest = marker.get("verified_pdf_sha256")
        queued = marker.get("queued_at")
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not isinstance(queued, str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", queued)):
            raise ValueError("Ugyldig verifisert kampanjemarkør")
        candidates.append((queued, key, digest))
    if not candidates:
        return None, None
    latest = max(item[0] for item in candidates)
    newest = [item for item in candidates if item[0] == latest]
    if len({item[2] for item in newest}) != 1:
        raise ValueError("Motstridende verifiserte kampanjemarkører")
    _, key, digest = newest[0]
    return key, digest


# Only the observed 253 rejection and 296 interrupted scheduled invocation
# can spend their last attempt early. Leave all newer timestamps untouched.
_FRAGMENT_PENDING = """
{prefix}id IN (252,253,296)
AND source_id IN (SELECT id FROM sources WHERE code='CVM')
AND ((translation_status='PENDING' AND translation_attempts BETWEEN 1 AND 2
      AND translation_processed_at IS NULL AND translation_error IS NULL)
 OR ({prefix}id=253 AND translation_status='FAILED' AND translation_attempts=2
     AND translation_processed_at='2026-12-21T17:53:33.873Z'
     AND instr(translation_error,'value_validation:NumericOccurrenceError:')=1)
 OR ({prefix}id=296 AND translation_status='PROCESSING' AND translation_attempts=2
     AND translation_processed_at='2026-12-21T18:46:47.334Z'
     AND translation_processed_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 minutes')
     AND translation_error IS NULL AND substr(published_at,1,10)='2026-03-19'))

AND CASE WHEN json_valid(metadata_json) THEN
 json_extract(metadata_json,'$.is_latest_version')=1
 AND json_type(metadata_json,'$.translation_fragment_resume_983')='object'
 ELSE 0 END
"""


async def resume_fragment_tick(repository, bindings):
    ai = getattr(bindings, "AI", None)
    bucket = getattr(bindings, "SOURCE_ARCHIVE", None)
    model = str(getattr(bindings, "BEMOBI_TRANSLATION_MODEL", None) or DEFAULT_WORKERS_AI_MODEL)
    if ai is None or bucket is None or model != DEFAULT_WORKERS_AI_MODEL:
        return
    provider = WorkersAIProvider(ai, model)
    if not await repository.first("SELECT id FROM source_documents WHERE " + _FRAGMENT_PENDING.format(prefix="") + " LIMIT 1", ()):
        from bemobi_296_parts import finish_report, resume_private_parts
        await finish_report(repository, bucket, provider)
        return await resume_private_parts(repository, bucket, provider)
    if (await probe_workers_ai(provider))["status"] == "ok":
        diagnostics = []
        result = await process_pending_translations(
            repository, bucket, provider, limit=1, fragments_only=True, diagnostics=diagnostics)
        for trace in diagnostics:
            if trace.get("outcome") != "error":
                continue
            safe = {key: trace[key] for key in (
                "document_id", "outcome", "stage", "numeric_recovery_rejection",
                "numeric_recovery_batch_detail", "numeric_recovery_batch_phase",
                "numeric_recovery_failed_chunk", "numeric_edge_first_class", "numeric_edge_last_class",
                "ai_provider_calls", "ai_responses", "numeric_recovery_calls",
            ) if key in trace}
            await repository.run(
                """INSERT INTO runtime_state(key,value,updated_at)
                   VALUES(?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at""",
                ("bemobi_fragment_failure_" + str(trace["document_id"]), json.dumps(safe)))
        return result


async def process_pending_translations(
    repository: Any,
    bucket: Any,
    provider: TranslationProvider,
    *,
    limit: int = 3,
    fragments_only: bool = False,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    predicate = _FRAGMENT_PENDING if fragments_only else _ELIGIBLE
    selection = predicate.format(prefix="sd.")
    claim = predicate.format(prefix="")
    rows = await repository.all(
        f"""SELECT sd.id, sd.url, sd.title, sd.published_at, sd.content_sha256,
                  sd.translation_attempts, sd.metadata_json, s.code AS source_code
           FROM source_documents sd JOIN sources s ON s.id=sd.source_id
           WHERE s.code IN ('CVM','BEMOBI_IR') AND {selection}
           ORDER BY CASE WHEN sd.translation_status IN ('FAILED','PROCESSING')
                             OR COALESCE(sd.translation_attempts,0)>0 THEN 0 ELSE 1 END,
                    sd.published_at DESC, sd.id DESC LIMIT ?""",
        (max(1, min(limit, 20)),),
    )
    completed = failed = deferred = 0
    for row in rows:
        document_id = int(row["id"])
        claimed = await repository.run(
            f"""UPDATE source_documents
               SET translation_status='PROCESSING',
                   translation_attempts=translation_attempts+1,
                   translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                   metadata_json=CASE WHEN json_valid(metadata_json) THEN
                       CASE WHEN json_type(metadata_json)='object' THEN
                           json_set(metadata_json,'$.translation_attempt_policy','{TRANSLATION_ATTEMPT_POLICY}')
                       ELSE metadata_json END
                       ELSE metadata_json END
               WHERE id=? AND {claim}""",
            (document_id,),
        )
        if (
            getattr(claimed, "meta", None) is not None
            and int(claimed.meta.changes) == 0
        ):
            continue
        print(f"bemobi_translation processing document_id={document_id}")
        attempts_before = int(row.get("translation_attempts") or 0)
        trace = _new_trace(document_id, row.get("source_code"), provider)
        if diagnostics is not None:
            diagnostics.append(trace)
        underlying = replace(provider, trace=trace) if isinstance(provider, WorkersAIProvider) else provider
        observed = _ObservedProvider(underlying, trace)
        stage = "claim"
        try:
            if attempts_before >= MAX_TRANSLATION_ATTEMPTS:
                raise ValueError("Maksimalt antall behandlingsforsøk etter avbrutt kjøring")
            downloader = fetcher
            if downloader is None:
                from workers import fetch

                downloader = fetch
            stage = "download"
            try:
                metadata = json.loads(row.get("metadata_json") or "{}")
            except (TypeError, ValueError):
                metadata = {}
            if not isinstance(metadata, dict):
                metadata = {}
            campaign_key, expected_pdf = recovery_source_digest(metadata)
            if campaign_key:
                trace["recovery_source_marker"] = campaign_key
            # Reuse the exact verified mirror for CVM campaign documents.
            # A later upstream response may not have identical transport bytes.
            if expected_pdf and row.get("source_code") == "CVM":
                from bemobi_translation_mirror import read_translation_mirror
                payload = await read_translation_mirror(
                    bucket, str(row["url"]), delivery=str(row.get("published_at") or "") or None)
            else:
                payload = await _download_original(str(row["url"]), bucket, downloader, trace=trace,
                                                   delivery=str(row.get("published_at") or "") or None,
                                                   document_id=document_id)
            stage = "deduplication"
            content_hash = hashlib.sha256(payload).hexdigest()
            if expected_pdf:
                trace["recovery_source_hash"] = "match" if content_hash == expected_pdf else "mismatch"
                if content_hash != expected_pdf:
                    raise ValueError("PDF avviker fra verifisert kampanjekilde")
            # Metadata-row digest is an ingestion identity, not a PDF hash.
            # Keep it intact; translated_pdf_key retains the actual PDF digest.
            stored_hash = content_hash
            if (row.get("source_code") == "CVM"
                    and metadata.get("hash_scope") == "CVM_IPE_METADATA_ROW"
                    and isinstance(row.get("content_sha256"), str)
                    and re.fullmatch(r"[0-9a-f]{64}", row["content_sha256"])):
                stored_hash = row["content_sha256"]
            pdf_key = translated_object_key(content_hash)
            revision_key = translated_object_key(content_hash, percent_revision=True)
            duplicate = await repository.first(
                """SELECT original_language, extraction_status, summary_status,
                          norwegian_title, norwegian_summary, translated_pdf_key,
                          translator_model, translator_version, translation_character_count
                   FROM source_documents
                   WHERE translated_pdf_key IN (?,?) AND translation_status='READY' AND id<>?
                     AND summary_status='READY' AND norwegian_summary IS NOT NULL
                   ORDER BY translated_pdf_key=? DESC, id DESC LIMIT 1""",
                (pdf_key, revision_key, document_id, revision_key),
            )
            if duplicate:
                # Never propagate a missing or structurally unreadable READY object.
                try:
                    from bemobi_cvm_mirror import _read
                    existing_pdf = await _read(bucket, duplicate["translated_pdf_key"], MAX_PDF_BYTES)
                    if (not str(duplicate.get("norwegian_summary") or "").strip()
                            or not verified_duplicate_pdf(
                                extract_pdf_text(payload), existing_pdf,
                                str(row.get("published_at") or ""))):
                        duplicate = None
                        trace["duplicate_pdf_validation"] = "rejected"
                    else:
                        trace["duplicate_pdf_validation"] = "verified"
                except Exception:
                    duplicate = None
            if duplicate:
                await repository.run(
                    """UPDATE source_documents SET content_sha256=?, original_language=?,
                       extraction_status=?, translation_status='READY', summary_status=?,
                       norwegian_title=?, norwegian_summary=?, translated_pdf_key=?,
                       translator_model=?, translator_version=?, translation_character_count=?,
                       translation_error=NULL,
                       translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?""",
                    (
                        stored_hash,
                        duplicate.get("original_language"),
                        duplicate.get("extraction_status"),
                        duplicate.get("summary_status"),
                        duplicate.get("norwegian_title"),
                        duplicate.get("norwegian_summary"),
                        duplicate.get("translated_pdf_key"),
                        duplicate.get("translator_model"),
                        duplicate.get("translator_version"),
                        duplicate.get("translation_character_count"),
                        document_id,
                    ),
                )
                trace.update(stage="deduplication", outcome="reused")
                print(f"bemobi_translation ready document_id={document_id} reused=true")
                completed += 1
                continue
            stage = "pdf_extraction"
            text = extract_pdf_text(payload)
            if len(re.sub(r"\s+", "", text)) < 80:
                raise ValueError("PDF-en mangler lesbar tekst og krever OCR")
            language = detect_language(text)
            if language == "unknown":
                raise ValueError("Dokumentspråket kunne ikke identifiseres sikkert")
            if language == "nb":
                await repository.run(
                    """UPDATE source_documents SET original_language=?, extraction_status='READY',
                       translation_status='NOT_REQUIRED', summary_status='NOT_REQUIRED',
                       translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?""",
                    (language, document_id),
                )
                trace.update(stage="pdf_extraction", outcome="not_required")
                completed += 1
                continue
            stage = "translation"
            chunks = stable_chunks(text)
            trace["source_characters"] = len(text)
            trace["source_chunks"] = len(chunks)
            # Do not spend AI calls or reuse part checkpoints on an invalid split.
            joined_source = "\n\n".join(chunk for _, chunk in chunks)
            if _ordered_normalized_values(text) != _ordered_normalized_values(joined_source):
                trace["source_value_split_mismatch"] = 1
                trace["value_missing_count"] = len(validate_preserved_values(text, joined_source))
                raise ValueError("Tallrekkefølgen kan ikke bevares ved tekstoppdeling")
            if len(chunks) > MAX_DOCUMENT_CHUNKS:
                trace["translation_limit"] = "max_document_chunks"
                raise ValueError("Dokumentet overskrider sikker behandlingsgrense")
            identity = _checkpoint_identity(content_hash, text, provider.model)
            full_translation = await _read_translation_checkpoint(bucket, identity, text)
            trace["translation_checkpoint"] = "reused" if full_translation is not None else "miss"
            if full_translation is None:
                stage = "value_validation"
                full_translation = await _translate_document_parts(bucket, identity, chunks, observed, trace)
                if full_translation is None:
                    # A successful bounded batch is progress, not a failed attempt.
                    # Preserve the prior failure count and let the regular queue resume.
                    await repository.run(
                        """UPDATE source_documents SET translation_status='PENDING',
                           translation_attempts=translation_attempts-1, translation_error=NULL,
                           translation_processed_at=NULL
                           WHERE id=? AND translation_status='PROCESSING'
                             AND translation_attempts=?""",
                        (document_id, attempts_before + 1),
                    )
                    trace.update(stage="translation", outcome="progress")
                    deferred += 1
                    continue
            stage = "value_validation"
            full_translation = reconcile_percentage_words(text, full_translation)
            missing = validate_preserved_values(text, full_translation)
            if missing:
                trace["value_missing_count"] = len(missing)
                raise ValuePreservationError(len(missing))
            if not numeric_occurrences_match(text, full_translation):
                raise NumericOccurrenceError("Tallforekomster kunne ikke verifiseres")
            if trace["translation_checkpoint"] != "reused":
                try:
                    await _write_translation_checkpoint(bucket, identity, full_translation)
                    trace["translation_checkpoint"] = "saved"
                except Exception:
                    # Storage failure must not prevent normal successful publication.
                    trace["translation_checkpoint"] = "write_failed"
            stage = "summary"
            title, norwegian_summary = await _summarize_document(
                observed, text, bucket=bucket, identity=identity, trace=trace,
            )
            stage = "archive"
            key = pdf_key
            pdf = render_norwegian_pdf(
                title, str(row.get("published_at") or ""), full_translation
            )
            await archive_verified_translation(
                bucket, key, text, str(row.get("published_at") or ""), pdf
            )
            trace["pdf_readback"] = "verified"
            stage = "database_write"
            await repository.run(
                """UPDATE source_documents SET content_sha256=?, original_language=?,
                   extraction_status='READY', translation_status='READY', summary_status='READY',
                   norwegian_title=?, norwegian_summary=?, translated_pdf_key=?, translation_error=NULL,
                   translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
                   translator_model=?, translator_version=?, translation_character_count=? WHERE id=?""",
                (
                    stored_hash,
                    language,
                    title,
                    norwegian_summary,
                    key,
                    provider.model,
                    TRANSLATOR_VERSION,
                    len(text),
                    document_id,
                ),
            )
            trace.update(stage="database_write", outcome="ready")
            print(f"bemobi_translation ready document_id={document_id}")
            completed += 1
        except Exception as exc:
            # Store stage and exception class; raw diagnostic stays private in D1.
            trace.update(stage=stage, outcome="error")
            if isinstance(exc, WorkersAIError):
                if stage == "value_validation":
                    stage = "translation"
                    trace["stage"] = stage
                trace["ai_error"] = _ai_error_info(exc)
                # A stable, redacted marker makes the error queryable without raw provider messages.
                reason = f"{stage}:WorkersAIError: ai_category={exc.category}; ai_code={exc.code or 0}; ai_http={exc.http or 0}"
            elif isinstance(exc, SummaryFormatError):
                trace["summary_error"] = exc.code
                reason = f"{stage}:SummaryFormatError: summary_code={exc.code}"
            else:
                reason = f"{stage}:{type(exc).__name__}: {str(exc)[:240]}"
            if ((_is_retryable_external_error(exc) or isinstance(exc, SummaryFormatError))
                    and attempts_before + 1 < MAX_TRANSLATION_ATTEMPTS):
                await repository.run(
                    """UPDATE source_documents SET extraction_status=COALESCE(extraction_status,'PENDING'),
                       translation_status='PENDING', summary_status='PENDING', translation_error=?,
                       translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?""",
                    (reason, document_id),
                )
            else:
                await repository.run(
                    """UPDATE source_documents SET extraction_status=COALESCE(extraction_status,'FAILED'),
                       translation_status='FAILED', summary_status='FAILED', translation_error=?,
                       translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?""",
                    (reason, document_id),
                )
            print(
                f"bemobi_translation failed document_id={document_id} stage={stage} type={type(exc).__name__}"
            )
            failed += 1
            if isinstance(exc, WorkersAIError) and exc.category in {
                "quota", "capacity", "timeout", "provider_error", "binding_error",
                "account_access", "model_unavailable", "invalid_request",
            }:
                # A provider-wide failure must not consume the rest of the batch.
                break
    return {"selected": len(rows), "completed": completed, "failed": failed,
            **({"deferred": deferred} if deferred else {})}


async def translation_queue_health(repository: Any) -> dict[str, Any]:
    """Distinguish planned historical work from real errors and missed deadlines."""
    row = await repository.first(
        """WITH queue AS (
            SELECT translation_status, translation_attempts, translation_processed_at,
                   translation_error, published_at,
                   CASE WHEN json_valid(sd.metadata_json)
                        THEN json_extract(sd.metadata_json,'$.translation_backfill_queued_at')
                        ELSE NULL END AS staged_at
            FROM source_documents sd JOIN sources s ON s.id=sd.source_id
            WHERE s.code IN ('CVM','BEMOBI_IR')
        ), classified AS (
            SELECT *,
                   CASE WHEN julianday(staged_at) IS NOT NULL
                             AND julianday(staged_at)<=julianday('now')
                        THEN julianday(staged_at) ELSE NULL END AS staged_day
            FROM queue
        )
        SELECT
           SUM(CASE WHEN translation_status='PENDING' THEN 1 ELSE 0 END) AS pending,
           SUM(CASE WHEN translation_status='PROCESSING' THEN 1 ELSE 0 END) AS processing,
           SUM(CASE WHEN translation_status='FAILED' THEN 1 ELSE 0 END) AS failed,
           SUM(CASE WHEN translation_status='FAILED' AND translation_attempts>=3 THEN 1 ELSE 0 END) AS exhausted,
           SUM(CASE WHEN translation_status='PENDING'
                         AND COALESCE(trim(translation_error),'')<>'' THEN 1 ELSE 0 END) AS retry_pending,
           SUM(CASE WHEN translation_status='PENDING' AND staged_day IS NOT NULL
                         AND staged_day>=julianday('now','-24 hours')
                         AND COALESCE(trim(translation_error),'')=''
                    THEN 1 ELSE 0 END) AS historical_pending,
           SUM(CASE WHEN (translation_status='PENDING' AND
                         (CASE WHEN staged_day IS NOT NULL
                               THEN staged_day<julianday('now','-24 hours')
                               ELSE substr(published_at,1,10)<date('now','-1 day') END))
                     OR (translation_status='PROCESSING'
                         AND (translation_processed_at IS NULL OR translation_processed_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')))
                     THEN 1 ELSE 0 END) AS overdue
            FROM classified""",
        (),
    ) or {}
    return {key: int(row.get(key) or 0) for key in
            ("pending", "processing", "failed", "exhausted", "overdue",
             "historical_pending", "retry_pending")}


async def probe_workers_ai(provider: WorkersAIProvider) -> dict[str, Any]:
    """Synthetic Portuguese text; no financial PDF, DB writes or document claim."""
    trace = {"ai_binding_calls": 0}
    test_provider = replace(provider, trace=trace, max_output_tokens=128)
    try:
        response = await test_provider.complete(
            "Oversett til norsk bokmål. Bevar tallet. Returner kun oversettelsen.",
            "A empresa tem 123 ações.",
        )
        if "123" not in response or "aksj" not in response.casefold():
            raise WorkersAIError("probe_validation", detail="AI-testen ga ikke forventet norsk tekst")
        return {"status": "ok", "binding_calls": trace["ai_binding_calls"]}
    except Exception as exc:
        return {"status": "error", "binding_calls": trace["ai_binding_calls"],
                "error": _ai_error_info(exc)}


RECOVERY_ERROR_KINDS = frozenset({
    "missing_column", "missing_table", "sql_syntax", "sql_binding",
    "invalid_json", "not_authorized", "constraint", "database_limit",
    "module_import", "timeout", "http_error", "runtime_error", "other",
})


def recovery_error_kind(exc):
    """Classify a failure without emitting SQL, exception text or credentials."""
    message = str(exc).casefold()
    if isinstance(exc, ImportError):
        return "module_import"
    if isinstance(exc, TimeoutError):
        return "timeout"
    for tokens, kind in (
        (("no such column", "has no column named", "unknown column"), "missing_column"),
        (("no such table",), "missing_table"),
        (("syntax error", "incomplete input", "near "), "sql_syntax"),
        (("binding", "bind parameter", "bind or column index", "parameter count", "wrong number of"), "sql_binding"),
        (("malformed json", "invalid json"), "invalid_json"),
        (("not authorized", "permission denied", "authorization denied"), "not_authorized"),
        (("constraint failed", "constraint violation"), "constraint"),
        (("too many sql variables", "too many subqueries", "too many rows", "query limit", "statement too long", "too complex", "like or glob pattern", "like pattern", "glob pattern"), "database_limit"),
    ):
        if any(token in message for token in tokens):
            return kind
    if type(exc).__name__ == "HTTPError":
        return "http_error"
    return "runtime_error" if isinstance(exc, RuntimeError) else "other"


async def run_translation_queue(repository: Any, bucket: Any, provider: TranslationProvider | None,
                                *, limit: int = 3) -> dict[str, Any]:
    if provider is None or bucket is None:
        return {"status": "partial", "reason": "AI- eller dokumentlagerbinding mangler",
                "non_critical": True, "queue": await translation_queue_health(repository)}
    probe = None
    if isinstance(provider, WorkersAIProvider):
        # Probe only if a document is due; avoid needless calls to an empty/delayed queue.
        due = await repository.first(
            f"""SELECT sd.id FROM source_documents sd JOIN sources s ON s.id=sd.source_id
                WHERE s.code IN ('CVM','BEMOBI_IR') AND {_ELIGIBLE} LIMIT 1""", ()
        )
        if due:
            probe = await probe_workers_ai(provider)
            if probe["status"] != "ok":
                return {"status": "partial", "non_critical": True, "model": provider.model,
                        "selected": 0, "completed": 0, "failed": 0, "diagnostics": [],
                        "ai_probe": probe, "queue": await translation_queue_health(repository),
                        "reason": "AI-produksjonstest feilet; dokumentforsøk ikke brukt"}
    diagnostics: list[dict[str, Any]] = []
    recovery = None
    # Reserve one existing queue slot for verified historical recovery when
    # there is no active retry/processing claim. The campaign SELECT and CAS
    # both enforce BUSY, and the usual queue handles the actual claim.
    # Do not wait for every untouched backfill row to disappear: that can
    # indefinitely starve the known defects as new documents keep arriving.
    if isinstance(provider, WorkersAIProvider):
        stage = "import"
        try:
            from bemobi_translation_recovery import requeue_one_verified_failure, requeue_one_verified_ready
            stage = "campaign"
            # Even an idle invocation must pass the real AI probe before it
            # changes an exhausted/READY row; no claim on provider failure.
            if probe is None:
                from bemobi_translation_recovery import (
                    SELECT_SQL, READY_SELECT_SQL, UNICODE_292_SELECT, unicode_292_retry_open,
                    NUMERIC_1207_SELECT, numeric_1207_retry_open,
                    HASH_1475_SELECT, hash_1475_retry_open,
                    BATCH_1475_SELECT, batch_1475_retry_open,
                    EDGE_1475_SELECT, edge_1475_retry_open,
                    FORMAT_1475_SELECT, format_1475_retry_open,
                    TEXT_ONLY_SELECT, text_only_retry_open,
                    FORMAT_1612_SELECT, TERMS_250_SELECT, POST_1295_252_SELECT, format_1612_retry_open,
                    TIMEOUT_253_SELECT, timeout_253_retry_open, FRAGMENT_SELECT,
                )
                candidates = await repository.all(READY_SELECT_SQL, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and unicode_292_retry_open():
                    candidates = await repository.all(UNICODE_292_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and numeric_1207_retry_open():
                    candidates = await repository.all(NUMERIC_1207_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and hash_1475_retry_open():
                    candidates = await repository.all(HASH_1475_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and batch_1475_retry_open():
                    candidates = await repository.all(BATCH_1475_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and edge_1475_retry_open():
                    candidates = await repository.all(EDGE_1475_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and format_1475_retry_open():
                    candidates = await repository.all(FORMAT_1475_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and text_only_retry_open():
                    candidates = await repository.all(TEXT_ONLY_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and format_1612_retry_open():
                    candidates = await repository.all(FRAGMENT_SELECT, ())
                    if not candidates:
                        candidates = await repository.all(TERMS_250_SELECT, ())
                    if not candidates:
                        candidates = await repository.all(FORMAT_1612_SELECT, ())
                    if not candidates:
                        candidates = await repository.all(POST_1295_252_SELECT, ())
                if not candidates and provider.model == DEFAULT_WORKERS_AI_MODEL and timeout_253_retry_open():
                    candidates = await repository.all(TIMEOUT_253_SELECT, ())
                if not candidates:
                    candidates = await repository.all(SELECT_SQL, (TRANSLATION_ATTEMPT_POLICY,))
                if candidates:
                    probe = await probe_workers_ai(provider)
            if probe is not None and probe["status"] == "ok":
                recovery = await requeue_one_verified_ready(repository, bucket, provider)
                if recovery is None:
                    recovery = await requeue_one_verified_failure(repository, bucket, provider)
            elif probe is not None:
                return {"status": "partial", "non_critical": True, "model": provider.model,
                        "selected": 0, "completed": 0, "failed": 0, "diagnostics": [],
                        "ai_probe": probe, "queue": await translation_queue_health(repository),
                        "reason": "AI-produksjonstest feilet; dokumentforsøk ikke brukt"}
        except Exception as exc:
            recovery = {"status": "unavailable", "stage": stage,
                        "error_kind": recovery_error_kind(exc)}
    # Verification already fetched and parsed a large PDF. Leave the durable
    # PENDING row for the next regular tick with a fresh execution budget.
    staged = (recovery and recovery.get("status") == "requeued"
              and recovery.get("kind") in {"format_retry_1612", "resume_250", "terms_retry_250", "post_1295_retry_252", "timeout_resume_253", "fragment_resume_983"})
    if staged:
        result = {"selected": 0, "completed": 0, "failed": 0}
    else:
        result = await process_pending_translations(repository, bucket, provider, limit=limit, diagnostics=diagnostics)
    # Diagnose kun når ordinær oversettelse ikke har valgt dokumenter.
    # Engangsmarkøren i runtime_state hindrer gjentatte AI-kall.
    edge_probe = None
    budget_probe = None
    frame_probe = None
    progress_probe = None
    revision = None
    if isinstance(provider, WorkersAIProvider) and result["selected"] == 0 and recovery is None:
        try:
            from bemobi_1475_edge_probe import run_edge_probe, run_budget_probe
            edge_probe = await run_edge_probe(repository, bucket, provider)
            if edge_probe is None:
                budget_probe = await run_budget_probe(repository, bucket, provider)
        except Exception:
            edge_probe = {"status": "unavailable"}
        if edge_probe is None and budget_probe is None:
            try:
                from bemobi_252_frame_probe import run_252_frame_probe
                frame_probe = await run_252_frame_probe(repository, bucket, provider)
            except Exception:
                frame_probe = {"status": "unavailable"}
        if edge_probe is None and budget_probe is None and frame_probe is None:
            try:
                from bemobi_1475_revision import publish_verified_revision
                revision = await publish_verified_revision(repository, bucket)
            except Exception as exc:
                revision = {"status": "unavailable", "error_kind": recovery_error_kind(exc)}
        if edge_probe is None and budget_probe is None and frame_probe is None and revision is None:
            try:
                from bemobi_253_progress_probe import run_253_progress_probe
                progress_probe = await run_253_progress_probe(repository, bucket, provider)
            except Exception:
                progress_probe = {"status": "unavailable"}
    queue = await translation_queue_health(repository)
    warning = bool(queue["failed"] or queue["overdue"] or queue["retry_pending"] or result["failed"])
    return {
        **result, "status": "partial" if warning else "ok", "non_critical": True,
        "model": provider.model,
        "ai_probe": probe or {"status": "not_run"},
        "diagnostics": diagnostics,
        **({"numeric_recovery_campaign": recovery} if recovery is not None else {}),
        **({"percentage_revision_1475": revision} if revision is not None else {}),
        **({"numeric_edge_probe_1475": edge_probe} if edge_probe is not None else {}),
        **({"numeric_budget_probe_1475": budget_probe} if budget_probe is not None else {}),
        **({"numeric_frame_probe_252": frame_probe} if frame_probe is not None else {}),
        **({"numeric_progress_probe_253": progress_probe} if progress_probe is not None else {}),
        "queue": queue,
        **({"reason": f"{queue['failed']} feilet ({queue['exhausted']} uten flere automatiske forsøk), "
                      f"{queue['overdue']} forsinket, {queue['retry_pending']} venter på nytt forsøk etter feil, "
                      f"{result['failed']} feil i denne kjøringen"} if warning else {}),
    }


async def queue_translation_backfill(
    repository: Any,
    *,
    document_id: int | None = None,
    after: str | None = None,
    limit: int = 10,
) -> int:
    conditions = [
        "s.code IN ('CVM','BEMOBI_IR')",
        "COALESCE(sd.translation_status,'') NOT IN ('READY','PROCESSING')",
    ]
    parameters: list[Any] = []
    if document_id is not None:
        conditions.append("sd.id=?")
        parameters.append(document_id)
    if after is not None:
        conditions.append("substr(sd.published_at,1,10)>=?")
        parameters.append(after)
    parameters.append(max(1, min(limit, 100)))
    rows = await repository.all(
        f"SELECT sd.id FROM source_documents sd JOIN sources s ON s.id=sd.source_id WHERE {' AND '.join(conditions)} ORDER BY sd.id DESC LIMIT ?",
        tuple(parameters),
    )
    document_ids = tuple(int(row["id"]) for row in rows)
    if document_ids:
        placeholders = ",".join("?" for _ in document_ids)
        await repository.run(
            f"""UPDATE source_documents
                SET translation_status='PENDING', translation_error=NULL, translation_attempts=0
                WHERE id IN ({placeholders})""",
            document_ids,
        )
    for document_id in document_ids:
        print(f"bemobi_translation queued document_id={document_id}")
    return len(rows)
