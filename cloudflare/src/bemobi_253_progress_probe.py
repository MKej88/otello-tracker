"""Try only the next exact verified part of exhausted Bemobi document 253."""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from time import monotonic

from bemobi_cvm_mirror import filing_identity
from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, WorkersAIError, WorkersAIProvider,
    _checkpoint_identity, _ordered_normalized_values, _part_identity,
    _read_numeric_timeout_progress, _read_translation_checkpoint,
    _write_numeric_timeout_progress, _write_translation_checkpoint,
    extract_pdf_text, recovery_source_digest, stable_chunks, translate_text_only_chunk,
)
from bemobi_1475_edge_probe import SAVE
from bemobi_translation_mirror import read_translation_mirror
from bemobi_translation_recovery import BUSY, verified_pdf_hash

TRIAL = "bemobi_253_timeout_progress_v1"
CONTINUATION = "bemobi_253_timeout_progress_v1_resume"
MICROBATCH = "bemobi_253_timeout_progress_v1_microbatch"
STANDARD_DEADLINE = "bemobi_253_timeout_progress_v1_standard_deadline"
EXPIRES = datetime(2026, 12, 24, tzinfo=UTC)
SELECT = """
SELECT sd.url,sd.external_id,sd.metadata_json,sd.content_sha256,sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd
WHERE sd.id=253 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.document_type='CVM_IPE_METADATA' AND substr(sd.published_at,1,10)='2025-11-13'
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND sd.translation_processed_at='2026-12-20T08:02:55.591Z'
 AND instr(sd.translation_error,'translation:WorkersAIError: ai_category=timeout;')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_extract(sd.metadata_json,'$.translation_timeout_resume_253.previous_processed_at')='2026-12-17T17:03:09.909Z'
   AND json_extract(sd.metadata_json,'$.translation_timeout_resume_253.verified_prefix_parts')=12
   AND json_extract(sd.metadata_json,'$.translation_timeout_resume_253.verified_pdf_sha256')
       =json_extract(sd.metadata_json,'$.translation_format_retry_1612.verified_pdf_sha256')
 ELSE 0 END
 AND NOT EXISTS (SELECT 1 FROM runtime_state WHERE key=?)
 AND (?=0 OR EXISTS (SELECT 1 FROM runtime_state WHERE key=? AND CASE WHEN json_valid(value) THEN
   json_extract(value,'$.status')='partial_saved' ELSE 0 END))
 AND (?=0 OR EXISTS (SELECT 1 FROM runtime_state WHERE key=? AND CASE WHEN json_valid(value) THEN
   json_extract(value,'$.status')='timeout' ELSE 0 END))
 AND (?=0 OR EXISTS (SELECT 1 FROM runtime_state WHERE key=? AND CASE WHEN json_valid(value) THEN
   json_extract(value,'$.status')='timeout' AND json_extract(value,'$.limit')='local_deadline'
   AND json_extract(value,'$.calls')=1 ELSE 0 END))
 AND """ + BUSY + " LIMIT 1"
CLAIM = """
INSERT INTO runtime_state(key,value,updated_at)
SELECT ?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now') FROM (""" + SELECT + """) AS candidate
WHERE candidate.url=? AND candidate.metadata_json=? AND candidate.external_id IS ?
 AND candidate.content_sha256 IS ? AND candidate.translated_pdf_key IS ?
ON CONFLICT(key) DO NOTHING
"""


def safe_progress_result(value):
    if not isinstance(value, dict) or value.get("status") not in {
        "claimed", "part_verified", "checkpoint_unverified", "partial_saved", "timeout", "unavailable", "rejected",
    }:
        return {"status": "unavailable"}
    safe = {"status": value["status"]}
    if type(value.get("calls")) is int and 0 <= value["calls"] <= 4:
        safe["calls"] = value["calls"]
    if value.get("limit") in {"call_budget", "local_deadline", "provider_timeout", "adapter_timeout"}:
        safe["limit"] = value["limit"]
    return safe


