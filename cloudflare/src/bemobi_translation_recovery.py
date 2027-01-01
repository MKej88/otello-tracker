"""One bounded recovery opportunity for the pre-fix Bemobi failure backlog.

Only unchanged, exhausted, in-scope documents with verified originals qualify.
The compare-and-set records the old attempt count and the permanent campaign
marker atomically; a subsequent failure is never automatically reset again.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, TRANSLATION_ATTEMPT_POLICY, WorkersAIProvider, _download_original,
    extract_pdf_text, stable_chunks, _ordered_normalized_values, MAX_DOCUMENT_CHUNKS,
    recovery_error_kind, verified_pdf_body, validate_preserved_values, MAX_PDF_BYTES,
    MAX_CHECKPOINT_BYTES, is_safe_translated_key, _checkpoint_identity, _checkpoint_key,
    recovery_source_digest, _part_identity, _read_translation_checkpoint,
)
from bemobi_cvm_rad import filing_identity
from bemobi_translation_keys import matches_original
from bemobi_ir_translation_intake import official_identity
from bemobi_ir_news import STATE_KEY
from bemobi_translation_mirror import read_translation_mirror

# A finite migration of pre-policy failures, not automatic retries of failures
# created by the new algorithm. The policy is recorded at claim time, so a
# delayed deployment or an in-flight older attempt cannot strand a document.
# D1 limits LIKE/GLOB patterns to 50 UTF-8 bytes. The interruption message
# exceeds that limit; instr(lower(...), ...) preserves the ASCII-insensitive
# substring check of the former LIKE predicate without truncating the message.
GUARD = """
sd.translation_status='FAILED' AND sd.translation_attempts>=3
AND sd.translation_processed_at IS NOT NULL
AND date(sd.published_at) BETWEEN date('now','-24 months') AND date('now')
AND CASE WHEN json_valid(sd.metadata_json) THEN
 json_extract(sd.metadata_json,'$.translation_numeric_recovery_v1') IS NULL
 AND json_extract(sd.metadata_json,'$.translation_attempt_policy') IS NOT ?
 ELSE 0 END
AND (sd.translation_error LIKE '%verdikontroll feilet (% mangler)%'
 OR sd.translation_error LIKE '%Finansielle tabellrader kunne ikke verifiseres%'
 OR instr(lower(sd.translation_error),'maksimalt antall behandlingsforsøk etter avbrutt kjøring')>0
 OR instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1)
AND ((sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.document_type='CVM_IPE_METADATA'
 AND CASE WHEN json_valid(sd.metadata_json) THEN json_extract(sd.metadata_json,'$.is_latest_version')=1 ELSE 0 END)
 OR (sd.source_id IN (SELECT id FROM sources WHERE code='BEMOBI_IR')
 AND sd.document_type='BEMOBI_IR_FILING_PDF'
 AND CASE WHEN json_valid(sd.metadata_json) THEN json_extract(sd.metadata_json,'$.discovered_via')='bemobi_official_ir_news' ELSE 0 END))
"""
BUSY = """
NOT EXISTS (SELECT 1 FROM source_documents active JOIN sources s ON s.id=active.source_id
 WHERE s.code IN ('CVM','BEMOBI_IR')
 AND (active.translation_status='PROCESSING'
 OR (active.translation_status='PENDING' AND active.translation_attempts>0)))
"""
SELECT_SQL = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,sd.translated_pdf_key,
 (SELECT code FROM sources WHERE id=sd.source_id) AS source_code
FROM source_documents sd WHERE """ + GUARD + " AND " + BUSY + """
ORDER BY CASE WHEN sd.translation_error LIKE '%Finansielle tabellrader%' THEN 1
 WHEN sd.translation_error LIKE '%avbrutt kjøring%' THEN 2 ELSE 0 END,
 sd.published_at DESC,sd.id DESC LIMIT 20
"""
UPDATE_SQL = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_numeric_recovery_v1',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?, 'queued_at',
 strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + GUARD + " AND " + BUSY + """
AND sd.id=? AND sd.url=? AND sd.external_id IS ?
AND sd.published_at=? AND sd.translation_attempts=?
AND sd.translation_processed_at=? AND sd.translation_error=?
AND sd.metadata_json=? AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def verified_pdf_hash(row, raw):
    """Only call after exact official-source/manifest verification.

    CVM intake explicitly records the metadata-row digest. A manifest-verified
    PDF has a different digest. A known translated PDF key must still match;
    unclassified and actual PDF hashes retain the original strict check.
    """
    digest = hashlib.sha256(raw).hexdigest()
    key = row.get("translated_pdf_key")
    if key and not matches_original(key, digest):
        return False
    expected = row.get("content_sha256")
    if not expected or expected == digest:
        return True
    try:
        metadata = json.loads(row.get("metadata_json") or "{}")
    except (TypeError, ValueError):
        return False
    return (isinstance(metadata, dict)
            and row.get("source_code") == "CVM"
            and bool(filing_identity(row.get("url")))
            and metadata.get("hash_scope") == "CVM_IPE_METADATA_ROW"
            and isinstance(expected, str)
            and re.fullmatch(r"[0-9a-f]{64}", expected) is not None)


async def verified_source(repository, bucket, row, *, fetcher=None):
    url = row["url"]
    delivery = row["published_at"][:10]
    if row["source_code"] == "CVM":
        if not filing_identity(url):
            return None
        raw = await read_translation_mirror(bucket, url, delivery=delivery)
    else:
        # Only a URL/ID/date from the official validated IR feed qualifies.
        snapshot = await repository.first(
            "SELECT value FROM runtime_state WHERE key=? LIMIT 1", (STATE_KEY,))
        records = json.loads(snapshot["value"]).get("rows", []) if snapshot else []
        if not isinstance(records, list) or len(records) > 3000:
            return None
        if not any(isinstance(record, dict) and record.get("url") == url
                   and record.get("date") == delivery
                   and official_identity(record) == row["external_id"]
                   for record in records):
            return None
        if fetcher is None:
            from workers import fetch
            fetcher = fetch
        raw = await _download_original(url, bucket, fetcher, delivery=delivery,
                                       document_id=row["id"])
    if not verified_pdf_hash(row, raw):
        return None
    text = extract_pdf_text(raw)
    chunks = stable_chunks(text)
    if not chunks or len(chunks) > MAX_DOCUMENT_CHUNKS or len(text.strip()) < 80:
        return None
    if _ordered_normalized_values(text) != _ordered_normalized_values(
            "\n\n".join(chunk for _, chunk in chunks)):
        return None
    return hashlib.sha256(raw).hexdigest()


# One exact post-fix incident, not a new recovery campaign or policy version.
# Evidence: 47684943634 / 47689809785, failed run 5805 and verified R2 source.
UNICODE_292_GUARD = """
sd.id=292 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND substr(sd.published_at,1,10)='2026-08-12'
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND sd.translation_processed_at='2026-12-06T13:31:58.353Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_extract(sd.metadata_json,'$.translation_unicode_retry_1181') IS NULL
 ELSE 0 END
