"""One-shot native Workers AI replay of three previously observed value failures.

No source document updates, no translation checkpoint writes, no new credentials.
A durable per-document claim prevents repeat calls even after interruption.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
import re

from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, WorkersAIProvider, WorkersAIError,
    _VALUE_RE, _protected_value_input, _restore_protected_values,
    _split_for_value_recovery, _translate_protected_values, _translate_immutable_value_rows,
    extract_pdf_text, stable_chunks, validate_preserved_values,
)
from bemobi_translation_mirror import read_translation_mirror

# Exact observed terminal failures from 46417961329. No other parts are replayed.
REPLAY_PARTS = {292: ("chunk-0007-1-1", 28064, 8),
                287: ("chunk-0001-1-1", 5875, 2),
                7536: ("chunk-0001-1-1", 6003, 2)}
MARKER_RE = re.compile(r"ZXQVALUE[A-Z]{4}QXZ")


def replay_leaf(document_id, source):
    target, characters, count = REPLAY_PARTS[document_id]
    chunks = dict(stable_chunks(source))
    if len(source) != characters or len(chunks) != count:
        return None
    leaf = chunks.get(target[:10])
    for side in target[11:].split("-"):
        if leaf is None or side not in {"1", "2"}:
            return None
        parts = _split_for_value_recovery(leaf)
        if parts is None:
            return None
        leaf = parts[int(side)-1]
    return leaf


def marker_diagnostic(original, response):
    masked, values = _protected_value_input(original)
    expected, observed = MARKER_RE.findall(masked), MARKER_RE.findall(response)
    from collections import Counter
    missing = sum((Counter(expected) - Counter(observed)).values())
    extra = sum((Counter(observed) - Counter(expected)).values())
    def groups(value):
        return [m for line in value.splitlines() if (m := MARKER_RE.findall(line))]
    remainder = MARKER_RE.sub("", response)
    restored = _restore_protected_values(response, values)
    def ordered(value):
        return [re.sub(r"\s+", "", v).casefold() for v in _VALUE_RE.findall(value)]
    return {
        "markers_expected": len(expected), "markers_observed": len(observed),
        "markers_missing": missing, "markers_extra": extra,
        "marker_order_equal": expected == observed,
        "marker_rows_equal": groups(masked) == groups(response),
        "unmasked_values": len(_VALUE_RE.findall(remainder)),
        "corrupted_marker_fragment": "ZXQVALUE" in remainder.upper() or "QXZ" in remainder.upper(),
        "restoration_possible": restored is not None,
        "restored_values_equal": restored is not None and ordered(restored) == ordered(original),
        "restored_missing_values": len(validate_preserved_values(original, restored)) if restored is not None else None,
    }


async def replay_one(provider, leaf):
    class Observed:
        response = None
        async def complete(self, instruction, text):
            self.response = await provider.complete(instruction, text)
            return self.response
    observed = Observed()
    translated = await _translate_protected_values(observed, leaf)
    if observed.response is None:
        return {"replay": "no_response"}
    return {"replay": "model_response", "accepted": translated is not None,
            **marker_diagnostic(leaf, observed.response)}



async def replay_immutable_one(provider, leaf):
    """Exercise the real immutable-row path, without persisting source or output."""
    trace = {}
    calls = 0

    class Observed:
        async def complete(self, instruction, text):
            nonlocal calls
            if calls:
                raise RuntimeError("Replay call budget exhausted")
            calls += 1
            return await provider.complete(instruction, text)

    translated = await _translate_immutable_value_rows(Observed(), leaf, trace)
    return {"replay": "immutable_row_result", "accepted": translated is not None,
            "calls": calls, "numeric_rows": sum(bool(_VALUE_RE.search(line)) for line in leaf.splitlines()),
            "immutable_row_rejection": trace.get("immutable_row_rejection"),
            **({"immutable_json_envelope": trace["immutable_json_envelope"]}
               if "immutable_json_envelope" in trace else {})}


PREFIX = "bemobi_value_replay_native_v1:"
IMMUTABLE_PREVIOUS_PREFIX = "bemobi_value_replay_immutable_v2:"
IMMUTABLE_PREFIX = "bemobi_value_replay_immutable_v3:"
IMMUTABLE_EXPIRES = datetime(2026, 12, 7, tzinfo=timezone.utc)
IMMUTABLE_REJECTIONS = frozenset({
    "source_ineligible", "segment_limit", "payload_limit", "response_shape",
    "invalid_json", "invalid_json_fence", "duplicate_json_key", "json_extra_data",
    "key_mismatch", "fragment_type", "fragment_content",
    "row_values_mismatch", "ordered_values_mismatch", "financial_signature_mismatch",
    "missing_values", "parent_table_signature_mismatch",
})
# A temporary diagnostic, not permanent work on every refresh.
EXPIRES = datetime(2026, 12, 4, tzinfo=timezone.utc)
EXPECTED_DATES = {292: "2026-08-12", 287: "2026-08-12", 7536: "2026-11-12"}
EXPECTED_MISSING = {292: 2, 287: 7, 7536: 8}
EXPECTED_LEAF = {292: (895, 20), 287: (805, 15), 7536: (814, 16)}
SELECT_SQL = """
SELECT sd.id AS document_id, sd.url, substr(sd.published_at,1,10) AS delivery,
       sd.translation_error AS error
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
LEFT JOIN runtime_state rs ON rs.key=? || CAST(sd.id AS TEXT)
WHERE s.code='CVM' AND sd.id IN (292,287,7536)
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND rs.key IS NULL
ORDER BY sd.id LIMIT 3
"""
CLAIM_SQL = """
INSERT INTO runtime_state(key,value,updated_at)
VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
ON CONFLICT(key) DO NOTHING
"""
RESULT_SQL = """
UPDATE runtime_state SET value=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
WHERE key=? AND value=?
"""
REPLAY_STATUSES = {"claimed", "model_response", "no_response", "source_shape_mismatch",
                   "source_unavailable", "ai_unavailable", "unavailable", "immutable_row_result"}
AI_CATEGORIES = {"timeout", "quota", "capacity", "account_access", "model_unavailable",
                 "request_too_large", "invalid_request", "provider_error", "binding_error",
                 "invalid_response", "truncated", "empty_response", "probe_validation", "unknown"}
COUNTERS = ("markers_expected","markers_observed","markers_missing","markers_extra",
            "unmasked_values","restored_missing_values", "calls", "numeric_rows")
FLAGS = ("accepted","marker_order_equal","marker_rows_equal","corrupted_marker_fragment",
         "restoration_possible","restored_values_equal","identity_roundtrip")


def safe_replay_result(value):
    """Only fixed enums, bounded counters and booleans can leave runtime_state."""
    if not isinstance(value, dict) or value.get("replay") not in REPLAY_STATUSES:
        return {"replay": "unavailable"}
    result = {"replay": value["replay"]}
    for key in COUNTERS:
        if type(value.get(key)) is int and 0 <= value[key] <= 10000:
            result[key] = value[key]
    for key in FLAGS:
        if type(value.get(key)) is bool:
            result[key] = value[key]
    rejection = value.get("immutable_row_rejection")
    if isinstance(rejection, str) and rejection in IMMUTABLE_REJECTIONS:
        result["immutable_row_rejection"] = rejection
    envelope = value.get("immutable_json_envelope")
    if isinstance(envelope, str) and envelope in ("plain", "fenced"):
        result["immutable_json_envelope"] = envelope
    if value.get("category") in AI_CATEGORIES:
        result["category"] = value["category"]
    if type(value.get("http")) is int and 400 <= value["http"] <= 599:
        result["http"] = value["http"]
    return result


async def run_native_value_replay(repository, bucket, provider, *, now=None, immutable=False):
    """At most one replay per queue invocation, and one per fixed document per diagnostic."""
    prefix = IMMUTABLE_PREFIX if immutable else PREFIX
    expires = IMMUTABLE_EXPIRES if immutable else EXPIRES
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or (now or datetime.now(timezone.utc)) >= expires):
        return None
    rows = await repository.all(SELECT_SQL, (prefix,))
    for row in rows:
        document_id = row.get("document_id")
        if document_id not in REPLAY_PARTS or row.get("delivery") != EXPECTED_DATES[document_id]:
            continue
        error = row.get("error")
        match = re.search(r"verdikontroll feilet \((\d{1,6}) mangler\)", error or "")
        if not match or int(match[1]) != EXPECTED_MISSING[document_id]:
            continue
        key = prefix + str(document_id)
        claim = json.dumps({"replay": "claimed"}, sort_keys=True)
        claimed = await repository.run(CLAIM_SQL, (key, claim))
        meta = getattr(claimed, "meta", None)
        if meta is None or int(getattr(meta, "changes", 0)) != 1:
            continue
        result = {"replay": "source_unavailable"}
        try:
            raw = await read_translation_mirror(bucket, row["url"], delivery=row["delivery"])
            leaf = replay_leaf(document_id, extract_pdf_text(raw))
            result = {"replay": "source_shape_mismatch"}
            if leaf is not None:
                masked, values = _protected_value_input(leaf)
                if ((len(leaf), len(values)) == EXPECTED_LEAF[document_id]
                        and _restore_protected_values(masked, values) == leaf):
                    # Existing native binding, one call at most; no publication.
                    replay = replay_immutable_one if immutable else replay_one
                    result = await asyncio.wait_for(replay(provider, leaf), timeout=30)
        except WorkersAIError as exc:
            result = {"replay": "ai_unavailable", "category": exc.category, "http": exc.http}
        except TimeoutError:
            result = {"replay": "ai_unavailable", "category": "timeout"}
        except Exception:
            # No raw exception, provider output, or source text in diagnostic state.
            pass
        safe = safe_replay_result(result)
        await repository.run(RESULT_SQL, (json.dumps(safe, sort_keys=True), key, claim))
        return {"document_id": document_id, **safe}
    return None
