"""Engangsdiagnose av blokk 0002 etter gjentatt feil i dokument 1475.

Bruker eksisterende AI-binding og verifisert original. Ingen dokumentstatus,
oversettelsesfiler eller sjekkpunkter endres. Kun faste diagnosefelt lagres.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone

from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, WorkersAIProvider, _VALUE_RE,
    extract_pdf_text, stable_chunks, recovery_source_digest,
)
from bemobi_financial_rows import financial_row_signature
from bemobi_numeric_recovery import recover_numeric_text, EDGE_CLASSES, BATCH_FAILURE_DETAILS, MAX_CALLS
from bemobi_translation_mirror import read_translation_mirror

KEY = "bemobi_1475_edge_probe_punctuation_v2"
PREVIOUS_KEY = "bemobi_1475_edge_probe_1231"
EXPIRES = datetime(2026, 12, 23, tzinfo=timezone.utc)
SELECT = """
SELECT sd.url, sd.metadata_json
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE sd.id=1475 AND s.code='CVM' AND sd.document_type='CVM_IPE_METADATA'
 AND substr(sd.published_at,1,10)='2026-08-27'
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND sd.translation_processed_at='2026-12-12T14:32:31.431Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_type(sd.metadata_json,'$.translation_edge_retry_1475')='object'
 ELSE 0 END
 AND NOT EXISTS (SELECT 1 FROM runtime_state WHERE key=?)
 AND EXISTS (SELECT 1 FROM runtime_state WHERE key=?
   AND CASE WHEN json_valid(value) THEN
     json_extract(value,'$.status')='rejected'
     AND json_extract(value,'$.numeric_edge_first_class')='letter'
     AND json_extract(value,'$.numeric_edge_last_class')='punctuation'
     AND json_extract(value,'$.numeric_recovery_batch_detail')='fragment_nonalpha_edge'
   ELSE 0 END)
 AND NOT EXISTS (SELECT 1 FROM source_documents active JOIN sources src ON src.id=active.source_id
   WHERE src.code IN ('CVM','BEMOBI_IR') AND active.translation_status IN ('PENDING','PROCESSING'))
LIMIT 1
"""
CLAIM = """
INSERT INTO runtime_state(key,value,updated_at)
VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
ON CONFLICT(key) DO NOTHING
"""
SAVE = """
UPDATE runtime_state SET value=?,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
WHERE key=? AND value=?
"""
STATUSES = frozenset({"claimed", "accepted", "rejected", "timeout", "unavailable",
                      "source_mismatch", "source_unavailable"})


def safe_result(value):
    if not isinstance(value, dict) or value.get("status") not in STATUSES:
        return {"status": "unavailable"}
    result = {"status": value["status"]}
    if type(value.get("calls")) is int and 0 <= value["calls"] <= MAX_CALLS:
        result["calls"] = value["calls"]
    for key in ("numeric_edge_first_class", "numeric_edge_last_class"):
        if isinstance(value.get(key), str) and value[key] in EDGE_CLASSES:
            result[key] = value[key]
    detail = value.get("numeric_recovery_batch_detail")
    if isinstance(detail, str) and detail in BATCH_FAILURE_DETAILS:
        result["numeric_recovery_batch_detail"] = detail
    if value.get("numeric_recovery_batch_phase") in ("batch", "single_text", "single_json", "split"):
        result["numeric_recovery_batch_phase"] = value["numeric_recovery_batch_phase"]
    return result


async def probe_block(provider, block):
    trace = {}
    try:
        translated = await asyncio.wait_for(recover_numeric_text(
            provider, block, value_pattern=_VALUE_RE, row_signature=financial_row_signature,
            trace=trace), timeout=45)
        status = "accepted" if translated is not None else "rejected"
    except TimeoutError:
        status = "timeout"
    except Exception:
        status = "unavailable"
    return safe_result({**trace, "status": status, "calls": trace.get("numeric_recovery_calls", 0)})


async def run_edge_probe(repository, bucket, provider, *, now=None):
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or (now or datetime.now(timezone.utc)) >= EXPIRES):
        return None
    rows = await repository.all(SELECT, (KEY, PREVIOUS_KEY))
    if len(rows) != 1:
        return None
    row = rows[0]
    # Ingen AI-kall uten kontrollert kilde, eksakt dokumentform og atomisk engangskrav.
    try:
        marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
        if marker != "translation_edge_retry_1475":
            return None
        raw = await read_translation_mirror(bucket, row["url"], delivery="2026-08-27")
        if hashlib.sha256(raw).hexdigest() != digest:
            return None
        source = extract_pdf_text(raw)
        chunks = stable_chunks(source)
        block = dict(chunks).get("chunk-0002")
        if len(source) != 75519 or len(chunks) != 24 or not block or not _VALUE_RE.search(block):
            return None
    except Exception:
        return None
    claim = json.dumps({"status": "claimed"}, sort_keys=True)
    result = await repository.run(CLAIM, (KEY, claim))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) != 1:
        return None
    safe = await probe_block(provider, block)
    await repository.run(SAVE, (json.dumps(safe, sort_keys=True), KEY, claim))
    return safe


# Ny avgrenset diagnose etter at #1243 kom forbi blokk 0002.
BUDGET_KEY = "bemobi_1475_budget_probe_1243"
BUDGET_SELECT = SELECT.replace(
    "2026-12-12T14:32:31.431Z", "2026-12-12T22:02:47.151Z"
).replace(
    "'$.translation_edge_retry_1475'", "'$.translation_format_retry_1475'"
).replace(
    "json_extract(value,'$.status')='rejected'\n     AND json_extract(value,'$.numeric_edge_first_class')='letter'\n     AND json_extract(value,'$.numeric_edge_last_class')='punctuation'\n     AND json_extract(value,'$.numeric_recovery_batch_detail')='fragment_nonalpha_edge'",
    "json_extract(value,'$.status')='accepted'"
)


async def run_budget_probe(repository, bucket, provider, *, now=None):
    """Undersøk kun blokk 0012; ikke endre dokumentstatus eller publisere tekst."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or (now or datetime.now(timezone.utc)) >= EXPIRES):
        return None
    rows = await repository.all(BUDGET_SELECT, (BUDGET_KEY, KEY))
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
        if marker != "translation_format_retry_1475":
            return None
        raw = await read_translation_mirror(bucket, row["url"], delivery="2026-08-27")
        if hashlib.sha256(raw).hexdigest() != digest:
            return None
        source = extract_pdf_text(raw)
        chunks = stable_chunks(source)
        block = dict(chunks).get("chunk-0012")
        if len(source) != 75519 or len(chunks) != 24 or not block or not _VALUE_RE.search(block):
            return None
    except Exception:
        return None
    claim = json.dumps({"status": "claimed"}, sort_keys=True)
    result = await repository.run(CLAIM, (BUDGET_KEY, claim))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) != 1:
        return None
    safe = await probe_block(provider, block)
    await repository.run(SAVE, (json.dumps(safe, sort_keys=True), BUDGET_KEY, claim))
    return safe