"""
UNICODE_292_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,sd.translated_pdf_key
FROM source_documents sd WHERE """ + UNICODE_292_GUARD + " AND " + BUSY
UNICODE_292_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_unicode_retry_1181',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + UNICODE_292_GUARD + " AND " + BUSY + """
 AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


async def unicode_292_source_digest(bucket, row):
    """Verify current official mirror and the exact diagnosed source shape."""
    from bemobi_document_translation import _VALUE_RE
    from bemobi_financial_rows import financial_row_signature
    from bemobi_numeric_recovery import recover_numeric_text

    if not filing_identity(row["url"]):
        return None
    raw = await read_translation_mirror(bucket, row["url"], delivery="2026-08-12")
    source = extract_pdf_text(raw)
    chunks = stable_chunks(source)
    candidates = [(key, chunk) for key, chunk in chunks
                  if any(ch.isdigit() and not ch.isdecimal() for ch in chunk)]
    if (len(source) != 28064 or len(chunks) != 8
            or sum(ch.isdigit() and not ch.isdecimal() for ch in source) != 10
            or [key for key, _ in candidates] != ["chunk-0002", "chunk-0006"]
            or _ordered_normalized_values(source) != _ordered_normalized_values(
                "\n\n".join(chunk for _, chunk in chunks))):
        return None

    class IdentityProvider:
        async def complete(self, instruction, payload):
            fields = json.loads(payload)
            if any(ch.isdigit() for value in fields.values() for ch in value):
                raise ValueError("unexpected_digit")
            return payload

    for _, chunk in candidates:
        recovered = await recover_numeric_text(
            IdentityProvider(), chunk, value_pattern=_VALUE_RE,
            row_signature=financial_row_signature, trace={},
        )
        if recovered != chunk:
            return None
    return hashlib.sha256(raw).hexdigest()


def unicode_292_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 14, tzinfo=timezone.utc)


async def requeue_unicode_292(repository, bucket, provider, *, now=None):
    """One ordinary queue attempt for the exact diagnosed failure, once only."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not unicode_292_retry_open(now)):
        return None
    rows = await repository.all(UNICODE_292_SELECT, ())
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        digest = await unicode_292_source_digest(bucket, row)
    except Exception:
        return None
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    result = await repository.run(UNICODE_292_UPDATE, (
        digest, row["url"], row["external_id"], row["published_at"],
        row["translation_error"], row["metadata_json"], row["content_sha256"],
        row["translated_pdf_key"],
    ))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
        return {"status": "requeued", "document_id": 292, "kind": "unicode_retry_1181"}
    return None



# One final bounded attempt after #1207, only for the exact three diagnosed
# failures (09.12 production diagnosis, 47689809785 / 148098975291).
NUMERIC_1207_GUARD = """
sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND (
   (sd.id=1475 AND substr(sd.published_at,1,10)='2026-08-27'
    AND sd.translation_processed_at='2026-12-06T13:03:18.139Z'
    AND instr(sd.translation_error,'value_validation:NumericOccurrenceError:')=1)
   OR (sd.id=7537 AND substr(sd.published_at,1,10)='2026-11-13'
    AND sd.translation_processed_at='2026-12-06T10:04:26.468Z'
    AND instr(sd.translation_error,'value_validation:NumericOccurrenceError:')=1)
   OR (sd.id=7536 AND substr(sd.published_at,1,10)='2026-11-12'
    AND sd.translation_processed_at='2026-12-07T05:33:10.896Z'
    AND instr(sd.translation_error,'verdikontroll feilet (8 mangler)')>0)
 )
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_extract(sd.metadata_json,'$.translation_numeric_retry_1207') IS NULL
 ELSE 0 END
"""
NUMERIC_1207_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + NUMERIC_1207_GUARD + " AND " + BUSY + """
ORDER BY CASE sd.id WHEN 7536 THEN 0 WHEN 7537 THEN 1 ELSE 2 END LIMIT 3
"""
NUMERIC_1207_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_numeric_retry_1207',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + NUMERIC_1207_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def numeric_1207_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 23, tzinfo=timezone.utc)


async def requeue_numeric_1207(repository, bucket, provider, *, now=None):
    """Verify the current official original and requeue at most one exact row."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not numeric_1207_retry_open(now)):
        return None
    rows = await repository.all(NUMERIC_1207_SELECT, ())
    for row in rows[:3]:
        try:
            digest = await verified_source(repository, bucket, row)
        except Exception:
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        try:
            result = await repository.run(NUMERIC_1207_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "numeric_retry_1207"}
    return None