class _BoundedProvider:
    def __init__(self, provider, *, max_calls=4, call_seconds=65):
        self.provider = provider
        self.max_calls = max_calls
        self.call_seconds = call_seconds
        self.calls = 0
        self.started = monotonic()
        self.limit = None

    async def complete(self, prompt, payload):
        remaining = 115 - (monotonic() - self.started)
        if self.calls >= self.max_calls or remaining <= 0:
            self.limit = "call_budget" if self.calls >= self.max_calls else "local_deadline"
            raise WorkersAIError("timeout")
        self.calls += 1

        async def invoke():
            try:
                return await self.provider.complete(prompt, payload)
            except (TimeoutError, WorkersAIError) as exc:
                if isinstance(exc, TimeoutError) or exc.category == "timeout":
                    self.limit = "provider_timeout"
                raise

        try:
            return await asyncio.wait_for(invoke(), timeout=min(self.call_seconds, remaining))
        except TimeoutError:
            if self.limit is None:
                self.limit = "local_deadline"
            raise


async def run_253_progress_probe(repository, bucket, provider, *, now=None):
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or (now or datetime.now(UTC)) >= EXPIRES):
        return None
    for key in (TRIAL, CONTINUATION, MICROBATCH, STANDARD_DEADLINE):
        conditions = (key, int(key != TRIAL), TRIAL,
                      int(key in (MICROBATCH, STANDARD_DEADLINE)), CONTINUATION,
                      int(key == STANDARD_DEADLINE), MICROBATCH)
        rows = await repository.all(SELECT, conditions)
        if rows:
            break
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
        if marker != "translation_format_retry_1612" or not filing_identity(row["url"]):
            return None
        raw = await read_translation_mirror(bucket, row["url"], delivery="2025-11-13")
        if hashlib.sha256(raw).hexdigest() != digest or not verified_pdf_hash(row, raw):
            return None
        source = extract_pdf_text(raw)
        chunks = stable_chunks(source)
        if (len(source) != 197529 or len(chunks) != 62
                or _ordered_normalized_values(source) !=
                _ordered_normalized_values("\n\n".join(part for _, part in chunks))):
            return None
        identity = _checkpoint_identity(digest, source, provider.model)
        for index, (part, original) in enumerate(chunks[:12], 1):
            if part != f"chunk-{index:04d}" or not await _read_translation_checkpoint(
                    bucket, _part_identity(identity, part, original), original):
                return None
        part, block = chunks[12]
        if part != "chunk-0013":
            return None
        part_identity = _part_identity(identity, part, block)
        if await _read_translation_checkpoint(bucket, part_identity, block):
            return None
        partial_identity = {**part_identity, "numeric_progress_policy": "timeout-v1"}
        resumed = await _read_numeric_timeout_progress(bucket, partial_identity)
        if key != TRIAL and not resumed:
            return None
    except Exception:
        return None

    claimed = json.dumps({"status": "claimed"}, sort_keys=True)
    result = await repository.run(CLAIM, (
        key, claimed, *conditions, row["url"], row["metadata_json"],
        row["external_id"], row["content_sha256"], row["translated_pdf_key"],
    ))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) != 1:
        return None
    # Keep the adapter's ordinary 90-second deadline. This scoped trial permits
    # just one small response and keeps the same 115-second overall ceiling.
    bounded = (_BoundedProvider(replace(provider, max_output_tokens=512), max_calls=1, call_seconds=115)
               if key == STANDARD_DEADLINE else _BoundedProvider(provider))

    async def save(fragments):
        await _write_numeric_timeout_progress(bucket, partial_identity, fragments)

    try:
        translated = await translate_text_only_chunk(
            bounded, part, block, {}, resumed_fragments=resumed, save_timeout_progress=save,
            numeric_batch_fields=4 if key in (MICROBATCH, STANDARD_DEADLINE) else None,
        )
        await _write_translation_checkpoint(bucket, part_identity, translated)
        persisted = await _read_translation_checkpoint(bucket, part_identity, block)
        status = "part_verified" if persisted == translated else "checkpoint_unverified"
    except (TimeoutError, WorkersAIError) as exc:
        timeout = isinstance(exc, TimeoutError) or exc.category == "timeout"
        saved = await _read_numeric_timeout_progress(bucket, partial_identity) if timeout else None
        status = "partial_saved" if saved and saved != resumed else ("timeout" if timeout else "unavailable")
    except Exception:
        status = "rejected"
    result = {"status": status, "document_id": 253, "part": "chunk-0013", "calls": bounded.calls,
              "continuation": key != TRIAL}
    if key in (MICROBATCH, STANDARD_DEADLINE) and bounded.limit is not None:
        result["limit"] = ("adapter_timeout" if key == STANDARD_DEADLINE and bounded.limit == "provider_timeout"
                           else bounded.limit)
    await repository.run(SAVE, (json.dumps(result, sort_keys=True), key, claimed))
    return result
