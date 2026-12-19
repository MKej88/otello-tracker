"""Bounded one-shot diagnosis of the exact repeated 252 incident.

Only safe enum metadata is persisted. Never change a document, queue row,
checkpoint or PDF, and never record or expose model output or source text.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone

from bemobi_1475_edge_probe import SAVE, safe_result
from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, WorkersAIProvider, _VALUE_RE, extract_pdf_text,
    recovery_source_digest, stable_chunks,
)
from bemobi_financial_rows import financial_row_signature
from bemobi_numeric_recovery import EDGE_CLASSES, recover_numeric_text
from bemobi_translation_mirror import read_translation_mirror

KEY = "bemobi_252_frame_probe_983"
EXPIRES = datetime(2026, 12, 24, tzinfo=timezone.utc)
SELECT = """
SELECT sd.url, sd.metadata_json
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE sd.id=252 AND s.code='CVM' AND sd.document_type='CVM_IPE_METADATA'
 AND substr(sd.published_at,1,10)='2025-08-14'
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND sd.translation_processed_at='2026-12-19T13:32:09.985Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_type(sd.metadata_json,'$.translation_post_1295_retry_252')='object'
 ELSE 0 END
 AND NOT EXISTS (SELECT 1 FROM runtime_state WHERE key=?)
 AND NOT EXISTS (SELECT 1 FROM source_documents active JOIN sources src ON src.id=active.source_id
   WHERE src.code IN ('CVM','BEMOBI_IR') AND active.translation_status IN ('PENDING','PROCESSING'))
LIMIT 1
"""

CLAIM = """
INSERT INTO runtime_state(key,value,updated_at)
SELECT ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now')
FROM (""" + SELECT + """) AS current_row
WHERE current_row.url=? AND current_row.metadata_json=?
ON CONFLICT(key) DO NOTHING
"""


def safe_frame_result(value):
    result = safe_result(value)
    if not isinstance(value, dict):
        return result
    frame = value.get("numeric_frame_result")
    if frame in ("parse_rejected", "key_mismatch", "marker_rejected", "fragment_rejected", "accepted"):
        result["numeric_frame_result"] = frame
    last = value.get("numeric_frame_last_class")
    if isinstance(last, str) and last in EDGE_CLASSES:
        result["numeric_frame_last_class"] = last
    return result


async def run_252_frame_probe(repository, bucket, provider, *, now=None):
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or (now or datetime.now(timezone.utc)) >= EXPIRES):
        return None
    rows = await repository.all(SELECT, (KEY,))
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
        if marker != "translation_post_1295_retry_252":
            return None
        raw = await read_translation_mirror(bucket, row["url"], delivery="2025-08-14")
        if hashlib.sha256(raw).hexdigest() != digest:
            return None
        source = extract_pdf_text(raw)
        chunks = stable_chunks(source)
        block = dict(chunks).get("chunk-0030")
        if len(source) != 196350 or len(chunks) != 56 or not block or not _VALUE_RE.search(block):
            return None
    except Exception:
        return None
    claim = json.dumps({"status": "claimed"}, sort_keys=True)
    result = await repository.run(CLAIM, (KEY, claim, KEY, row["url"], row["metadata_json"]))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) != 1:
        return None
    trace = {}
    try:
        translated = await asyncio.wait_for(recover_numeric_text(
            provider, block, value_pattern=_VALUE_RE, row_signature=financial_row_signature, trace=trace,
        ), timeout=45)
        status = "accepted" if translated is not None else "rejected"
    except TimeoutError:
        status = "timeout"
    except Exception:
        status = "unavailable"
    safe = safe_frame_result({**trace, "status": status, "calls": trace.get("numeric_recovery_calls", 0)})
    await repository.run(SAVE, (json.dumps(safe, sort_keys=True), KEY, claim))
    return safe