# #983: exact pre-fix deduplication failure; hash mismatch confirmed by read-only
# production diagnosis 48734258666. One attempt, with original numeric guards.
HASH_1475_GUARD = """
sd.id=1475 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND substr(sd.published_at,1,10)='2026-08-27'
 AND sd.translation_processed_at='2026-12-09T20:31:55.329Z'
 AND instr(sd.translation_error,'deduplication:ValueError:')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_numeric_retry_1207')='object'
   AND json_extract(sd.metadata_json,'$.translation_hash_retry_1475') IS NULL
 ELSE 0 END
"""
HASH_1475_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + HASH_1475_GUARD + " AND " + BUSY + """
LIMIT 1
"""
HASH_1475_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_hash_retry_1475',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + HASH_1475_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def hash_1475_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 23, tzinfo=timezone.utc)


async def requeue_hash_1475(repository, bucket, provider, *, now=None):
    """Verify the current official original and requeue at most one exact row."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not hash_1475_retry_open(now)):
        return None
    rows = await repository.all(HASH_1475_SELECT, ())
    for row in rows[:1]:
        try:
            digest = await verified_source(repository, bucket, row)
            metadata = json.loads(row["metadata_json"])
            marker, expected = recovery_source_digest(metadata)
            legacy = metadata.get("translation_ready_repair_v1", {}).get("verified_pdf_sha256")
            if (marker != "translation_numeric_retry_1207" or expected != digest
                    or not isinstance(legacy, str) or legacy == digest):
                continue
        except Exception:
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        try:
            result = await repository.run(HASH_1475_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "hash_retry_1475"}
    return None


# #983 / #1221: one retry of the observed numeric-batch failure after a
# verified replay of the original; never reset a later failure or other row.
BATCH_1475_GUARD = """
sd.id=1475 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND substr(sd.published_at,1,10)='2026-08-27'
 AND sd.translation_processed_at='2026-12-11T13:34:44.893Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_numeric_retry_1207')='object'
   AND json_type(sd.metadata_json,'$.translation_hash_retry_1475')='object'
   AND json_extract(sd.metadata_json,'$.translation_batch_retry_1475') IS NULL
 ELSE 0 END
"""
BATCH_1475_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + BATCH_1475_GUARD + " AND " + BUSY + """
LIMIT 1
"""
BATCH_1475_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_batch_retry_1475',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + BATCH_1475_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def batch_1475_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 23, tzinfo=timezone.utc)


async def requeue_batch_1475(repository, bucket, provider, *, now=None):
    """Verify the current official original and requeue at most one exact row."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not batch_1475_retry_open(now)):
        return None
    rows = await repository.all(BATCH_1475_SELECT, ())
    for row in rows[:1]:
        try:
            digest = await verified_source(repository, bucket, row)
            metadata = json.loads(row["metadata_json"])
            marker, expected = recovery_source_digest(metadata)
            if marker != "translation_hash_retry_1475" or expected != digest:
                continue
        except Exception:
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        try:
            result = await repository.run(BATCH_1475_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "batch_retry_1475"}
    return None


# #983 / #1230: ett avgrenset forsøk etter bestått simulert kanttegnstest.
EDGE_1475_GUARD = """
sd.id=1475 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND substr(sd.published_at,1,10)='2026-08-27'
 AND sd.translation_processed_at='2026-12-12T08:01:25.064Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_numeric_retry_1207')='object'
   AND json_type(sd.metadata_json,'$.translation_hash_retry_1475')='object'
   AND json_type(sd.metadata_json,'$.translation_batch_retry_1475')='object'
   AND json_extract(sd.metadata_json,'$.translation_edge_retry_1475') IS NULL
 ELSE 0 END
"""
EDGE_1475_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + EDGE_1475_GUARD + " AND " + BUSY + """
LIMIT 1
"""
EDGE_1475_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_edge_retry_1475',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + EDGE_1475_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def edge_1475_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 23, tzinfo=timezone.utc)


async def requeue_edge_1475(repository, bucket, provider, *, now=None):
    """Verifiser originalen og reaktiver kun den eksakte feilede raden én gang."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not edge_1475_retry_open(now)):
        return None
    rows = await repository.all(EDGE_1475_SELECT, ())
    for row in rows[:1]:
        try:
            digest = await verified_source(repository, bucket, row)
            metadata = json.loads(row["metadata_json"])
            marker, expected = recovery_source_digest(metadata)
            if marker != "translation_batch_retry_1475" or expected != digest:
                continue
        except Exception:
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        try:
            result = await repository.run(EDGE_1475_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "edge_retry_1475"}
    return None


# Ett nytt dokumentforsøk kun etter bestått live-probe (#1242).
FORMAT_1475_GUARD = """
sd.id=1475 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND substr(sd.published_at,1,10)='2026-08-27'
 AND sd.translation_processed_at='2026-12-12T14:32:31.431Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_numeric_retry_1207')='object'
   AND json_type(sd.metadata_json,'$.translation_hash_retry_1475')='object'
   AND json_type(sd.metadata_json,'$.translation_batch_retry_1475')='object'
   AND json_type(sd.metadata_json,'$.translation_edge_retry_1475')='object'
   AND json_extract(sd.metadata_json,'$.translation_format_retry_1475') IS NULL
 ELSE 0 END
 AND EXISTS (SELECT 1 FROM runtime_state WHERE key='bemobi_1475_edge_probe_punctuation_v2'
   AND CASE WHEN json_valid(value) THEN
     json_extract(value,'$.status')='accepted'
     AND json_type(value,'$.calls')='integer'
     AND json_extract(value,'$.calls') BETWEEN 1 AND 24
   ELSE 0 END)
"""
FORMAT_1475_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + FORMAT_1475_GUARD + " AND " + BUSY + """
LIMIT 1
"""
FORMAT_1475_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_format_retry_1475',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + FORMAT_1475_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def format_1475_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 23, tzinfo=timezone.utc)


async def requeue_format_1475(repository, bucket, provider, *, now=None):
    """Verifiser originalen og reaktiver kun den eksakte feilede raden én gang."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not format_1475_retry_open(now)):
        return None
    rows = await repository.all(FORMAT_1475_SELECT, ())
    for row in rows[:1]:
        try:
            digest = await verified_source(repository, bucket, row)
            metadata = json.loads(row["metadata_json"])
            marker, expected = recovery_source_digest(metadata)
            if marker != "translation_edge_retry_1475" or expected != digest:
                continue
        except Exception:
            continue
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            continue
        try:
            result = await repository.run(FORMAT_1475_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "format_retry_1475"}
    return None


# Avgrenset engangskampanje etter #1245. Eksakt øyeblikksbilde fra lesediagnostikk
# 49075124457/job/150965366686, 13.12.2026. Nye eller endrede feil er ikke omfattet.
TEXT_ONLY_CASES = (
    (1475, "2026-08-27", "2026-12-12T22:02:47.151Z", 3, "numeric"),
    (271, "2025-04-22", "2026-12-07T08:33:50.904Z", 3, "missing1"),
    (230, "2025-04-24", "2026-12-06T14:02:04.946Z", 3, "numeric"),
    (254, "2025-03-20", "2026-12-07T02:03:26.073Z", 3, "numeric"),
    (256, "2025-08-14", "2026-12-07T08:04:30.580Z", 3, "numeric"),
    (250, "2025-03-20", "2026-12-07T05:05:12.456Z", 3, "missing2"),
    (252, "2025-08-14", "2026-12-07T11:02:40.802Z", 3, "numeric"),
    (253, "2025-11-13", "2026-12-07T12:33:09.547Z", 3, "numeric"),
    (251, "2025-05-13", "2026-12-05T21:05:19.477Z", 3, "missing2"),
    (255, "2025-05-13", "2026-12-05T16:03:30.115Z", 3, "numeric"),
    (296, "2026-03-19", "2026-12-06T04:30:49.436Z", 4, "interrupted"),
)
_TEXT_ONLY_ERRORS = {
    "numeric": "instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1",
    "missing1": "instr(sd.translation_error,'verdikontroll feilet (1 mangler)')>0",
    "missing2": "instr(sd.translation_error,'verdikontroll feilet (2 mangler)')>0",
    "interrupted": "instr(lower(sd.translation_error),'maksimalt antall behandlingsforsøk etter avbrutt kjøring')>0",
}
# Kun statiske, kildekontrollerte verdier; aldri interpoler data fra databasen.
_TEXT_ONLY_MATCH = " OR ".join(
    f"(sd.id={doc} AND substr(sd.published_at,1,10)='{delivery}' "
    f"AND sd.translation_processed_at='{processed}' AND sd.translation_attempts={attempts} "
    f"AND {_TEXT_ONLY_ERRORS[kind]})"
    for doc, delivery, processed, attempts, kind in TEXT_ONLY_CASES
)
TEXT_ONLY_GUARD = """
sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED'
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_text_only_retry_1245') IS NULL
 ELSE 0 END
 AND (""" + _TEXT_ONLY_MATCH + ")"
TEXT_ONLY_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + TEXT_ONLY_GUARD + " AND " + BUSY + """
ORDER BY CASE sd.id """ + " ".join(
    f"WHEN {case[0]} THEN {index}" for index, case in enumerate(TEXT_ONLY_CASES)
) + " END LIMIT 11"
TEXT_ONLY_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_text_only_retry_1245',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + TEXT_ONLY_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_attempts=? AND sd.translation_processed_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def text_only_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 23, tzinfo=timezone.utc)


async def requeue_text_only_failure(repository, bucket, provider, *, now=None):
    """Ett dokument om gangen, kun med verifisert original og permanent markør."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not text_only_retry_open(now)):
        return None
    rows = await repository.all(TEXT_ONLY_SELECT, ())
    # Høyst tre originalkontroller per kjøring; roter dersom en kilde er utilgjengelig.
    from datetime import datetime, timezone
    offset = int((now or datetime.now(timezone.utc)).timestamp() // 1800) % max(1, len(rows))
    ordered = rows if len(rows) <= 3 else rows[:1] + (rows[1+offset % (len(rows)-1):] + rows[1:1+offset % (len(rows)-1)])
    for row in ordered[:3]:
        try:
            digest = await verified_source(repository, bucket, row)
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                continue
            marker, expected = recovery_source_digest(json.loads(row["metadata_json"]))
            if marker is not None and expected != digest:
                continue
            if row["id"] == 1475 and marker != "translation_format_retry_1475":
                continue
        except Exception:
            continue
        try:
            result = await repository.run(TEXT_ONLY_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_attempts"], row["translation_processed_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update", "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "text_only_retry_1245"}
    return None


# Ett nytt forsøk etter #1260, med kortere arbeidsøkter for avbrutte dokumenter.
# Eksakt øyeblikksbilde fra lesediagnostikk 49156818494/job/153199770935, 16.12.
FORMAT_1612_CASES = (
    (250, "2025-03-20", "2026-12-13T18:31:12.546Z", 3, "numeric"),
    (251, "2025-05-13", "2026-12-14T04:02:21.648Z", 3, "numeric"),
    (252, "2025-08-14", "2026-12-13T19:32:24.560Z", 3, "numeric"),
    (253, "2025-11-13", "2026-12-14T02:30:51.669Z", 4, "interrupted"),
    (296, "2026-03-19", "2026-12-14T13:31:33.358Z", 4, "interrupted"),
)
_FORMAT_1612_ERRORS = {
    "numeric": "instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1",
    "missing1": "instr(sd.translation_error,'verdikontroll feilet (1 mangler)')>0",
    "missing2": "instr(sd.translation_error,'verdikontroll feilet (2 mangler)')>0",
    "interrupted": "instr(lower(sd.translation_error),'maksimalt antall behandlingsforsøk etter avbrutt kjøring')>0",
}
# Kun statiske, kildekontrollerte verdier; aldri interpoler data fra databasen.
_FORMAT_1612_MATCH = " OR ".join(
    f"(sd.id={doc} AND substr(sd.published_at,1,10)='{delivery}' "
    f"AND sd.translation_processed_at='{processed}' AND sd.translation_attempts={attempts} "
    f"AND {_FORMAT_1612_ERRORS[kind]})"
    for doc, delivery, processed, attempts, kind in FORMAT_1612_CASES
)
FORMAT_1612_GUARD = """
sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED'
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_text_only_retry_1245')='object'
   AND json_type(sd.metadata_json,'$.translation_format_retry_1612') IS NULL
 ELSE 0 END
 AND (""" + _FORMAT_1612_MATCH + ")"
FORMAT_1612_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + FORMAT_1612_GUARD + " AND " + BUSY + """
ORDER BY CASE sd.id """ + " ".join(
    f"WHEN {case[0]} THEN {index}" for index, case in enumerate(FORMAT_1612_CASES)
) + " END LIMIT 5"
FORMAT_1612_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_format_retry_1612',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + FORMAT_1612_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_attempts=? AND sd.translation_processed_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def format_1612_retry_open(now=None):
    from datetime import datetime, timezone
    return (now or datetime.now(timezone.utc)) < datetime(2026, 12, 30, tzinfo=timezone.utc)


async def requeue_format_1612_failure(repository, bucket, provider, *, now=None):
    """Ett dokument om gangen, kun med verifisert original og permanent markør."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not format_1612_retry_open(now)):
        return None
    rows = await repository.all(FORMAT_1612_SELECT, ())
    # Prioriter formatfeilene, deretter de avbrutte dokumentene.
    for row in rows[:3]:
        try:
            digest = await verified_source(repository, bucket, row)
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                continue
            marker, expected = recovery_source_digest(json.loads(row["metadata_json"]))
            if marker != "translation_text_only_retry_1245" or expected != digest:
                continue
        except Exception:
            continue
        try:
            result = await repository.run(FORMAT_1612_UPDATE, (
                digest, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_attempts"], row["translation_processed_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update", "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "format_retry_1612"}
    return None


# One retry of the unchanged 252 failure after the numeric recovery fix in #1295.
# Read-only diagnostic 49156818494/job/155779619768 verified the exact row,
# official R2 original and lossless chunking. The prior source digest must match.
POST_1295_252_GUARD = """
sd.id=252 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND substr(sd.published_at,1,10)='2025-08-14'
 AND sd.translation_processed_at='2026-12-17T07:01:50.245Z'
 AND instr(sd.translation_error,'value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_format_retry_1612')='object'
   AND json_type(sd.metadata_json,'$.translation_post_1295_retry_252') IS NULL
 ELSE 0 END
"""
def _retry_queries(guard, marker, attempts):
    select = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + guard + " AND " + BUSY + " LIMIT 1"
    update = f"""
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts={attempts},
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.{marker}',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + guard + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_attempts=? AND sd.translation_processed_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""
    return select, update


POST_1295_252_SELECT, POST_1295_252_UPDATE = _retry_queries(
    POST_1295_252_GUARD, "translation_post_1295_retry_252", 2)

# Exact exhausted rows observed in diagnostic 50839961297. Keep the previous
# attempt count in metadata and allow the ordinary bounded retry policy.
FRAGMENT_GUARD = """
sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED'
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_format_retry_1612')='object'
   AND json_type(sd.metadata_json,'$.translation_fragment_resume_983') IS NULL
 ELSE 0 END
 AND (
 (sd.id=252 AND substr(sd.published_at,1,10)='2025-08-14' AND sd.translation_attempts=3
  AND sd.translation_processed_at='2026-12-19T13:32:09.985Z'
  AND instr(sd.translation_error,'value_validation:NumericOccurrenceError:')=1)
 OR (sd.id=253 AND substr(sd.published_at,1,10)='2025-11-13' AND sd.translation_attempts=3
  AND sd.translation_processed_at='2026-12-20T08:02:55.591Z'
  AND instr(sd.translation_error,'translation:WorkersAIError: ai_category=timeout;')=1)
 OR (sd.id=296 AND substr(sd.published_at,1,10)='2026-03-19' AND sd.translation_attempts=4
  AND sd.translation_processed_at='2026-12-18T01:01:40.364Z'
  AND instr(lower(sd.translation_error),'maksimalt antall behandlingsforsøk etter avbrutt kjøring')>0))
"""
FRAGMENT_SELECT, FRAGMENT_UPDATE = _retry_queries(
    FRAGMENT_GUARD, "translation_fragment_resume_983", 1)


async def requeue_post_1295_252(repository, bucket, provider, *, now=None):
    """One guarded retry, only of the failure that preceded #1295."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not format_1612_retry_open(now)):
        return None
    return await _retry_verified_row(repository, bucket, POST_1295_252_SELECT, POST_1295_252_UPDATE,
                                     "post_1295_retry_252")


async def _retry_verified_row(repository, bucket, select, update, kind):
    rows = await repository.all(select, ())
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        digest = await verified_source(repository, bucket, row)
        marker, expected = recovery_source_digest(json.loads(row["metadata_json"]))
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or marker not in ("translation_format_retry_1612", "translation_post_1295_retry_252") or expected != digest):
            return None
    except Exception:
        return None
    try:
        result = await repository.run(update, (
            digest, row["id"], row["url"], row["external_id"], row["published_at"],
            row["translation_attempts"], row["translation_processed_at"],
            row["translation_error"], row["metadata_json"], row["content_sha256"],
            row["translated_pdf_key"],
        ))
    except Exception as exc:
        return {"status": "unavailable", "stage": "update", "error_kind": recovery_error_kind(exc)}
    if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
        return {"status": "requeued", "document_id": row["id"], "kind": kind}
    return None


# Read-only audit 49878083238/job/153706061937 verified the 15:32 claim,
# its exact original and checkpoint 19 of 66. Checkpoint 20 was unavailable.
# Only that exact lease may be resumed, once, after the normal six-hour expiry.
# A later attempt, changed filing, superseded version or READY row never matches.
RESUME_250_GUARD = """
sd.id=250 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND substr(sd.published_at,1,10)='2025-03-20'
 AND sd.translation_status='PROCESSING' AND sd.translation_attempts=3
 AND sd.translation_error IS NULL
 AND sd.translation_processed_at='2026-12-16T15:32:57.263Z'
 AND sd.translation_processed_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_extract(sd.metadata_json,'$.translation_format_retry_1612.previous_processed_at')='2026-12-13T18:31:12.546Z'
   AND json_type(sd.metadata_json,'$.translation_resume_250') IS NULL
 ELSE 0 END
"""
RESUME_250_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code FROM source_documents sd WHERE """ + RESUME_250_GUARD
RESUME_250_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=translation_attempts-1,
 translation_processed_at=NULL,
 metadata_json=json_set(metadata_json,'$.translation_resume_250',
 json_object('previous_attempts',translation_attempts,'previous_processed_at',translation_processed_at,
 'verified_part',?,'verified_pdf_sha256',?,'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + RESUME_250_GUARD + """
 AND sd.url=? AND sd.external_id IS ? AND sd.published_at=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


async def resume_interrupted_250(repository, bucket, provider, *, now=None):
    """Require the verified checkpoint immediately before the recorded chunk-0020 failure."""
    from datetime import datetime, timezone

    instant = now or datetime.now(timezone.utc)
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or instant <= datetime(2026, 12, 16, 21, 32, 57, 263000, tzinfo=timezone.utc)
            or not format_1612_retry_open(instant)):
        return None
    rows = await repository.all(RESUME_250_SELECT, ())
    if len(rows) != 1:
        return None
    row = rows[0]
    verified = await _verified_progress_250(bucket, provider, row)
    if not verified:
        return None
    part, digest = verified
    result = await repository.run(RESUME_250_UPDATE, (
        part, digest, row["url"], row["external_id"], row["published_at"],
        row["metadata_json"], row["content_sha256"], row["translated_pdf_key"],
    ))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
        return {"status": "requeued", "document_id": 250, "kind": "resume_250"}
    return None


# Only the failure after the single resume above. The new marker records
# permission consumed, while the original verified source marker continues
# to bind every subsequent part to the same PDF and per-claim limits.
TERMS_250_CHUNK_SHA256 = "d1e4f21a48658e0f9039016b5c2376ab05e6e723ce5f6573d09fdd9821f5962a"
TERMS_250_GUARD = """
sd.id=250 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND substr(sd.published_at,1,10)='2025-03-20'
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND sd.translation_processed_at='2026-12-16T22:33:08.870Z'
 AND sd.translation_error='value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres'
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_extract(sd.metadata_json,'$.translation_format_retry_1612.previous_processed_at')='2026-12-13T18:31:12.546Z'
   AND json_extract(sd.metadata_json,'$.translation_resume_250.previous_processed_at')='2026-12-16T15:32:57.263Z'
   AND json_extract(sd.metadata_json,'$.translation_resume_250.previous_attempts')=3
   AND json_extract(sd.metadata_json,'$.translation_resume_250.verified_part')='chunk-0019'
   AND json_extract(sd.metadata_json,'$.translation_resume_250.verified_pdf_sha256')
       =json_extract(sd.metadata_json,'$.translation_format_retry_1612.verified_pdf_sha256')
   AND json_type(sd.metadata_json,'$.translation_terms_retry_250') IS NULL
 ELSE 0 END
"""
TERMS_250_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code FROM source_documents sd WHERE """ + TERMS_250_GUARD + " AND " + BUSY
TERMS_250_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=translation_attempts-1,
 translation_processed_at=NULL,translation_error=NULL,extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_terms_retry_250',
 json_object('previous_attempts',translation_attempts,'previous_processed_at',translation_processed_at,
 'verified_part',?,'verified_pdf_sha256',?,'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + TERMS_250_GUARD + " AND " + BUSY + """
 AND sd.url=? AND sd.external_id IS ? AND sd.published_at=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


async def _verified_progress_250(bucket, provider, row, *, require_terms=False):
    marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
    if marker != "translation_format_retry_1612" or not filing_identity(row["url"]):
        return None
    if require_terms and filing_identity(row["url"]) != ("1349482", "874208", "1"):
        return None
    raw = await read_translation_mirror(bucket, row["url"], delivery=row["published_at"][:10])
    if hashlib.sha256(raw).hexdigest() != digest or not verified_pdf_hash(row, raw):
        return None
    text = extract_pdf_text(raw)
    chunks = stable_chunks(text)
    if (len(chunks) != 66 or _ordered_normalized_values(text) !=
            _ordered_normalized_values("\n\n".join(part for _, part in chunks))):
        return None
    if require_terms and (chunks[19][0] != "chunk-0020"
                          or hashlib.sha256(chunks[19][1].encode()).hexdigest() != TERMS_250_CHUNK_SHA256):
        return None
    part, original = chunks[18]
    identity = _checkpoint_identity(digest, text, provider.model)
    if part != "chunk-0019" or not await _read_translation_checkpoint(
            bucket, _part_identity(identity, part, original), original):
        return None
    return part, digest


async def requeue_terms_250(repository, bucket, provider, *, now=None):
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not format_1612_retry_open(now)):
        return None
    rows = await repository.all(TERMS_250_SELECT, ())
    if len(rows) != 1:
        return None
    row = rows[0]
    verified = await _verified_progress_250(bucket, provider, row, require_terms=True)
    if not verified:
        return None
    part, digest = verified
    result = await repository.run(TERMS_250_UPDATE, (
        part, digest, row["url"], row["external_id"], row["published_at"],
        row["metadata_json"], row["content_sha256"], row["translated_pdf_key"],
    ))
    if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
        return {"status": "requeued", "document_id": 250, "kind": "terms_retry_250"}
    return None


# One bounded recovery after the documented external timeout, not a new
# translation policy. The prior campaign's PDF digest and one-part budget
# remain authoritative. Require all 12 completed checkpoints, not just slot 12.
TIMEOUT_253_GUARD = """
sd.id=253 AND sd.document_type='CVM_IPE_METADATA'
 AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND sd.translation_status='FAILED' AND sd.translation_attempts=3
 AND substr(sd.published_at,1,10)='2025-11-13'
 AND sd.translation_processed_at='2026-12-17T17:03:09.909Z'
 AND instr(sd.translation_error,'translation:WorkersAIError: ai_category=timeout;')=1
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.is_latest_version')=1
   AND json_extract(sd.metadata_json,'$.translation_attempt_policy')='numeric-recovery-v2'
   AND json_type(sd.metadata_json,'$.translation_format_retry_1612')='object'
   AND json_type(sd.metadata_json,'$.translation_timeout_resume_253') IS NULL
 ELSE 0 END
"""
TIMEOUT_253_SELECT = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.translation_error,sd.metadata_json,sd.content_sha256,
 sd.translated_pdf_key,'CVM' AS source_code
FROM source_documents sd WHERE """ + TIMEOUT_253_GUARD + " AND " + BUSY + " LIMIT 1"
TIMEOUT_253_UPDATE = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_timeout_resume_253',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'verified_prefix_parts',12,'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + TIMEOUT_253_GUARD + " AND " + BUSY + """
 AND sd.id=? AND sd.url=? AND sd.external_id IS ? AND sd.published_at=?
 AND sd.translation_attempts=? AND sd.translation_processed_at=?
 AND sd.translation_error=? AND sd.metadata_json=?
 AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


def timeout_253_retry_open(now=None):
    from datetime import datetime, timezone
    return (datetime(2026, 12, 20, tzinfo=timezone.utc)
            <= (now or datetime.now(timezone.utc))
            < datetime(2026, 12, 24, tzinfo=timezone.utc))


async def requeue_timeout_253(repository, bucket, provider, *, now=None):
    """Resume only the exhausted external timeout with an intact 12-part prefix."""
    if (not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL
            or not timeout_253_retry_open(now)):
        return None
    rows = await repository.all(TIMEOUT_253_SELECT, ())
    if len(rows) != 1:
        return None
    row = rows[0]
    try:
        marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
        if marker != "translation_format_retry_1612" or not filing_identity(row["url"]):
            return None
        raw = await read_translation_mirror(bucket, row["url"], delivery=row["published_at"][:10])
        if hashlib.sha256(raw).hexdigest() != digest or not verified_pdf_hash(row, raw):
            return None
        text = extract_pdf_text(raw)
        chunks = stable_chunks(text)
        if (len(text) != 197529 or len(chunks) != 62
                or _ordered_normalized_values(text) !=
                _ordered_normalized_values("\n\n".join(part for _, part in chunks))):
            return None
        identity = _checkpoint_identity(digest, text, provider.model)
        for index, (part, original) in enumerate(chunks[:12], 1):
            if (part != f"chunk-{index:04d}" or not await _read_translation_checkpoint(
                    bucket, _part_identity(identity, part, original), original)):
                return None
    except Exception:
        return None
    try:
        result = await repository.run(TIMEOUT_253_UPDATE, (
            digest, row["id"], row["url"], row["external_id"], row["published_at"],
            row["translation_attempts"], row["translation_processed_at"],
            row["translation_error"], row["metadata_json"], row["content_sha256"],
            row["translated_pdf_key"],
        ))
    except Exception as exc:
        return {"status": "unavailable", "stage": "update", "error_kind": recovery_error_kind(exc)}
    if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
        return {"status": "requeued", "document_id": 253, "kind": "timeout_resume_253"}
    return None


async def requeue_one_verified_failure(repository, bucket, provider):
    if not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL:
        return None
    try:
        if format_1612_retry_open():
            targeted = await _retry_verified_row(repository, bucket, FRAGMENT_SELECT, FRAGMENT_UPDATE,
                                                 "fragment_resume_983")
            if targeted is not None:
                return targeted
        targeted = await resume_interrupted_250(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_unicode_292(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_numeric_1207(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_hash_1475(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_batch_1475(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_edge_1475(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_format_1475(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_text_only_failure(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_terms_250(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_format_1612_failure(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_post_1295_252(repository, bucket, provider)
        if targeted is not None:
            return targeted
        targeted = await requeue_timeout_253(repository, bucket, provider)
        if targeted is not None:
            return targeted
        candidates = await repository.all(SELECT_SQL, (TRANSLATION_ATTEMPT_POLICY,))
    except Exception as exc:
        return {"status": "unavailable", "stage": "select",
                "error_kind": recovery_error_kind(exc)}
    # A single ordinary attempt per invocation, never 20 simultaneous claims.
    # Check all bounded candidates until one verified original is found, but
    # stop after at most three reads per invocation.
    # Rotate the bounded candidate slice every half hour so a missing mirror
    # cannot permanently starve a later document. CAS still admits one retry.
    from datetime import datetime, timezone
    offset = int(datetime.now(timezone.utc).timestamp() // 1800) % max(1, len(candidates))
    ordered = candidates[offset:] + candidates[:offset]
    for row in ordered[:3]:
        try:
            verified_digest = await verified_source(repository, bucket, row)
            if not isinstance(verified_digest, str) or not re.fullmatch(r'[0-9a-f]{64}', verified_digest):
                continue
        except Exception:
            continue
        try:
            result = await repository.run(UPDATE_SQL, (
                verified_digest, TRANSLATION_ATTEMPT_POLICY, row["id"], row["url"], row["external_id"], row["published_at"],
                row["translation_attempts"], row["translation_processed_at"],
                row["translation_error"], row["metadata_json"], row["content_sha256"],
                row.get("translated_pdf_key"),
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"]}
    return {"status": "no_verified_candidate"} if candidates else None


# All five discrepancies confirmed in #1133. The two transport variants
# require a separate exact extracted-source/checkpoint proof below.
READY_REPAIR_IDS = (7538, 7537, 5282, 1475, 292)
TRANSPORT_REPAIR_IDS = (1475, 292)
READY_GUARD = """
sd.id IN (7538,7537,5282,1475,292)
AND sd.translation_status='READY' AND sd.summary_status='READY'
AND sd.translation_processed_at IS NOT NULL
AND sd.translated_pdf_key IS NOT NULL
AND sd.document_type='CVM_IPE_METADATA'
AND sd.source_id IN (SELECT id FROM sources WHERE code='CVM')
AND date(sd.published_at) BETWEEN date('now','-24 months') AND date('now')
AND CASE WHEN json_valid(sd.metadata_json) THEN
 json_extract(sd.metadata_json,'$.is_latest_version')=1
 AND json_extract(sd.metadata_json,'$.translation_ready_repair_v1') IS NULL
 ELSE 0 END
"""
READY_SELECT_SQL = """
SELECT sd.id,sd.url,sd.external_id,sd.published_at,sd.translation_attempts,
 sd.translation_processed_at,sd.metadata_json,sd.content_sha256,sd.translated_pdf_key,
 'CVM' AS source_code
FROM source_documents sd WHERE """ + READY_GUARD + " AND " + BUSY + """
ORDER BY CASE sd.id WHEN 7538 THEN 0 WHEN 7537 THEN 1 WHEN 5282 THEN 2 WHEN 1475 THEN 3 ELSE 4 END
"""
READY_UPDATE_SQL = """
UPDATE source_documents AS sd
SET translation_status='PENDING',translation_attempts=2,
 translation_error=NULL,translation_processed_at=NULL,
 extraction_status='PENDING',summary_status='PENDING',
 metadata_json=json_set(metadata_json,'$.translation_ready_repair_v1',
 json_object('previous_attempts',translation_attempts,
 'previous_processed_at',translation_processed_at,'verified_pdf_sha256',?,
 'previous_pdf_key',translated_pdf_key,
 'queued_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + READY_GUARD + " AND " + BUSY + """
AND sd.id=? AND sd.url=? AND sd.external_id IS ?
AND sd.published_at=? AND sd.translation_attempts=?
AND sd.translation_processed_at=? AND sd.metadata_json=?
AND sd.content_sha256 IS ? AND sd.translated_pdf_key IS ?
"""


async def verified_ready_discrepancy(bucket, row):
    """Reconfirm an exact-source extra-number defect before hiding a READY PDF."""
    from bemobi_cvm_mirror import _read

    if not filing_identity(row["url"]):
        return None
    raw = await read_translation_mirror(bucket, row["url"], delivery=row["published_at"][:10])
    digest = hashlib.sha256(raw).hexdigest()
    exact = verified_pdf_hash(row, raw)
    if not exact:
        # Never infer byte equality from text. Permit only the two audited IDs,
        # the verified current CVM mirror, a known old digest and a checkpoint
        # bound to that digest AND the exact text of the current verified mirror.
        if (row.get("id") not in TRANSPORT_REPAIR_IDS
                or not is_safe_translated_key(row.get("translated_pdf_key") or "")):
            return None
        old_digest = row["translated_pdf_key"].split("/")[2]
        if old_digest == digest:
            return None
        if not (verified_pdf_hash({**row, "translated_pdf_key": None}, raw)
                or row.get("content_sha256") == old_digest):
            return None
    source = extract_pdf_text(raw)
    chunks = stable_chunks(source)
    if not chunks or len(chunks) > MAX_DOCUMENT_CHUNKS or len(source.strip()) < 80:
        return None
    if _ordered_normalized_values(source) != _ordered_normalized_values(
            "\n\n".join(chunk for _, chunk in chunks)):
        return None
    pdf = await _read(bucket, row["translated_pdf_key"], MAX_PDF_BYTES)
    body = verified_pdf_body(pdf, row["published_at"])
    if body is None or validate_preserved_values(source, body):
        return None
    source_counts = Counter(_ordered_normalized_values(source))
    body_counts = Counter(_ordered_normalized_values(body))
    if source_counts - body_counts or not body_counts - source_counts:
        return None
    if not exact:
        identity = _checkpoint_identity(old_digest, source, DEFAULT_WORKERS_AI_MODEL)
        record = json.loads(await _read(bucket, _checkpoint_key(identity), MAX_CHECKPOINT_BYTES))
        translated = record["translation"]
        if (record["identity"] != identity or not isinstance(translated, str)
                or not translated.strip()
                or hashlib.sha256(translated.encode()).hexdigest() != record["translation_sha256"]
                or Counter(_ordered_normalized_values(translated)) != body_counts):
            return None
    return digest


async def requeue_one_verified_ready(repository, bucket, provider):
    """One verified READY repair per idle invocation; no repeated reset."""
    if not isinstance(provider, WorkersAIProvider) or provider.model != DEFAULT_WORKERS_AI_MODEL:
        return None
    try:
        candidates = await repository.all(READY_SELECT_SQL, ())
    except Exception as exc:
        return {"status": "unavailable", "stage": "ready_select",
                "error_kind": recovery_error_kind(exc)}
    for row in candidates:
        try:
            digest = await verified_ready_discrepancy(bucket, row)
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                continue
        except Exception:
            continue
        try:
            result = await repository.run(READY_UPDATE_SQL, (
                digest, row["id"], row["url"], row["external_id"],
                row["published_at"], row["translation_attempts"], row["translation_processed_at"],
                row["metadata_json"], row["content_sha256"], row["translated_pdf_key"],
            ))
        except Exception as exc:
            return {"status": "unavailable", "stage": "ready_update",
                    "error_kind": recovery_error_kind(exc)}
        if int(getattr(getattr(result, "meta", None), "changes", 0)) == 1:
            return {"status": "requeued", "document_id": row["id"], "kind": "ready_repair"}
    return None
