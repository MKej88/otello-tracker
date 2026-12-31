"""Read-only incident diagnosis for known Bemobi translation and PDF failures."""
from __future__ import annotations

import argparse
import asyncio
import http.cookiejar
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections import Counter
import urllib.request
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from reactivate_bemobi_translation_documents import d1_client, verify_stored_document
from mirror_bemobi_translation_queue import ROOT, NoRedirect, MirrorFailure, build_document, bounded_read
from bemobi_7540_normalization import MAX_PADDING, PADDING
from bemobi_cvm_mirror import MAX_INDEX, MAX_PDF
from bemobi_cvm_rad import filing_identity
from bemobi_translation_mirror import manifest_key, read_translation_mirror
from bemobi_translation_keys import matches_original
from bemobi_percentage_words import reconcile_percentage_words
from pypdf import PdfReader
from bemobi_financial_rows import TABLE_REJECTIONS, financial_row_signature, plan_financial_rows
from bemobi_ir_translation_intake import DOCUMENT_TYPE, official_identity
from bemobi_ir_news import STATE_KEY
from bemobi_web_refresh import _official_mziq_document_fallbacks
from bemobi_document_translation import (
    AI_ERROR_CODES, MAX_DOCUMENT_CHUNKS, MAX_CHUNK_CHARACTERS, _VALUE_RE,
    detect_language, extract_pdf_text, stable_chunks, validate_preserved_values,
    _protected_value_input, _restore_protected_values, _legacy_stable_chunks, _ordered_normalized_values,
    numeric_occurrences_match, is_safe_translated_key, translated_object_key,
    _checkpoint_identity, _checkpoint_key, _part_identity, _validated_checkpoint, MAX_CHECKPOINT_BYTES, TRANSLATOR_VERSION,
    DEFAULT_WORKERS_AI_MODEL, render_norwegian_pdf, recovery_source_digest,
    TRANSLATION_ATTEMPT_POLICY, RECOVERY_ERROR_KINDS, recovery_error_kind,
)
from bemobi_native_value_replay import (
    REPLAY_PARTS, PREFIX as NATIVE_REPLAY_PREFIX, IMMUTABLE_PREFIX, IMMUTABLE_PREVIOUS_PREFIX, FRAGMENT_PREFIX,
    replay_leaf, safe_replay_result,
    marker_diagnostic as marker_diagnostic, replay_one as replay_one,
)
from bemobi_translation_recovery import (
    FORMAT_1612_CASES, TERMS_250_GUARD, TERMS_250_CHUNK_SHA256,
    GUARD as CAMPAIGN_GUARD, BUSY as CAMPAIGN_IDLE, SELECT_SQL as CAMPAIGN_SELECT_SQL,
    NUMERIC_1207_GUARD, HASH_1475_GUARD, hash_1475_retry_open, BUSY,
    BATCH_1475_GUARD, batch_1475_retry_open,
    EDGE_1475_GUARD, edge_1475_retry_open,
    FORMAT_1475_GUARD, format_1475_retry_open,
    TEXT_ONLY_GUARD, TEXT_ONLY_CASES, text_only_retry_open,
)

IDS = (7538, 7537, 5282, 1475, 292, 306, 8624, 287, 301, 7536, 298, 311, 297, 8702, 8703)
IR_IDS = frozenset({8702, 8703})
FORMAT_DELIVERIES = {case[0]: case[1] for case in FORMAT_1612_CASES}
READY_AUDIT_IDS = (7538, 7537, 5282, 1475, 292, 8702, 7536, 306, 8624, *FORMAT_DELIVERIES)


def expected_source(document_id):
    return 'BEMOBI_IR' if document_id in IR_IDS else 'CVM'
PDF_PROBE_IDS = frozenset({306, 8624})
AI_CATEGORIES = frozenset({
    'timeout', 'quota', 'capacity', 'account_access', 'model_unavailable',
    'request_too_large', 'invalid_request', 'provider_error', 'binding_error',
    'invalid_response', 'truncated', 'empty_response', 'probe_validation',
})
SQL = """
SELECT sd.id AS document_id, s.code AS source, sd.url, substr(sd.published_at,1,10) AS delivery,
       sd.translation_status AS status, sd.translation_attempts AS attempts,
       sd.translation_error AS error, sd.external_id, sd.document_type,
       CASE WHEN sd.translation_status IN ('FAILED','PENDING') AND sd.translation_attempts BETWEEN 1 AND 2
            THEN CASE WHEN sd.translation_processed_at IS NULL OR sd.translation_processed_at < strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')
                      THEN 'eligible' ELSE 'cooldown' END
            ELSE 'not_applicable' END AS retry_state,
       CASE WHEN sd.translation_status IN ('FAILED','PENDING') AND sd.translation_attempts BETWEEN 1 AND 2
            THEN strftime('%Y-%m-%dT%H:%M:%SZ',sd.translation_processed_at,'+6 hours') ELSE NULL END AS retry_after
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code=? AND sd.id=?
"""


IR_SNAPSHOT_SQL = """
SELECT json_extract(j.value,'$.id') AS id,
       json_extract(j.value,'$.date') AS date,
       json_extract(j.value,'$.url') AS url
FROM runtime_state rs, json_each(rs.value,'$.rows') j
WHERE rs.key=? AND json_extract(j.value,'$.date')=?
  AND json_extract(j.value,'$.url')=?
LIMIT 2
"""


def ir_record(row, query):
    if row.get("document_type") != DOCUMENT_TYPE or not isinstance(row.get("url"), str):
        return None
    matches = query(IR_SNAPSHOT_SQL, (STATE_KEY, row["delivery"], row["url"]))["results"]
    if len(matches) != 1:
        return None
    record = matches[0]
    identity = official_identity(record)
    if (not identity or identity != row.get("external_id")
            or record.get("date") != row["delivery"] or record.get("url") != row["url"]):
        return None
    return {"document_id": row["document_id"], "record": record, "external_id": identity}


def diagnose_ir(item, opener, *, verify=None):
    record = item["record"]
    if (item["document_id"] not in IR_IDS or not official_identity(record)
            or official_identity(record) != item["external_id"]):
        raise ValueError("Ubekreftet IR-identitet")
    url = record["url"]
    candidates = [url, *_official_mziq_document_fallbacks(url)]
    for candidate in candidates:
        try:
            req = urllib.request.Request(candidate, headers={"Accept": "application/pdf"})
            with opener.open(req, timeout=40) as response:
                if response.status != 200 or response.geturl() != candidate:
                    raise ValueError("Uventet IR-respons")
                raw = bounded_read(response, MAX_PDF)
            if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
                raise ValueError("Ugyldig PDF")
            reader = PdfReader(io.BytesIO(raw), strict=True)
            if reader.is_encrypted or not reader.pages:
                raise ValueError("PDF kan ikke leses")
            metrics = source_metrics(extract_pdf_text(raw))
            if verify is not None:
                verify(raw)
            return {"original": "verified_ir_snapshot_pdf", "route": "original" if candidate == url else "official_alternative",
                    "pdf_sha256": hashlib.sha256(raw).hexdigest(), "pages": len(reader.pages), **metrics}
        except Exception:
            continue
    return {"original": "ir_pdf_not_verified"}


VALUE_FAILURE_IDS = (292, 287, 7536)
# Bound the indexed job-run history first; extract only the selected document
# traces, never entire job metadata or raw provider responses.
VALUE_HISTORY_SQL = """
WITH recent AS (
  SELECT id, started_at, metadata_json FROM job_runs
  WHERE job_name IN ('cloudflare_fast_refresh','cloudflare_full_refresh')
    AND started_at >= strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 days')
  ORDER BY id DESC LIMIT 400
)
SELECT recent.id AS run_id, recent.started_at,
       json_extract(d.value,'$.document_id') AS document_id,
       d.value AS trace
FROM recent, json_each(
  CASE WHEN json_valid(recent.metadata_json) THEN recent.metadata_json ELSE '{}' END,
  '$.steps.bemobi_translation.diagnostics') d
WHERE json_extract(d.value,'$.document_id')=?
  AND json_extract(d.value,'$.outcome')='error'
ORDER BY recent.id DESC LIMIT 4
"""
TRACE_COUNTERS = (
    "source_chunks", "source_characters", "source_value_split_mismatch", "value_missing_count", "value_chunk_retries",
    "value_chunk_splits", "protected_value_attempts", "protected_value_recovered",
    "protected_value_leaf_attempts", "protected_value_leaf_recovered",
    "immutable_row_attempts", "immutable_row_recovered",
    "table_attempts", "table_fallbacks", "table_rows_unverified",
    "table_batch_attempts", "table_batch_recovered", "numeric_recovery_attempts",
    "numeric_recovery_calls", "numeric_recovery_successes", "numeric_recovery_partial_fields", "numeric_recovery_edge_recovered", "ai_provider_calls",
    "ai_binding_calls", "ai_responses", "parts_saved", "parts_reused",
)



IMMUTABLE_REJECTIONS = frozenset({
    "source_ineligible", "segment_limit", "payload_limit", "response_shape",
    "invalid_json", "invalid_json_fence", "duplicate_json_key", "json_extra_data",
    "key_mismatch", "fragment_type", "fragment_content",
    "fragment_empty", "fragment_digit", "fragment_line_break",
    "fragment_reserved_marker", "fragment_nonalpha_edge",
    "row_values_mismatch", "ordered_values_mismatch", "financial_signature_mismatch",
    "missing_values", "parent_table_signature_mismatch",
})


FAILURE_STAGES = frozenset({
    "claim", "download", "deduplication", "pdf_extraction", "translation",
    "value_validation", "summary", "archive", "database_write",
})
FAILURE_TYPES = frozenset({
    "ValueError", "RuntimeError", "TypeError", "KeyError", "AttributeError",
    "TimeoutError", "HTTPError", "URLError", "OSError", "MemoryError",
    "ConnectionError", "PdfReadError", "WorkersAIError", "SummaryFormatError",
    "NumericOccurrenceError", "ValuePreservationError", "FinancialRowPreservationError",
})


def safe_failure_location(error):
    # Only fixed stage/class names, never the free-form exception message.
    if not isinstance(error, str):
        return {}
    fields = error.split(":", 2)
    if len(fields) != 3 or fields[0] not in FAILURE_STAGES:
        return {}
    return {"error_stage": fields[0],
            "error_type": fields[1] if fields[1] in FAILURE_TYPES else "other"}


def safe_failure_trace(row, document_id):
    trace = json.loads(row["trace"]) if isinstance(row.get("trace"), str) else row.get("trace")
    if (not isinstance(trace, dict) or trace.get("document_id") != document_id
            or trace.get("outcome") != "error"):
        return None
    result = {"document_id": document_id, "history": "failed_attempt"}
    if trace.get("stage") in FAILURE_STAGES:
        result["stage"] = trace["stage"]
    for key, allowed in (
        ("translation_checkpoint", ("reused", "saved", "write_failed", "missing", "not_found", "invalid")),
        ("pdf_readback", ("verified", "failed", "not_run")),
    ):
        if trace.get(key) in allowed:
            result[key] = trace[key]
    if type(row.get("run_id")) is int and row["run_id"] > 0:
        result["run_id"] = row["run_id"]
    started = row.get("started_at")
    if isinstance(started, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", started):
        result["started_at"] = started
    for key in TRACE_COUNTERS:
        count = trace.get(key)
        if type(count) is int and 0 <= count <= 1_000_000:
            result[key] = count
    numeric_rejection = trace.get("numeric_recovery_rejection")
    if numeric_rejection in ("source_ineligible", "fragment_limit", "source_digit",
                             "call_budget", "invalid_batch", "incomplete", "reconstruction_mismatch"):
        result["numeric_recovery_rejection"] = numeric_rejection
    from bemobi_numeric_recovery import BATCH_FAILURE_DETAILS, EDGE_CLASSES
    for key in ("numeric_edge_first_class", "numeric_edge_last_class"):
        value = trace.get(key)
        if isinstance(value, str) and value in EDGE_CLASSES:
            result[key] = value
    detail = trace.get("numeric_recovery_batch_detail")
    if isinstance(detail, str) and detail in BATCH_FAILURE_DETAILS:
        result["numeric_recovery_batch_detail"] = detail
    phase = trace.get("numeric_recovery_batch_phase")
    if phase in ("batch", "single_text", "single_json", "split"):
        result["numeric_recovery_batch_phase"] = phase
    failed_chunk = trace.get("numeric_recovery_failed_chunk")
    if isinstance(failed_chunk, str) and re.fullmatch(r"chunk-\d{4}", failed_chunk):
        result["numeric_recovery_failed_chunk"] = failed_chunk
    table_rejection = trace.get("table_batch_rejection")
    if isinstance(table_rejection, str) and table_rejection in TABLE_REJECTIONS:
        result["table_batch_rejection"] = table_rejection
    envelope = trace.get("table_json_envelope")
    if envelope in ("plain", "fenced"):
        result["table_json_envelope"] = envelope
    rejection = trace.get("immutable_row_rejection")
    if isinstance(rejection, str) and rejection in IMMUTABLE_REJECTIONS:
        result["immutable_row_rejection"] = rejection
    chunk = trace.get("value_failed_chunk")
    if isinstance(chunk, str) and re.fullmatch(r"chunk-\d{4}(?:-[12]){0,2}", chunk):
        result["value_failed_chunk"] = chunk
    kinds = trace.get("value_missing_kinds")
    if isinstance(kinds, dict):
        result["value_missing_kinds"] = {
            key: kinds[key] for key in ("currency", "percent", "date", "other")
            if type(kinds.get(key)) is int and 0 <= kinds[key] <= 1_000_000
        }
    return result


def collect_value_history(query):
    for document_id in VALUE_FAILURE_IDS:
        try:
            rows = query(VALUE_HISTORY_SQL, (document_id,))["results"]
            safe = [safe_failure_trace(row, document_id) for row in rows[:4]]
            safe = [item for item in safe if item is not None]
            if not safe:
                print(json.dumps({"document_id": document_id, "history": "not_found"}))
            for item in safe:
                print(json.dumps(item, sort_keys=True))
        except Exception:
            print(json.dumps({"document_id": document_id, "history": "unavailable"}))


def prepare_replay(folder, document_id, source):
    leaf = replay_leaf(document_id, source)
    if leaf is None or "ZXQVALUE" in leaf.upper():
        print(json.dumps({"document_id": document_id, "replay": "source_shape_mismatch"}))
        return
    masked, values = _protected_value_input(leaf)
    print(json.dumps({"document_id": document_id, "replay": "exact_path_reconstructed",
                      "chunk": REPLAY_PARTS[document_id][0], "characters": len(leaf),
                      "unique_values": len(validate_preserved_values(leaf, "")),
                      "markers": len(values), "identity_roundtrip": _restore_protected_values(masked, values) == leaf}))


def collect_native_replay(query):
    for document_id in REPLAY_PARTS:
        try:
            rows = query("SELECT value FROM runtime_state WHERE key=?", (NATIVE_REPLAY_PREFIX + str(document_id),))["results"]
            result = safe_replay_result(json.loads(rows[0]["value"])) if len(rows) == 1 else {"replay": "not_run"}
        except Exception:
            result = {"replay": "unavailable"}
        print(json.dumps({"document_id": document_id, "native_replay": result}, sort_keys=True))


def collect_immutable_replay(query, *, prefix=IMMUTABLE_PREFIX, label="immutable_replay", ids=REPLAY_PARTS):
    for document_id in ids:
        try:
            rows = query("SELECT value FROM runtime_state WHERE key=?", (prefix + str(document_id),))["results"]
            result = safe_replay_result(json.loads(rows[0]["value"])) if len(rows) == 1 else {"replay": "not_run"}
        except Exception:
            result = {"replay": "unavailable"}
        print(json.dumps({"document_id": document_id, label: result}, sort_keys=True))


def classify_error(error):
    # Only fixed labels and bounded numeric fields may leave this function.
    error = error if isinstance(error, str) else ""
    if "Tallrekkefølgen kan ikke bevares ved tekstoppdeling" in error:
        return {"reason": "source_value_split_mismatch"}
    if "Dokumentet overskrider sikker behandlingsgrense" in error:
        return {"reason": "max_document_chunks"}
    match = re.search(r"verdikontroll feilet \((\d{1,6}) mangler\)", error)
    if match:
        return {"reason": "missing_values", "missing_count": int(match.group(1))}
    if "Finansielle tabellrader kunne ikke verifiseres" in error:
        return {"reason": "financial_rows_unverified"}
    if "verdikontroll feilet" in error or error.startswith("value_validation:"):
        return {"reason": "value_validation_unknown"}
    if "WorkersAIError" in error:
        match = re.search(r"\bai_code=(\d{4})\b", error)
        code = int(match.group(1)) if match else None
        result = {"reason": "ai_error", "ai_code": code if code in AI_ERROR_CODES else None}
        category = re.search(r"\bai_category=([a-z_]{1,40})(?:;|$)", error)
        if category and category.group(1) in AI_CATEGORIES:
            result["ai_category"] = category.group(1)
        http = re.search(r"\bai_http=([45]\d{2})(?:;|$)", error)
        if http:
            result["ai_http"] = int(http.group(1))
        return result
    if "krever OCR" in error:
        return {"reason": "ocr_required"}
    if "originaldokument HTTP " in error:
        match = re.search(r"originaldokument HTTP ([1-5]\d{2})\b", error)
        return {"reason": "download_http", "http": int(match.group(1)) if match else None}
    return {"reason": "unknown" if error else "no_error"}


def source_metrics(text):
    chunks = stable_chunks(text)
    joined = "\n\n".join(chunk for _, chunk in chunks)
    legacy = _legacy_stable_chunks(text)
    legacy_joined = "\n\n".join(chunk for _, chunk in legacy)
    table_parts = [chunk for _, chunk in chunks if plan_financial_rows(chunk) is not None]
    return {
        "financial_table_parts": len(table_parts),
        "financial_table_rows": sum(len(financial_row_signature(chunk)) for chunk in table_parts),
        "language": detect_language(text),
        "characters": len(text),
        "chunks": len(chunks),
        "chunk_limit": MAX_DOCUMENT_CHUNKS,
        "chunk_characters": MAX_CHUNK_CHARACTERS,
        "exceeds_limit": len(chunks) > MAX_DOCUMENT_CHUNKS,
        "values_lost_by_chunking": len(validate_preserved_values(text, joined)),
        "legacy_values_lost_by_chunking": len(validate_preserved_values(text, legacy_joined)),
        "ordered_source_values_preserved": _ordered_normalized_values(text) == _ordered_normalized_values(joined),
        "chunk_repair_used": chunks != legacy,
        "max_unique_values_per_chunk": max(
            (len(validate_preserved_values(chunk, "")) for _, chunk in chunks), default=0),
    }


# The fixed incident sample remains intact. Inventory the entire error queue
# independently, with explicit completeness and a bounded readback budget.
MAX_QUEUE_DETAILS = 100
MAX_QUEUE_R2_EXTRA = 24
QUEUE_TOTALS_SQL = """
SELECT s.code AS source, sd.translation_status AS status, COUNT(*) AS total,
 SUM(CASE WHEN sd.translation_status='FAILED' AND sd.translation_attempts>=3 THEN 1 ELSE 0 END) AS exhausted,
 SUM(CASE WHEN sd.translation_status='PENDING' AND COALESCE(trim(sd.translation_error),'')<>'' THEN 1 ELSE 0 END) AS retry_pending,
 SUM(CASE WHEN sd.translation_status='PROCESSING' AND (sd.translation_processed_at IS NULL
    OR sd.translation_processed_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours')) THEN 1 ELSE 0 END) AS stale_processing
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code IN ('CVM','BEMOBI_IR')
 AND sd.translation_status IN ('FAILED','PENDING','PROCESSING','READY','NOT_REQUIRED')
GROUP BY s.code,sd.translation_status
"""
QUEUE_DETAILS_SQL = """
SELECT sd.id AS document_id,s.code AS source,sd.translation_status AS status,
 sd.translation_attempts AS attempts,sd.translation_error AS error,
 sd.translation_processed_at AS processed_at,substr(sd.published_at,1,10) AS delivery,
 sd.url,sd.document_type,COUNT(*) OVER () AS queue_total,
 CASE WHEN s.code='CVM' AND json_valid(sd.metadata_json) THEN
   CASE json_extract(sd.metadata_json,'$.is_latest_version') WHEN 1 THEN 'latest'
     WHEN 0 THEN 'superseded' ELSE 'unknown' END
   WHEN s.code='CVM' THEN 'unknown' ELSE 'not_applicable' END AS version,
 CASE WHEN date(sd.published_at) BETWEEN date('now','-24 months') AND date('now')
   THEN 1 ELSE 0 END AS within_24_months,
 CASE WHEN sd.translation_status='PROCESSING' THEN
   CASE WHEN sd.translation_processed_at IS NULL OR sd.translation_processed_at <
     strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours') THEN 'stale_processing'
     ELSE 'processing' END
   WHEN sd.translation_attempts>=3 THEN 'exhausted'
   WHEN sd.translation_attempts=0 AND sd.translation_status='PENDING' THEN 'eligible'
   WHEN sd.translation_attempts<3 AND (sd.translation_processed_at IS NULL
     OR sd.translation_processed_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-6 hours'))
     THEN 'eligible'
   WHEN sd.translation_attempts BETWEEN 0 AND 2 THEN 'cooldown'
   ELSE 'unknown' END AS retry_state
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code IN ('CVM','BEMOBI_IR') AND (
 sd.translation_status IN ('FAILED','PROCESSING')
 OR (sd.translation_status='PENDING' AND COALESCE(trim(sd.translation_error),'')<>''))
ORDER BY sd.id LIMIT ?
"""
QUEUE_HISTORY_SQL = """
WITH recent AS (
 SELECT id,started_at,metadata_json FROM job_runs
 WHERE job_name IN ('cloudflare_fast_refresh','cloudflare_full_refresh')
 AND started_at>=strftime('%Y-%m-%dT%H:%M:%fZ','now','-7 days')
 ORDER BY id DESC LIMIT 400
), traces AS (
 SELECT recent.id AS run_id,recent.started_at,
 json_extract(d.value,'$.document_id') AS document_id,d.value AS trace,
 ROW_NUMBER() OVER (PARTITION BY json_extract(d.value,'$.document_id') ORDER BY recent.id DESC) AS seq
 FROM recent,json_each(CASE WHEN json_valid(recent.metadata_json) THEN recent.metadata_json
   ELSE '{}' END,'$.steps.bemobi_translation.diagnostics') d
 WHERE json_extract(d.value,'$.document_id') IN
   (SELECT value FROM json_each(?))
 AND json_extract(d.value,'$.outcome')='error'
)
SELECT run_id,started_at,document_id,trace FROM traces WHERE seq=1 ORDER BY document_id
"""


# Distinct bounded history for the two interrupted documents, including durable
# progress events. Do not change the queue's latest-failure diagnostic.
CHECKPOINT_HISTORY_IDS = (253, 296)
CHECKPOINT_HISTORY_SQL = QUEUE_HISTORY_SQL.replace(
    "AND json_extract(d.value,'$.outcome')='error'",
    "AND json_extract(d.value,'$.outcome') IN ('error','progress')",
).replace("WHERE seq=1 ORDER BY document_id", "WHERE seq<=4 ORDER BY document_id,seq")


# Bound the scan to the gap between the last verified checkpoint (6431) and
# terminal exhaustion (6444) for document 296. Rows without a document trace
# describe refresh health only, not which document was being translated.
INTERRUPTED_REFRESH_SQL = """
SELECT id AS run_id,
 CASE job_name WHEN 'cloudflare_fast_refresh' THEN 'fast'
   WHEN 'cloudflare_full_refresh' THEN 'full' END AS job,
 CASE status WHEN 'SUCCESS' THEN 'SUCCESS' WHEN 'PARTIAL' THEN 'PARTIAL'
   WHEN 'FAILED' THEN 'FAILED' WHEN 'RUNNING' THEN 'RUNNING' ELSE 'other' END AS status,
 CASE WHEN finished_at IS NULL THEN 0 ELSE 1 END AS finished,
 CASE
   WHEN error_message = 'Refresh ended without finalizing job_run; reconciled as FAILED when the writer lock became available'
     THEN 'orphaned_writer'
   WHEN error_message IS NULL OR error_message = '' THEN 'none'
   ELSE 'other' END AS end_kind,
 CASE WHEN json_valid(metadata_json) THEN
   CASE WHEN json_type(metadata_json, '$.steps.bemobi_translation') = 'object' THEN 1 ELSE 0 END
   ELSE 0 END AS translation_recorded
FROM job_runs WHERE id BETWEEN 6432 AND 6443
 AND job_name IN ('cloudflare_fast_refresh','cloudflare_full_refresh')
ORDER BY id LIMIT 12
"""


def collect_interrupted_refresh_window(query):
    """Report enums and presence flags only, without unfinished job attribution."""
    try:
        rows = query(INTERRUPTED_REFRESH_SQL, ())["results"]
        if not isinstance(rows, list) or len(rows) > 12:
            raise ValueError("Unexpected refresh row count")
        fields = {
            "job": ("fast", "full"),
            "status": ("SUCCESS", "PARTIAL", "FAILED", "RUNNING", "other"),
            "end_kind": ("orphaned_writer", "none", "other"),
            "finished": (0, 1),
            "translation_recorded": (0, 1),
        }
        checked = []
        previous_id = 6431
        for row in rows:
            run_id = row.get("run_id")
            if (type(run_id) is not int or not previous_id < run_id < 6444
                or any(row.get(key) not in options for key, options in fields.items())):
                raise ValueError("Unexpected refresh row")
            checked.append({"run_id": run_id, **{key: row[key] for key in fields}})
            previous_id = run_id
        result = {"attribution": "refresh_only", "runs": checked}
    except Exception:
        result = "unavailable"
    print(json.dumps({"interrupted_refresh_window_296": result}, sort_keys=True))


def collect_checkpoint_history(folder, query):
    targets = {}
    history = []
    try:
        rows = query(CHECKPOINT_HISTORY_SQL, (json.dumps(CHECKPOINT_HISTORY_IDS),))["results"]
        if len(rows) > 8:
            raise ValueError("Too many checkpoint traces")
        counts = Counter()
        for row in rows:
            doc = row.get("document_id")
            if type(doc) is not int or doc not in CHECKPOINT_HISTORY_IDS:
                raise ValueError("Unexpected checkpoint document")
            counts[doc] += 1
            if counts[doc] > 4:
                raise ValueError("Too many traces for document")
            trace = json.loads(row["trace"]) if isinstance(row.get("trace"), str) else row.get("trace")
            if not isinstance(trace, dict) or trace.get("document_id") != doc:
                continue
            if trace.get("outcome") == "error":
                safe = safe_failure_trace(row, doc)
                if safe is not None:
                    history.append(safe)
                continue
            if trace.get("outcome") != "progress" or trace.get("translation_checkpoint") != "progress":
                continue
            saved, reused, total = (trace.get(k) for k in ("parts_saved", "parts_reused", "parts_total"))
            if (not all(type(value) is int and 0 <= value <= MAX_DOCUMENT_CHUNKS
                        for value in (saved, reused, total))
                    or saved < 1 or not 1 <= saved + reused < total):
                continue
            safe = {"document_id": doc, "history": "progress", "parts_saved": saved,
                    "parts_reused": reused, "parts_total": total}
            if type(row.get("run_id")) is int and row["run_id"] > 0:
                safe["run_id"] = row["run_id"]
            started = row.get("started_at")
            if isinstance(started, str) and re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", started):
                safe["started_at"] = started
            history.append(safe)
            # A past progress event only establishes the last visited slot for
            # that event; the current readback must validate the exact object.
            targets.setdefault(doc, {"document_id": doc, "slot": saved + reused, "total": total})
    except Exception:
        targets, history = {}, "unavailable"
    (folder / "checkpoint-targets.json").write_text(json.dumps(list(targets.values())), encoding="utf-8")
    print(json.dumps({"interrupted_checkpoint_history": history}, sort_keys=True))



def queue_reason(error):
    if isinstance(error, str) and "Maksimalt antall behandlingsforsøk etter avbrutt kjøring" in error:
        return {"reason": "interrupted_exhausted"}
    return classify_error(error)


def queue_detail(row):
    doc = row.get("document_id")
    source = row.get("source")
    status = row.get("status")
    if (type(doc) is not int or doc<=0 or source not in ("CVM","BEMOBI_IR")
            or status not in ("FAILED","PENDING","PROCESSING")):
        raise ValueError("Ugyldig køidentitet")
    attempts = row.get("attempts")
    processed = row.get("processed_at")
    try:
        delivery = date.fromisoformat(row["delivery"]).isoformat()
    except (TypeError, ValueError, KeyError):
        delivery = None
    version = row.get("version")
    state = row.get("retry_state")
    reason = queue_reason(row.get("error"))
    if state not in ("eligible","cooldown","exhausted","processing","stale_processing"):
        state = "unknown"
    if state in ("eligible","cooldown","processing"):
        action = "ordinary_queue"
    elif state == "stale_processing" or reason["reason"] == "interrupted_exhausted":
        action = "investigate_interruption"
    elif version == "superseded":
        action = "review_version_scope"
    elif reason["reason"] == "financial_rows_unverified":
        action = "financial_rows"
    elif reason["reason"] in ("missing_values","value_validation_unknown"):
        action = "value_preservation"
    elif reason["reason"] == "ai_error":
        action = "provider_diagnostics"
    elif reason["reason"] in ("download_http","ocr_required","max_document_chunks","source_value_split_mismatch"):
        action = "source_or_extraction"
    else:
        action = "review_unknown"
    return {
        "document_id":doc,"source":source,"status":status,"delivery":delivery,
        "attempts":attempts if type(attempts) is int and 0<=attempts<=100 else None,
        "processed_at":processed if isinstance(processed,str) and re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z",processed) else None,
        "version":version if version in ("latest","superseded","not_applicable") else "unknown",
        "within_24_months":row.get("within_24_months")==1,
        "retry_state":state,"next_review":action,**reason,**safe_failure_location(row.get("error")),
    }


def collect_failure_queue(folder, query):
    """Current whole-queue metadata, not a claim that a historical trace proves root cause."""
    totals = query(QUEUE_TOTALS_SQL, ())["results"]
    counts = Counter()
    for row in totals:
        if (row.get("source") not in ("CVM","BEMOBI_IR")
                or row.get("status") not in ("FAILED","PENDING","PROCESSING","READY","NOT_REQUIRED")):
            raise ValueError("Uventet køstatus")
        for key in ("total","exhausted","retry_pending","stale_processing"):
            if type(row.get(key)) is not int or row[key]<0:
                raise ValueError("Ugyldig køtelling")
        counts[row["status"].lower()] += row["total"]
        for key in ("exhausted","retry_pending","stale_processing"):
            counts[key] += row[key]
    expected = counts["failed"] + counts["retry_pending"] + counts["processing"]
    rows = query(QUEUE_DETAILS_SQL, (MAX_QUEUE_DETAILS,))["results"]
    if len(rows)>MAX_QUEUE_DETAILS:
        raise ValueError("Kødetaljene overskrider grensen")
    details = [queue_detail(row) for row in rows]
    ids = [row["document_id"] for row in details]
    if len(set(ids))!=len(ids):
        raise ValueError("Duplikat i kødetaljer")
    # Two snapshots can differ while the worker is processing; do not call
    # the inventory complete when counts disagree or the cap truncates it.
    actual = rows[0]["queue_total"] if rows else 0
    complete = (type(actual) is int and actual==expected==len(rows)
                and all(row.get("queue_total")==actual for row in rows))
    print(json.dumps({"failure_queue_summary":{key:counts[key] for key in
        ("ready","failed","exhausted","pending","retry_pending","processing","stale_processing","not_required")},
        "detail_total":actual,"detail_rows":len(rows),"complete":complete,
        "failed_by_reason":dict(Counter(row["reason"] for row in details if row["status"]=="FAILED")),
        "failed_by_next_review":dict(Counter(row["next_review"] for row in details if row["status"]=="FAILED"))},
        sort_keys=True))
    for row in details:
        print(json.dumps({"failure_queue_document":row},sort_keys=True))
    try:
        traces = query(QUEUE_HISTORY_SQL,(json.dumps(ids),))["results"] if ids else []
        if len(traces)>len(ids):
            raise ValueError("For mange historiske spor")
        by_id = {}
        for row in traces:
            doc = row.get("document_id")
            if type(doc) is int and doc in ids:
                safe = safe_failure_trace(row,doc)
                if safe is not None:
                    by_id[doc]=safe
        for doc in ids:
            print(json.dumps({"document_id":doc,"failure_queue_history":by_id.get(doc,{"history":"not_found"})},
                sort_keys=True))
    except Exception:
        print(json.dumps({"failure_queue_history":"unavailable"}))
    # Only verified CVM identity candidates outside the original fixed sample.
    # Extra files are local to the runner; no raw URL or error reaches logs.
    extra = []
    for row,info in zip(rows,details,strict=True):
        interrupted = (info["document_id"] == 250 and info["status"] == "PROCESSING"
                       and info["delivery"] == "2025-03-20" and info["version"] == "latest")
        if ((info["status"] == "FAILED" or interrupted) and info["source"]=="CVM"
                and info["document_id"] not in IDS and info["delivery"]
                and row.get("document_type")=="CVM_IPE_METADATA"
                and isinstance(row.get("url"),str) and filing_identity(row["url"])):
            extra.append({"document_id":info["document_id"],"delivery":info["delivery"],"url":row["url"]})
    print(json.dumps({"failure_queue_extra_r2_candidates":len(extra),
        "selected":min(len(extra),MAX_QUEUE_R2_EXTRA)},sort_keys=True))
    (folder/"queue-originals.json").write_text(json.dumps(extra[:MAX_QUEUE_R2_EXTRA]),encoding="utf-8")
    return details


def load_queue_originals(folder):
    path = folder/"queue-originals.json"
    if not path.is_file():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(rows,list) or len(rows)>MAX_QUEUE_R2_EXTRA
            or any(not isinstance(row,dict) or type(row.get("document_id")) is not int
                or row["document_id"]<=0 or row["document_id"] in IDS
                or not isinstance(row.get("delivery"),str)
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",row["delivery"])
                or not isinstance(row.get("url"),str) or not filing_identity(row["url"]) for row in rows)
            or len({row["document_id"] for row in rows})!=len(rows)):
        raise ValueError("Uventede ekstra køoriginaler")
    return rows


# Reuse the real Worker eligibility predicate rather than inventing a second
# recovery policy. SQL extracts only fixed labels/counts, never raw metadata.
CAMPAIGN_ELIGIBILITY_SQL = """
SELECT sd.id AS document_id,
 CASE WHEN """ + CAMPAIGN_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_attempt_policy')=? THEN 'current'
        WHEN json_extract(sd.metadata_json,'$.translation_attempt_policy') IS NULL THEN 'unrecorded'
        ELSE 'older_or_other' END ELSE 'invalid_metadata' END AS attempt_policy,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_numeric_recovery_v1') IS NULL
        THEN 0 ELSE 1 END ELSE 0 END AS campaign_marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code IN ('CVM','BEMOBI_IR') AND sd.translation_status='FAILED'
ORDER BY sd.id LIMIT 101
"""
CAMPAIGN_IDLE_SQL = "SELECT CASE WHEN " + CAMPAIGN_IDLE + " THEN 1 ELSE 0 END AS idle"
CAMPAIGN_RUNS_SQL = """
WITH recent AS (
 SELECT id,started_at,
 CASE WHEN json_valid(metadata_json) THEN metadata_json ELSE '{}' END AS safe_metadata
 FROM job_runs WHERE job_name IN ('cloudflare_fast_refresh','cloudflare_full_refresh')
 AND started_at>=strftime('%Y-%m-%dT%H:%M:%fZ','now','-24 hours')
 ORDER BY id DESC LIMIT 64
)
SELECT id AS run_id,started_at,
 json_extract(safe_metadata,'$.steps.bemobi_translation.selected') AS selected,
 json_extract(safe_metadata,'$.steps.bemobi_translation.failed') AS failed,
 json_extract(safe_metadata,'$.steps.bemobi_translation.completed') AS completed,
 json_extract(safe_metadata,'$.steps.bemobi_translation.ai_probe.status') AS probe,
 json_extract(safe_metadata,'$.steps.bemobi_translation.numeric_recovery_campaign.status') AS campaign,
 json_extract(safe_metadata,'$.steps.bemobi_translation.numeric_recovery_campaign.document_id') AS document_id,
 json_extract(safe_metadata,'$.steps.bemobi_translation.numeric_recovery_campaign.stage') AS campaign_stage,
 json_extract(safe_metadata,'$.steps.bemobi_translation.numeric_recovery_campaign.error_kind') AS campaign_error_kind
FROM recent ORDER BY id DESC
"""


def _campaign_read_error(exc):
    # D1 HTTP error bodies may contain SQL/source data. Inspect a bounded
    # body only to classify fixed error kinds, never emit it or persist it.
    kind = recovery_error_kind(exc)
    status = getattr(exc, "code", None)
    if type(exc).__name__ == "HTTPError":
        try:
            payload = json.loads(exc.read(16384))
            errors = payload.get("errors", [])
            for error in errors[:8] if isinstance(errors, list) else []:
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    specific = recovery_error_kind(RuntimeError(error["message"]))
                    if specific != "runtime_error":
                        kind = specific
                        break
        except Exception:
            pass
    result = {"error_kind": kind}
    if type(status) is int and 400 <= status <= 599:
        result["http"] = status
    return result


def collect_campaign_evidence(query):
    # Reproduce the exact Worker SELECT using the read-only credential.
    # Independently evaluate the busy predicate so one failing query cannot
    # hide the other results. Only candidate IDs leave this process.
    try:
        candidates = query(CAMPAIGN_SELECT_SQL, (TRANSLATION_ATTEMPT_POLICY,))["results"]
        ids = [r["id"] for r in candidates if type(r.get("id")) is int and r["id"] > 0]
        print(json.dumps({"campaign_exact_select":{"count":len(candidates),"document_ids":ids[:20]}}))
    except Exception as exc:
        print(json.dumps({"campaign_exact_select":{"status":"unavailable",**_campaign_read_error(exc)}}))
    try:
        idle = query(CAMPAIGN_IDLE_SQL, ())["results"]
        print(json.dumps({"campaign_idle":{"idle":bool(idle[0]["idle"]) if len(idle)==1 and idle[0].get("idle") in (0,1) else None}}))
    except Exception as exc:
        print(json.dumps({"campaign_idle":{"status":"unavailable",**_campaign_read_error(exc)}}))
        idle = []
    try:
        rows = query(CAMPAIGN_ELIGIBILITY_SQL,
                     (TRANSLATION_ATTEMPT_POLICY, TRANSLATION_ATTEMPT_POLICY))["results"]
        safe = []
        for row in rows[:100]:
            if (type(row.get("document_id")) is not int or row["document_id"] <= 0
                    or row.get("eligible") not in (0, 1)
                    or row.get("campaign_marked") not in (0, 1)
                    or row.get("attempt_policy") not in
                    ("current", "unrecorded", "older_or_other", "invalid_metadata")):
                raise ValueError("Invalid campaign classification")
            safe.append({key: row[key] for key in
                         ("document_id", "eligible", "attempt_policy", "campaign_marked")})
        print(json.dumps({"campaign_eligibility": {
            "complete": len(rows)<=100,
            "idle": bool(idle[0]["idle"]) if len(idle)==1 and idle[0].get("idle") in (0,1) else None,
            "eligible_count": sum(row["eligible"] for row in safe),
            "failed_count": len(safe),
            "by_policy": dict(Counter(row["attempt_policy"] for row in safe)),
            "marked_count": sum(row["campaign_marked"] for row in safe),
            "documents": safe}},sort_keys=True))
    except Exception as exc:
        print(json.dumps({"campaign_eligibility":"unavailable",
                          **_campaign_read_error(exc)}))
    try:
        rows = query(CAMPAIGN_RUNS_SQL, ())["results"]
        summary = Counter()
        for row in rows[:64]:
            if type(row.get("run_id")) is not int or row["run_id"]<=0:
                continue
            item = {"run_id":row["run_id"]}
            started = row.get("started_at")
            if isinstance(started,str) and re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z",started):
                item["started_at"] = started
            for key in ("selected","failed","completed","document_id"):
                if type(row.get(key)) is int and 0<=row[key]<=1_000_000:
                    item[key] = row[key]
            campaign = row.get("campaign")
            item["campaign"] = campaign if campaign in ("requeued","no_verified_candidate","unavailable") else "not_reported"
            probe = row.get("probe")
            item["probe"] = probe if probe in ("ok","error","not_run") else "not_reported"
            if row.get("campaign_stage") in ("import","campaign","select","update","queue_health"):
                item["stage"] = row["campaign_stage"]
            if row.get("campaign_error_kind") in RECOVERY_ERROR_KINDS:
                item["error_kind"] = row["campaign_error_kind"]
            summary[item["campaign"]] += 1
            print(json.dumps({"campaign_run":item},sort_keys=True))
        print(json.dumps({"campaign_run_summary":dict(summary),"window_hours":24,
                          "limit":64},sort_keys=True))
    except Exception:
        print(json.dumps({"campaign_runs":"unavailable"}))


# The targeted #1209 retry has its own permanent marker, distinct from
# the general recovery campaign. Include successful rows, not just FAILED.
TARGETED_RETRY_IDS = (1475, 7536, 7537)
TARGETED_RETRY_SQL = """
SELECT sd.id AS document_id, sd.translation_status AS status,
 sd.translation_attempts AS attempts,
 CASE WHEN """ + NUMERIC_1207_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_numeric_retry_1207') IS NOT NULL
        THEN 1 ELSE 0 END ELSE NULL END AS marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id IN (?,?,?)
ORDER BY sd.id
"""


def collect_targeted_retry_evidence(query):
    try:
        rows = query(TARGETED_RETRY_SQL, TARGETED_RETRY_IDS)["results"]
        seen = set()
        safe = []
        for row in rows:
            doc = row.get("document_id")
            if (doc not in TARGETED_RETRY_IDS or doc in seen
                    or row.get("eligible") not in (0, 1)
                    or row.get("marked") not in (0, 1, None)):
                raise ValueError("Invalid targeted retry classification")
            seen.add(doc)
            attempts = row.get("attempts")
            status = row.get("status")
            safe.append({"document_id":doc,
                         "status":status if status in ("FAILED","PENDING","PROCESSING","READY","NOT_REQUIRED") else "unknown",
                         "attempts":attempts if type(attempts) is int and 0<=attempts<=100 else None,
                         "eligible":bool(row["eligible"]), "marked":row["marked"]})
        print(json.dumps({"targeted_retry_1207":{"documents":safe,
                          "missing":sorted(set(TARGETED_RETRY_IDS)-seen),
                          "complete":seen==set(TARGETED_RETRY_IDS)}},sort_keys=True))
    except Exception:
        print(json.dumps({"targeted_retry_1207":"unavailable"}))


# Separate read-only evidence for #1218. Report the exact Worker guard,
# queue-idle condition and permanent retry marker even after READY.
HASH_RETRY_SQL = """
SELECT sd.id AS document_id, sd.translation_status AS status,
 sd.translation_attempts AS attempts,
 CASE WHEN """ + HASH_1475_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN """ + BUSY + """ THEN 1 ELSE 0 END AS idle,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_hash_retry_1475') IS NOT NULL
        THEN 1 ELSE 0 END ELSE NULL END AS marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id=?
"""


def collect_hash_retry_evidence(query):
    try:
        rows = query(HASH_RETRY_SQL, (1475,))["results"]
        if len(rows) != 1 or rows[0].get("document_id") != 1475:
            raise ValueError("Unexpected targeted document")
        row = rows[0]
        if (row.get("eligible") not in (0, 1) or row.get("idle") not in (0, 1)
                or row.get("marked") not in (0, 1, None)):
            raise ValueError("Invalid targeted retry classification")
        status = row.get("status")
        attempts = row.get("attempts")
        window = hash_1475_retry_open()
        result = {"document_id": 1475,
                  "status": status if status in ("FAILED", "PENDING", "PROCESSING", "READY", "NOT_REQUIRED") else "unknown",
                  "attempts": attempts if type(attempts) is int and 0 <= attempts <= 100 else None,
                  "guard_matches": bool(row["eligible"]), "queue_idle": bool(row["idle"]),
                  "window_open": window, "marked": row["marked"],
                  "eligible_before_source_and_ai_checks": bool(row["eligible"] and row["idle"] and window)}
        print(json.dumps({"targeted_hash_retry_1475": result}, sort_keys=True))
    except Exception:
        print(json.dumps({"targeted_hash_retry_1475": "unavailable"}))


# Independent readback for the post-batch-fix retry (#1224).
BATCH_RETRY_SQL = """
SELECT sd.id AS document_id, sd.translation_status AS status,
 sd.translation_attempts AS attempts,
 CASE WHEN """ + BATCH_1475_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN """ + BUSY + """ THEN 1 ELSE 0 END AS idle,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_batch_retry_1475') IS NOT NULL
        THEN 1 ELSE 0 END ELSE NULL END AS marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id=?
"""


def collect_batch_retry_evidence(query):
    try:
        rows = query(BATCH_RETRY_SQL, (1475,))["results"]
        if len(rows) != 1 or rows[0].get("document_id") != 1475:
            raise ValueError("Unexpected targeted document")
        row = rows[0]
        if (row.get("eligible") not in (0, 1) or row.get("idle") not in (0, 1)
                or row.get("marked") not in (0, 1, None)):
            raise ValueError("Invalid targeted retry classification")
        status = row.get("status")
        attempts = row.get("attempts")
        window = batch_1475_retry_open()
        result = {"document_id": 1475,
                  "status": status if status in ("FAILED", "PENDING", "PROCESSING", "READY", "NOT_REQUIRED") else "unknown",
                  "attempts": attempts if type(attempts) is int and 0 <= attempts <= 100 else None,
                  "guard_matches": bool(row["eligible"]), "queue_idle": bool(row["idle"]),
                  "window_open": window, "marked": row["marked"],
                  "eligible_before_source_and_ai_checks": bool(row["eligible"] and row["idle"] and window)}
        print(json.dumps({"targeted_batch_retry_1475": result}, sort_keys=True))
    except Exception:
        print(json.dumps({"targeted_batch_retry_1475": "unavailable"}))


# Lesekontroll for nytt forsøk etter kanttegnsrettelsen (#1230).
EDGE_RETRY_SQL = """
SELECT sd.id AS document_id, sd.translation_status AS status,
 sd.translation_attempts AS attempts,
 CASE WHEN """ + EDGE_1475_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN """ + BUSY + """ THEN 1 ELSE 0 END AS idle,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_edge_retry_1475') IS NOT NULL
        THEN 1 ELSE 0 END ELSE NULL END AS marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id=?
"""


def collect_edge_retry_evidence(query):
    try:
        rows = query(EDGE_RETRY_SQL, (1475,))["results"]
        if len(rows) != 1 or rows[0].get("document_id") != 1475:
            raise ValueError("Uventet dokument")
        row = rows[0]
        if (row.get("eligible") not in (0, 1) or row.get("idle") not in (0, 1)
                or row.get("marked") not in (0, 1, None)):
            raise ValueError("Ugyldig klassifisering av engangsforsøk")
        status = row.get("status")
        attempts = row.get("attempts")
        window = edge_1475_retry_open()
        result = {"document_id": 1475,
                  "status": status if status in ("FAILED", "PENDING", "PROCESSING", "READY", "NOT_REQUIRED") else "unknown",
                  "attempts": attempts if type(attempts) is int and 0 <= attempts <= 100 else None,
                  "guard_matches": bool(row["eligible"]), "queue_idle": bool(row["idle"]),
                  "window_open": window, "marked": row["marked"],
                  "eligible_before_source_and_ai_checks": bool(row["eligible"] and row["idle"] and window)}
        print(json.dumps({"targeted_edge_retry_1475": result}, sort_keys=True))
    except Exception:
        print(json.dumps({"targeted_edge_retry_1475": "unavailable"}))


FORMAT_RETRY_SQL = """
SELECT sd.id AS document_id, sd.translation_status AS status,
 sd.translation_attempts AS attempts,
 CASE WHEN """ + FORMAT_1475_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN """ + BUSY + """ THEN 1 ELSE 0 END AS idle,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_extract(sd.metadata_json,'$.translation_format_retry_1475') IS NOT NULL
        THEN 1 ELSE 0 END ELSE NULL END AS marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id=?
"""


def collect_format_retry_evidence(query):
    try:
        rows = query(FORMAT_RETRY_SQL, (1475,))["results"]
        if len(rows) != 1 or rows[0].get("document_id") != 1475:
            raise ValueError("Uventet dokument")
        row = rows[0]
        if (row.get("eligible") not in (0, 1) or row.get("idle") not in (0, 1)
                or row.get("marked") not in (0, 1, None)):
            raise ValueError("Ugyldig klassifisering av engangsforsøk")
        status = row.get("status")
        attempts = row.get("attempts")
        window = format_1475_retry_open()
        result = {"document_id": 1475,
                  "status": status if status in ("FAILED", "PENDING", "PROCESSING", "READY", "NOT_REQUIRED") else "unknown",
                  "attempts": attempts if type(attempts) is int and 0 <= attempts <= 100 else None,
                  "guard_matches": bool(row["eligible"]), "queue_idle": bool(row["idle"]),
                  "window_open": window, "marked": row["marked"],
                  "eligible_before_source_and_ai_checks": bool(row["eligible"] and row["idle"] and window)}
        print(json.dumps({"targeted_format_retry_1475": result}, sort_keys=True))
    except Exception:
        print(json.dumps({"targeted_format_retry_1475": "unavailable"}))


TEXT_ONLY_RETRY_SQL = """
SELECT sd.id AS document_id,sd.translation_status AS status,
 sd.translation_attempts AS attempts,
 CASE WHEN """ + TEXT_ONLY_GUARD + """ THEN 1 ELSE 0 END AS eligible,
 CASE WHEN """ + BUSY + """ THEN 1 ELSE 0 END AS idle,
 CASE WHEN json_valid(sd.metadata_json) THEN
   CASE WHEN json_type(sd.metadata_json,'$.translation_text_only_retry_1245')='object'
     THEN 1 ELSE 0 END ELSE NULL END AS marked
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id IN (?,?,?,?,?,?,?,?,?,?,?)
"""


def collect_text_only_retry_evidence(query):
    ids = tuple(case[0] for case in TEXT_ONLY_CASES)
    try:
        rows = query(TEXT_ONLY_RETRY_SQL, ids)["results"]
        if len(rows) > len(ids):
            raise ValueError("For mange rader")
        indexed = {}
        window = text_only_retry_open()
        for row in rows:
            doc = row.get("document_id")
            if (doc not in ids or doc in indexed or row.get("eligible") not in (0, 1)
                    or row.get("idle") not in (0, 1) or row.get("marked") not in (0, 1, None)):
                raise ValueError("Ugyldig kampanjestatus")
            status = row.get("status")
            attempts = row.get("attempts")
            indexed[doc] = {"document_id": doc,
                            "status": status if status in ("FAILED", "PENDING", "PROCESSING", "READY", "NOT_REQUIRED") else "unknown",
                            "attempts": attempts if type(attempts) is int and 0 <= attempts <= 100 else None,
                            "marked": row["marked"],
                            "guard_matches": bool(row["eligible"]),
                            "queue_idle": bool(row["idle"]),
                            "eligible_before_source_and_ai_checks": bool(row["eligible"] and row["idle"] and window)}
        documents = [indexed[doc] for doc in ids if doc in indexed]
        print(json.dumps({"text_only_retry_1245": {
            "complete": len(documents) == len(ids), "window_open": window,
            "documents": documents, "missing": [doc for doc in ids if doc not in indexed],
            "marked_count": sum(item["marked"] == 1 for item in documents),
            "ready_count": sum(item["status"] == "READY" for item in documents),
            "eligible_count": sum(item["eligible_before_source_and_ai_checks"] for item in documents)
        }}, sort_keys=True))
    except Exception:
        print(json.dumps({"text_only_retry_1245": "unavailable"}))


def collect_percentage_revision(query):
    """Last bounded attempt, without document content, metadata or storage keys."""
    try:
        rows = query("""SELECT json_extract(metadata_json,
                '$.steps.bemobi_translation.percentage_revision_1475.status') AS outcome
            FROM job_runs WHERE job_name IN ('cloudflare_fast_refresh','cloudflare_full_refresh')
              AND started_at>=strftime('%Y-%m-%dT%H:%M:%fZ','now','-3 days')
              AND CASE WHEN json_valid(metadata_json) THEN json_type(metadata_json,
                '$.steps.bemobi_translation.percentage_revision_1475.status')='text' ELSE 0 END
            ORDER BY id DESC LIMIT 1""", ())["results"]
        outcome = rows[0]["outcome"] if rows else "not_observed"
        if outcome not in {"not_observed", "published", "row_changed", "identity_mismatch",
                           "source_mismatch", "source_text_mismatch", "previous_pdf_mismatch",
                           "checkpoint_mismatch", "unexpected_translation", "previous_pdf_changed"}:
            outcome = "unavailable"
    except Exception:
        outcome = "unavailable"
    print(json.dumps({"percentage_revision_1475": outcome}))


def collect_format_progress(query):
    """Track staged work as well as failed attempts, without response text."""
    ids = tuple(FORMAT_DELIVERIES)
    try:
        rows = query(f"""SELECT sd.id, sd.translation_status AS status, sd.translation_attempts AS attempts,
            CASE WHEN json_valid(sd.metadata_json) THEN
                json_type(sd.metadata_json,'$.translation_format_retry_1612')='object' END AS staged,
            CASE WHEN json_valid(sd.metadata_json) THEN
                json_type(sd.metadata_json,'$.translation_resume_250')='object' END AS resumed,
            CASE WHEN json_valid(sd.metadata_json) AND sd.id=250 THEN
                sd.translation_processed_at='2026-12-16T15:32:57.263Z' AND sd.translation_error IS NULL
                AND json_extract(sd.metadata_json,'$.translation_format_retry_1612.previous_processed_at')
                    ='2026-12-13T18:31:12.546Z' END AS interrupted_claim,
            ({TERMS_250_GUARD}) AS terms_failure, ({BUSY}) AS queue_idle,
            CASE WHEN json_valid(sd.metadata_json) THEN
                json_type(sd.metadata_json,'$.translation_terms_retry_250')='object' END AS terms_queued
            FROM source_documents sd JOIN sources s ON s.id=sd.source_id
            WHERE s.code='CVM' AND sd.document_type='CVM_IPE_METADATA'
              AND sd.id IN (?,?,?,?,?) ORDER BY sd.id""", ids)["results"]
        if tuple(r["id"] for r in rows) != ids:
            raise ValueError("Missing recovery rows")
        safe = []
        for row in rows:
            if (row["status"] not in {"FAILED","PROCESSING","PENDING","READY","NOT_REQUIRED"}
                    or type(row["attempts"]) is not int or not 0 <= row["attempts"] <= 100):
                raise ValueError("Unexpected recovery state")
            safe.append({"id": row["id"], "status": row["status"], "attempts": row["attempts"],
                         "staged": row["staged"] == 1, "resumed": row["resumed"] == 1})
            if row["id"] == 250:
                safe[-1].update(terms_failure=row["terms_failure"] == 1, queue_idle=row["queue_idle"] == 1,
                                terms_queued=row["terms_queued"] == 1)
                safe[-1]["interrupted_claim"] = row["interrupted_claim"] == 1
        print(json.dumps({"format_progress": safe}, sort_keys=True))
    except Exception:
        print(json.dumps({"format_progress": "unavailable"}))


RECOVERY_SOURCE_SQL = """
SELECT sd.id AS document_id, sd.metadata_json
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.id IN (?,?,?)
ORDER BY sd.id
"""


def recovery_source_expectations(metadata):
    # Replicate the former selection exactly, then compare to the new Worker
    # selector. Keep digests only in the ephemeral diagnosis directory.
    legacy_key = next((key for key in ("translation_ready_repair_v1",
                                     "translation_numeric_recovery_v1")
                       if metadata.get(key)), None)
    legacy = metadata.get(legacy_key) if legacy_key else None
    legacy_digest = legacy.get("verified_pdf_sha256") if isinstance(legacy, dict) else None
    if not isinstance(legacy_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", legacy_digest):
        legacy_digest = None
    try:
        selected_key, selected_digest = recovery_source_digest(metadata)
        status = "selected" if selected_key else "no_marker"
    except ValueError:
        selected_key, selected_digest, status = None, None, "invalid_marker"
    return {"legacy_marker": legacy_key, "legacy_digest": legacy_digest,
            "selected_marker": selected_key, "selected_digest": selected_digest,
            "selection_status": status}


def collect_recovery_source_evidence(folder, query):
    safe = {}
    try:
        for row in query(RECOVERY_SOURCE_SQL, TARGETED_RETRY_IDS)["results"]:
            doc = row.get("document_id")
            if doc not in TARGETED_RETRY_IDS or str(doc) in safe:
                raise ValueError("Unexpected campaign document")
            metadata = json.loads(row.get("metadata_json") or "{}")
            if not isinstance(metadata, dict):
                raise ValueError("Invalid campaign metadata")
            safe[str(doc)] = recovery_source_expectations(metadata)
    except Exception:
        safe = {}
    (folder / "recovery-source.json").write_text(json.dumps(safe), encoding="utf-8")


def recovery_source_comparison(expectations, raw):
    digest = hashlib.sha256(raw).hexdigest()
    return {"legacy_marker": expectations["legacy_marker"],
            "selected_marker": expectations["selected_marker"],
            "selection_status": expectations["selection_status"],
            "legacy_matches_verified_mirror": (
                digest == expectations["legacy_digest"] if expectations["legacy_digest"] else None),
            "selected_matches_verified_mirror": (
                digest == expectations["selected_digest"] if expectations["selected_digest"] else None)}


READY_AUDIT_SQL = """
SELECT sd.id AS document_id, s.code AS source, sd.translation_status AS status,
 sd.summary_status,sd.norwegian_title,sd.norwegian_summary,sd.translated_pdf_key,
 sd.translator_model,sd.translator_version,sd.url,sd.document_type,
 substr(sd.published_at,1,10) AS delivery
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE sd.id IN (?,?,?,?,?,?,?,?,?,?,?,?,?,?) AND s.code IN ('CVM','BEMOBI_IR')
ORDER BY sd.id
"""


def collect_ready_audit(folder, query):
    try:
        rows = query(READY_AUDIT_SQL, READY_AUDIT_IDS)["results"]
        if (len(rows)>len(READY_AUDIT_IDS)
                or any(r.get("document_id") not in READY_AUDIT_IDS
                       or r.get("source") != expected_source(r["document_id"])
                       for r in rows)
                or len({r["document_id"] for r in rows})!=len(rows)):
            raise ValueError("Uventet PDF-kontrollutvalg")
        # Completed recoveries disappear from the failure inventory. Verify
        # their source via the same bounded read-only path once they are READY.
        extra = {r["document_id"]: r for r in load_queue_originals(folder)}
        safe = []
        expected = len(READY_AUDIT_IDS)
        for row in rows:
            doc = row["document_id"]
            if doc in FORMAT_DELIVERIES and row.get("status") != "READY":
                expected -= 1
                continue
            if (row.get("status")!="READY"
                    or not isinstance(row.get("translated_pdf_key"),str)
                    or not is_safe_translated_key(row["translated_pdf_key"])):
                print(json.dumps({"ready_pdf_audit":{"document_id":doc,
                                  "status":"not_ready_or_invalid_key"}}))
                continue
            if doc in FORMAT_DELIVERIES:
                if (row.get("delivery") != FORMAT_DELIVERIES[doc]
                        or row.get("document_type") != "CVM_IPE_METADATA"
                        or not isinstance(row.get("url"), str) or not filing_identity(row["url"])
                        or (doc not in extra and len(extra) >= MAX_QUEUE_R2_EXTRA)):
                    print(json.dumps({"ready_pdf_audit": {"document_id": doc, "status": "source_unavailable"}}))
                    continue
                extra[doc] = {k: row[k] for k in ("document_id", "url", "delivery")}
            # Only the fixed allowlisted R2 key and bounded summary fields
            # remain in the local temporary runner directory, never in logs.
            title = row.get("norwegian_title")
            summary = row.get("norwegian_summary")
            safe.append({"document_id":doc,"source":row["source"],
                         "delivery":row.get("delivery"),
                         "key":row["translated_pdf_key"],
                         "title":title if isinstance(title,str) and len(title)<=500 else "",
                         "summary":summary if isinstance(summary,str) and len(summary)<=5000 else "",
                         "summary_ready":row.get("summary_status")=="READY",
                         "checkpoint_supported":row.get("translator_model")==DEFAULT_WORKERS_AI_MODEL
                         and row.get("translator_version")==TRANSLATOR_VERSION})
        (folder/"queue-originals.json").write_text(json.dumps(list(extra.values())), encoding="utf-8")
        (folder/"ready-audit.json").write_text(json.dumps(safe),encoding="utf-8")
        print(json.dumps({"ready_pdf_audit_selected":len(safe),"expected":expected}))
    except Exception:
        print(json.dumps({"ready_pdf_audit":"metadata_unavailable"}))


def load_ready_audit(folder):
    path=folder/"ready-audit.json"
    if not path.is_file():
        return {}
    rows=json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(rows,list) or len(rows)>len(READY_AUDIT_IDS)
            or any(not isinstance(r,dict) or r.get("document_id") not in READY_AUDIT_IDS
                   or r.get("source")!=expected_source(r["document_id"])
                   or not isinstance(r.get("key"),str) or not is_safe_translated_key(r["key"])
                   or not isinstance(r.get("title"),str) or len(r["title"])>500
                   or not isinstance(r.get("summary"),str) or len(r["summary"])>5000
                   for r in rows)
            or len({r["document_id"] for r in rows})!=len(rows)):
        raise ValueError("Ugyldig PDF-kontrollutvalg")
    return {r["document_id"]:r for r in rows}


def ready_checkpoint_identity(row, source):
    # The translated object key identifies the bytes originally translated.
    # The independently verified current original supplies the source-text
    # digest. A changed transport PDF can only match a checkpoint if its
    # extracted text is exactly identical.
    if (row.get("checkpoint_supported") is not True
            or not is_safe_translated_key(row["key"])):
        return None
    digest=row["key"].split("/")[2]
    return _checkpoint_identity(digest,source,DEFAULT_WORKERS_AI_MODEL)


def checkpoint_attribution(row, source, body, pdf, checkpoint):
    identity=ready_checkpoint_identity(row,source)
    if identity is None:
        return {"checkpoint_status":"unsupported"}
    if checkpoint is None:
        return {"checkpoint_status":"unavailable"}
    try:
        record=json.loads(checkpoint)
        translated=record["translation"]
        if (record["identity"]!=identity or not isinstance(translated,str)
                or not translated.strip()
                or hashlib.sha256(translated.encode()).hexdigest()!=record["translation_sha256"]):
            raise ValueError("Checkpoint-integritet avviker")
    except (TypeError, ValueError, KeyError, UnicodeError):
        return {"checkpoint_status":"identity_or_integrity_mismatch"}
    source_ok=numeric_occurrences_match(source,translated)
    rendered_ok=numeric_occurrences_match(translated,body)
    # For a legacy READY file, distinguish a reproducible renderer result from
    # a stale/different object or an older incorrect translation checkpoint.
    if row["key"] == translated_object_key(identity["pdf_sha256"], percent_revision=True):
        translated = reconcile_percentage_words(source, translated)
    regenerated=render_norwegian_pdf(row["title"],row["delivery"],translated)
    same_pdf=regenerated==pdf
    result={"checkpoint_status":"verified_identity_and_digest",
            "checkpoint_source_text_identity":True,
            "checkpoint_numeric_match":source_ok,
            "pdf_matches_checkpoint_numbers":rendered_ok,
            "pdf_matches_checkpoint_render":same_pdf}
    if not source_ok:
        result["numeric_discrepancy_stage"]="checkpoint_translation"
    elif not rendered_ok and same_pdf:
        result["numeric_discrepancy_stage"]="pdf_renderer"
    elif not rendered_ok:
        result["numeric_discrepancy_stage"]="pdf_object_or_render"
    else:
        result["numeric_discrepancy_stage"]="none"
    return result


def _summary_magnitudes(values):
    """Numerals only. Currency placement and surrounding prose are not evidence of units."""
    result = set()
    for value in values:
        # The strict matcher also captures a trailing "R$," as a value.
        token = re.sub(r"^(?:r\$|brl)", "", value).rstrip(".,")
        if not any(c.isdigit() for c in token):
            continue
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?%?", token):
            token = token.replace(".", "")
        result.add(token)
    return result


def _summary_difference_kind(token, source, source_numbers):
    """Triage only. Never log the number or treat an alternative match as approval."""
    if re.fullmatch(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", token):
        fields = re.split(r"[./-]", token)
        return "date_separator" if re.search(r"\b" + r"[./-]".join(fields) + r"\b", source) else "date"
    if re.fullmatch(r"20\d\d", token) and re.search(r"\b" + token + r"\b", source):
        return "year_inside_date"
    if token.rstrip("%") in source_numbers or token + "%" in source_numbers:
        return "percentage_marker"
    if re.fullmatch(r"\d+(,\d+)?%?", token):
        def trim(number):
            return re.sub(r",0+$", "", re.sub(r"(,\d*?[1-9])0+$", r"\1", number.rstrip("%"))) + (
                "%" if number.endswith("%") else "")
        if any(trim(other) == trim(token) for other in source_numbers):
            return "decimal_padding"
    if re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", source):
        return "literal_in_source"
    return "percentage" if token.endswith("%") else "decimal" if "," in token else "integer"


def summary_numeric_evidence(summary, source):
    """Strict lexical evidence only; no raw values, rounding guesses or semantic approval."""
    if not summary.strip():
        return {"summary_values_subset": False, "summary_numeric_status": "missing",
                "summary_distinct_values": 0, "summary_unmatched_values": 0}
    values = set(_ordered_normalized_values(summary))
    missing = validate_preserved_values(summary, source)
    # Only group digits in the short Norwegian prose. Adjacent figures in
    # source tables must never be joined into a new amount.
    grouped = re.sub(r"(?<![\w.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\w)",
                     lambda m: re.sub(r"\s", "", m[0]), summary)
    numbers = _summary_magnitudes(_ordered_normalized_values(grouped))
    source_numbers = _summary_magnitudes(_ordered_normalized_values(source))
    unmatched = numbers - source_numbers
    return {"summary_values_subset": not missing,
            "summary_difference_kinds": sorted({_summary_difference_kind(n, source, source_numbers)
                                                 for n in sorted(unmatched)[:8]}),
            "summary_distinct_magnitudes": len(numbers),
            "summary_unmatched_magnitudes": len(unmatched),
            "summary_numeric_status": ("no_numeric_values" if not values else
                                       "unmatched_lexical_values" if missing else "lexical_subset"),
            "summary_distinct_values": len(values),
            "summary_unmatched_values": len(missing)}


def quarter_ordinal_evidence(source, body):
    """Explain an extra numeral only for identical quarter/year pairs in order.

    Keep this evidence separate from the strict numeric and publication checks.
    """
    pt = re.compile(r"(?<![\w.,+−-])([1-4])º\s+trimestre\s+(20\d{2})\b", re.I)
    nb = re.compile(r"(?<![\w.,+−-])([1-4])\.\s+kvartal\s+(20\d{2})\b", re.I)
    pairs = pt.findall(source)
    if not pairs or pairs != nb.findall(body):
        return False
    expanded = pt.sub(r"\1 trimestre \2", source)
    return _ordered_normalized_values(expanded) == _ordered_normalized_values(body)


def verify_ready_pdf(row, original, pdf, *, checkpoint=None):
    """Read the actual archived PDF, not just the database READY flag.

    The key binds the output to the exact original PDF digest. Strip only
    the generated header before comparing the full body against the source.
    Report machine checks; this is not a semantic audit of every sentence.
    """
    result={"document_id":row["document_id"],"status":"not_verified",
            "source_identity":matches_original(row["key"],hashlib.sha256(original).hexdigest()),
            "summary_present":bool(row["summary"].strip() and row["title"].strip() and row["summary_ready"])}
    try:
        reader=PdfReader(io.BytesIO(pdf),strict=True)
        if reader.is_encrypted or not reader.pages:
            raise ValueError("Uleselig PDF")
        pages=[page.extract_text() or "" for page in reader.pages]
        text="\n\n".join(pages)
        marker="autoritative kilden."
        header,sep,body=text.partition(marker)
        result["pdf_opened"]=True
        result["pages"]=len(pages)
        result["header_verified"]=bool(sep and "UOFFISIELL NORSK OVERSETTELSE" in header
            and "Bemobi Mobile Tech S.A." in header
            and isinstance(row.get("delivery"),str) and row["delivery"] in header)
        source=extract_pdf_text(original)
        body=body.strip()
        result["nonempty_body"]=bool(body)
        result["body_language"]=detect_language(body) if body else "unknown"
        result["summary_language"]=detect_language(row["summary"]) if row["summary"].strip() else "unknown"
        result["all_values_preserved"]=bool(body) and not validate_preserved_values(source,body)
        result["numeric_occurrences_match"]=bool(body) and numeric_occurrences_match(source,body)
        source_counts=Counter(_ordered_normalized_values(source))
        body_counts=Counter(_ordered_normalized_values(body))
        result["missing_numeric_occurrences"]=sum((source_counts-body_counts).values())
        result["extra_numeric_occurrences"]=sum((body_counts-source_counts).values())
        if not result["numeric_occurrences_match"] and result["extra_numeric_occurrences"]:
            result["quarter_ordinal_equivalent"] = quarter_ordinal_evidence(source, body)
        try:
            result["percentage_words_consistent"] = reconcile_percentage_words(source, body) == body
        except ValueError:
            result["percentage_words_consistent"] = False
        result.update(checkpoint_attribution(row,source,body,pdf,checkpoint))
        # Summary is selective and may round or reformat numbers; report a
        # strict source-value subset check separately, do not assume semantics.
        result.update(summary_numeric_evidence(row["summary"], source))
        if (result["source_identity"] and result["summary_present"] and result["header_verified"]
                and result["nonempty_body"] and result["all_values_preserved"]
                and result["numeric_occurrences_match"] and result["percentage_words_consistent"]):
            result["status"]="structural_and_numeric_verified"
    except Exception:
        result["pdf_opened"]=False
    return result


def audit_ready_original(folder, rows, document_id, original):
    row=rows.get(document_id)
    if row is None:
        return
    try:
        with (folder/str(document_id)/"translated-readback.pdf").open("rb") as handle:
            pdf=bounded_read(handle,MAX_PDF)
        checkpoint=None
        path=folder/str(document_id)/"translation-checkpoint.json"
        if path.is_file():
            try:
                with path.open("rb") as handle:
                    checkpoint=bounded_read(handle,MAX_CHECKPOINT_BYTES)
            except Exception:
                pass
        result=verify_ready_pdf(row,original,pdf,checkpoint=checkpoint)
    except Exception:
        result={"document_id":document_id,"status":"readback_unavailable"}
    print(json.dumps({"ready_pdf_audit":result},sort_keys=True))


def collect(folder):
    query = d1_client("CLOUDFLARE_READ_TOKEN")
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    ir_rows = []
    for document_id in IDS:
        source = expected_source(document_id)
        result = query(SQL, (source, document_id))["results"]
        if (len(result) != 1 or result[0]["document_id"] != document_id
                or result[0].get("source") != source):
            print(f"Dokument {document_id}: identitet ikke bekreftet")
            continue
        row = result[0]
        try:
            delivery = date.fromisoformat(row["delivery"]).isoformat()
        except (TypeError, ValueError):
            print(f"Dokument {document_id}: ugyldig publiseringsdato")
            continue
        status = row.get("status")
        attempts = row.get("attempts")
        info = {
            "document_id": document_id, "source": source, "delivery": delivery,
            "status": status if status in {"FAILED", "PENDING", "PROCESSING", "READY", "NOT_REQUIRED"} else "UNQUEUED" if not status else "unknown",
            "attempts": attempts if type(attempts) is int and 0 <= attempts <= 100 else None,
            "retry_state": row.get("retry_state") if row.get("retry_state") in {"eligible","cooldown","not_applicable"} else None,
            "retry_after": row.get("retry_after") if isinstance(row.get("retry_after"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", row["retry_after"]) else None,
            **classify_error(row.get("error")),
        }
        print(json.dumps(info, sort_keys=True))
        # Do not persist raw exceptions. URL remains local for identity validation.
        if source == "CVM":
            rows.append({"document_id": document_id, "delivery": delivery, "url": row["url"]})
        else:
            # Only the exact validated official feed identity may enter IR download.
            # Keep URLs in a separate ephemeral file, never the CVM verifier or logs.
            try:
                item = ir_record({**row, "delivery": delivery}, query)
            except Exception:
                item = None
            if item is not None:
                ir_rows.append(item)
            print(json.dumps({"document_id": document_id, "original": "ir_snapshot_identity_verified" if item else "ir_metadata_only"}, sort_keys=True))
    (folder / "rows.json").write_text(json.dumps(rows), encoding="utf-8")
    (folder / "ir-rows.json").write_text(json.dumps(ir_rows), encoding="utf-8")
    collect_value_history(query)
    collect_native_replay(query)
    collect_immutable_replay(query, prefix=IMMUTABLE_PREVIOUS_PREFIX, label="immutable_replay_previous")
    collect_immutable_replay(query)
    collect_immutable_replay(query, prefix=FRAGMENT_PREFIX, label="fragment_replay", ids=(287, 7536))
    collect_failure_queue(folder,query)
    collect_checkpoint_history(folder, query)
    collect_interrupted_refresh_window(query)
    collect_campaign_evidence(query)
    collect_targeted_retry_evidence(query)
    collect_hash_retry_evidence(query)
    collect_batch_retry_evidence(query)
    collect_edge_retry_evidence(query)
    collect_format_retry_evidence(query)
    collect_text_only_retry_evidence(query)
    collect_format_progress(query)
    collect_percentage_revision(query)
    # Kun faste kategorier fra engangsdiagnosen, aldri modelltekst.
    try:
        from bemobi_1475_edge_probe import KEY, PREVIOUS_KEY, safe_result
        rows = query("SELECT value FROM runtime_state WHERE key=?", (KEY,))["results"]
        edge_probe = safe_result(json.loads(rows[0]["value"])) if len(rows) == 1 else {"status": "not_run"}
    except Exception:
        edge_probe = {"status": "unavailable"}
    print(json.dumps({"document_id": 1475, "numeric_edge_probe": edge_probe}, sort_keys=True))
    try:
        old = query("SELECT value FROM runtime_state WHERE key=?", (PREVIOUS_KEY,))["results"]
        prior = safe_result(json.loads(old[0]["value"])) if len(old) == 1 else {"status": "not_run"}
    except Exception:
        prior = {"status": "unavailable"}
    print(json.dumps({"document_id": 1475, "numeric_edge_probe_previous": prior}, sort_keys=True))
    try:
        from bemobi_1475_edge_probe import BUDGET_KEY, safe_result
        rows = query("SELECT value FROM runtime_state WHERE key=?", (BUDGET_KEY,))["results"]
        budget = safe_result(json.loads(rows[0]["value"])) if len(rows) == 1 else {"status": "not_run"}
    except Exception:
        budget = {"status": "unavailable"}
    print(json.dumps({"document_id": 1475, "numeric_budget_probe": budget}, sort_keys=True))
    try:
        from bemobi_252_frame_probe import KEY as FRAME_KEY, safe_frame_result
        rows = query("SELECT value FROM runtime_state WHERE key=?", (FRAME_KEY,))["results"]
        frame = safe_frame_result(json.loads(rows[0]["value"])) if len(rows) == 1 else {"status": "not_run"}
    except Exception:
        frame = {"status": "unavailable"}
    print(json.dumps({"document_id": 252, "numeric_frame_probe": frame}, sort_keys=True))
    try:
        from bemobi_253_progress_probe import CONTINUATION, MICROBATCH, STANDARD_DEADLINE, TRIAL, safe_progress_result
        progress = {}
        for label, key in (("trial", TRIAL), ("continuation", CONTINUATION), ("microbatch", MICROBATCH),
                           ("standard_deadline", STANDARD_DEADLINE)):
            rows = query("SELECT value FROM runtime_state WHERE key=?", (key,))["results"]
            progress[label] = safe_progress_result(json.loads(rows[0]["value"])) if len(rows) == 1 else {"status": "not_run"}
    except Exception:
        progress = {"status": "unavailable"}
    print(json.dumps({"document_id": 253, "numeric_progress_probe": progress}, sort_keys=True))
    collect_recovery_source_evidence(folder,query)
    collect_ready_audit(folder,query)


def r2_download_env(environ):
    # Prefer a dedicated R2 read credential; otherwise retain the existing
    # read-only credential supplied by this workflow. Never use a write token.
    child = dict(environ)
    token = child.pop("CLOUDFLARE_R2_READ_TOKEN", "").strip() or child.get("CLOUDFLARE_API_TOKEN", "").strip()
    child.pop("CLOUDFLARE_READ_TOKEN", None)
    if not token:
        raise ValueError("Mangler R2-lesetilgang")
    child["CLOUDFLARE_API_TOKEN"] = token
    return child


def inspect_saved_part(local, download):
    """Bounded, read-only evidence for the interrupted attempt. Never log text or keys."""
    if not (local / "verified").is_file():
        return {"status": "unverified_source"}
    with (local / "original.pdf").open("rb") as handle:
        raw = bounded_read(handle, MAX_PDF)
    source = extract_pdf_text(raw)
    chunks = stable_chunks(source)
    if len(chunks) != 66 or chunks[18][0] != "chunk-0019":
        return {"status": "unexpected_source"}
    root = _checkpoint_identity(hashlib.sha256(raw).hexdigest(), source, DEFAULT_WORKERS_AI_MODEL)
    result = {"status": "checked",
              "terms_source_match": hashlib.sha256(chunks[19][1].encode()).hexdigest() == TERMS_250_CHUNK_SHA256}
    for part, original in chunks[18:20]:
        identity = _part_identity(root, part, original)
        path = local / (part + ".json")
        try:
            download(_checkpoint_key(identity), path)
            with path.open("rb") as handle:
                content = bounded_read(handle, MAX_CHECKPOINT_BYTES)
            result[part] = "verified" if _validated_checkpoint(content, identity, original) else "invalid"
        except Exception:
            result[part] = "unavailable"
    return result


def inspect_interrupted_part(local, download, target):
    """GET at most one exact object for a previously observed progress slot."""
    doc, slot, total = (target.get(k) for k in ("document_id", "slot", "total"))
    if (type(doc) is not int or doc not in CHECKPOINT_HISTORY_IDS
            or type(slot) is not int or type(total) is not int
            or not 1 <= slot < total <= MAX_DOCUMENT_CHUNKS):
        return {"status": "invalid_target"}
    if not (local / "verified").is_file():
        return {"status": "unverified_source"}
    try:
        raw = audit_source_bytes(local, doc)
        source = extract_pdf_text(raw)
        chunks = stable_chunks(source)
        if len(chunks) != total or chunks[slot-1][0] != f"chunk-{slot:04d}":
            return {"status": "unexpected_source", "slot": slot, "total": total}
        identity = _part_identity(
            _checkpoint_identity(hashlib.sha256(raw).hexdigest(), source, DEFAULT_WORKERS_AI_MODEL),
            *chunks[slot-1],
        )
        path = local / "interrupted-checkpoint.json"
        download(_checkpoint_key(identity), path)
        with path.open("rb") as handle:
            content = bounded_read(handle, MAX_CHECKPOINT_BYTES)
        status = "verified" if _validated_checkpoint(content, identity, chunks[slot-1][1]) else "invalid"
    except Exception:
        status = "unavailable"
    return {"status": status, "slot": slot, "total": total}



def verify_audit_mirror(row, folder, download):
    """Read the same immutable original and normalized PDF as the Worker."""
    doc = row["document_id"]
    if doc not in PDF_PROBE_IDS:
        return verify_stored_document(row, folder, download)

    from bemobi_cvm_padding_normalization import validate_manifest, verify_manifest_pair

    identity = filing_identity(row["url"])
    local = folder / str(doc)
    local.mkdir(exist_ok=True)
    path = local / "manifest.json"
    download(manifest_key(identity), path)
    with path.open("rb") as handle:
        manifest = json.loads(bounded_read(handle, MAX_INDEX))
    # Validate the filing, delivery, policy and derived keys before any PDF GET.
    validate_manifest(manifest, identity, row["delivery"])
    files = {}
    for role in ("original", "processing"):
        path = local / (role + ".pdf")
        download(manifest[role]["key"], path)
        with path.open("rb") as handle:
            files[role] = bounded_read(handle, MAX_PDF)
    verify_manifest_pair(manifest, files["original"], files["processing"])


def audit_source_bytes(local, document_id):
    name = "processing.pdf" if document_id in PDF_PROBE_IDS else "original.pdf"
    with (local / name).open("rb") as handle:
        return bounded_read(handle, MAX_PDF)


def r2_downloader():
    bucket = os.environ["CLOUDFLARE_R2_BUCKET_NAME"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", bucket):
        raise ValueError("Ugyldig R2-bucket")
    wrangler = ROOT / "cloudflare" / "node_modules" / ".bin" / "wrangler"

    r2_env = r2_download_env(os.environ)

    def download(key, path, *, timeout=45):
        # Fixed GET operation only; suppress raw CLI output.
        subprocess.run([str(wrangler), "r2", "object", "get", bucket + "/" + key,
                        "--file=" + str(path), "--remote"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
                       env=r2_env)

    return download


def read_r2(folder):
    download = r2_downloader()

    def verify_row(row, downloader):
        document_id = row["document_id"]
        try:
            verify_audit_mirror(row, folder, downloader)
            (folder / str(document_id) / "verified").write_text("yes")
            print(f"Dokument {document_id}: R2-original verifisert")
        except subprocess.TimeoutExpired:
            print(f"Dokument {document_id}: R2-original ikke bekreftet (timeout)")
        except subprocess.CalledProcessError:
            print(f"Dokument {document_id}: R2-original ikke bekreftet (download_failed)")
        except Exception:
            print(f"Dokument {document_id}: R2-original ikke bekreftet (validation_or_io_failed)")

    for row in load_rows(folder):
        verify_row(row,download)
    # Extra GETs are bounded by total time, not just per-request timeout.
    deadline = time.monotonic()+180
    def extra_download(key,path):
        remaining = deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError("Ekstra lesebudsjett brukt opp")
        download(key, path, timeout=min(45, remaining))
    for row in load_queue_originals(folder):
        if time.monotonic()>=deadline:
            print(json.dumps({"document_id":row["document_id"],"queue_original":"not_checked_budget"}))
            continue
        verify_row(row,extra_download)
    if any(r["document_id"] == 250 for r in load_queue_originals(folder)):
        try:
            evidence = inspect_saved_part(folder / "250", extra_download)
        except Exception:
            evidence = {"status": "unavailable"}
        print(json.dumps({"checkpoint_250": evidence}, sort_keys=True))
    # Bound the extra readback independently to one previously observed slot per
    # interrupted document. Do not list unknown objects or infer missing parts.
    deadline = time.monotonic() + 90
    try:
        with (folder / "checkpoint-targets.json").open("rb") as handle:
            targets = json.loads(bounded_read(handle, 2048))
        if (not isinstance(targets, list) or len(targets) > 2
                or any(not isinstance(t, dict) or type(t.get("document_id")) is not int
                       or t["document_id"] not in CHECKPOINT_HISTORY_IDS for t in targets)
                or len({t["document_id"] for t in targets}) != len(targets)):
            raise ValueError("Unexpected checkpoint targets")
        queue_docs = {r["document_id"] for r in load_queue_originals(folder)}
        by_doc = {t["document_id"]: t for t in targets}
        for doc in CHECKPOINT_HISTORY_IDS:
            if doc not in queue_docs:
                continue
            target = by_doc.get(doc)
            evidence = (inspect_interrupted_part(folder / str(doc), extra_download, target)
                        if target is not None else {"status": "no_progress_evidence"})
            print(json.dumps({"document_id": doc, "interrupted_checkpoint": evidence}, sort_keys=True))
    except Exception:
        print(json.dumps({"interrupted_checkpoint": "unavailable"}))
    # Independent bounded GET budget for actual translated PDFs. No writes.
    deadline=time.monotonic()+150
    for doc,row in load_ready_audit(folder).items():
        try:
            if time.monotonic()>=deadline:
                raise TimeoutError("PDF-lesebudsjett brukt opp")
            local=folder/str(doc)
            local.mkdir(exist_ok=True)
            extra_download(row["key"],local/"translated-readback.pdf")
            print(json.dumps({"ready_pdf_get":{"document_id":doc,"status":"downloaded"}}))
        except Exception:
            print(json.dumps({"ready_pdf_get":{"document_id":doc,"status":"unavailable"}}))
    # The public pointer changed only after the new PDF passed readback.
    # Independently verify that the previous edition remains byte-identical.
    item = load_ready_audit(folder).get(1475)
    if item and item["key"].endswith("/bemobi-norsk-pct-v1.pdf"):
        from bemobi_1475_revision import PREVIOUS_PDF_SHA256
        try:
            previous = folder / "1475" / "previous-edition.pdf"
            extra_download(translated_object_key(item["key"].split("/")[2]), previous)
            with previous.open("rb") as handle:
                digest = hashlib.sha256(bounded_read(handle, MAX_PDF)).hexdigest()
            status = "verified" if digest == PREVIOUS_PDF_SHA256 else "digest_mismatch"
        except Exception:
            status = "unavailable"
        print(json.dumps({"previous_edition_1475": status}))
    # Only GET a single deterministically derived private checkpoint for each
    # audited CVM document with a verified original, never list arbitrary keys.
    deadline=time.monotonic()+90
    for doc,row in load_ready_audit(folder).items():
        if doc in IR_IDS:
            continue
        local=folder/str(doc)
        if not (local/"verified").is_file():
            continue
        try:
            original = audit_source_bytes(local, doc)
            identity=ready_checkpoint_identity(row,extract_pdf_text(original))
            if identity is None:
                continue
            extra_download(_checkpoint_key(identity),local/"translation-checkpoint.json")
            print(json.dumps({"ready_checkpoint_get":{"document_id":doc,"status":"downloaded"}}))
        except Exception:
            print(json.dumps({"ready_checkpoint_get":{"document_id":doc,"status":"unavailable"}}))


def load_rows(folder):
    rows = json.loads((folder / "rows.json").read_text(encoding="utf-8"))
    if (not isinstance(rows, list) or len(rows) > len(IDS)
            or any(row.get("document_id") not in IDS or row.get("document_id") in IR_IDS for row in rows)
            or len({row["document_id"] for row in rows}) != len(rows)):
        raise ValueError("Uventede dokumenter")
    return rows


def pdf_shape(raw):
    eof = raw.rfind(b"%%EOF")
    tail = raw[eof + 5:] if eof >= 0 else None
    return {
        "bytes": len(raw),
        "pdf_header": raw.startswith(b"%PDF-"),
        "has_eof": eof >= 0,
        "eof_in_last_2048": b"%%EOF" in raw[-2048:],
        "tail_bytes": len(tail) if tail is not None else None,
        "tail_only_padding": not bool(tail.strip(PADDING)) if tail is not None else None,
        "padding_length_allowed": 2048 <= len(tail) <= MAX_PADDING if tail is not None else False,
        "prefix_sha256": hashlib.sha256(raw[:eof+5]).hexdigest() if eof >= 0 else None,
        "possible_signature_or_form": bool(re.search(
            rb"/(?:ByteRange|Sig|SubFilter|AcroForm|Perms)(?=[\s/<>\[\]()]|$)", raw
        )),
    }


def _prefix(raw):
    eof = raw.rfind(b"%%EOF")
    if not raw.startswith(b"%PDF-") or eof < 0:
        raise ValueError("Ugyldig PDF-struktur")
    return raw[:eof+5]


def _trailer_id_spans(prefix):
    # Count only the two literal hex IDs in a conventional final trailer.
    # Never infer that arbitrary differences elsewhere are harmless metadata.
    trailer = prefix.rfind(b"trailer")
    if trailer < 0:
        return ()
    match = re.search(rb"/ID\s*\[\s*<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*\]",
                      prefix[trailer:])
    if not match:
        return ()
    return tuple((trailer+match.start(i), trailer+match.end(i)) for i in (1,2))


def _object_regions(prefix):
    """Locate parsed, uncompressed object boundaries; do not guess compressed offsets."""
    reader = PdfReader(io.BytesIO(prefix+b"\n"), strict=True)
    if reader.is_encrypted:
        raise ValueError("Kryptert PDF")
    root = reader.trailer["/Root"]
    refs = {}
    for container, key, role in ((reader.trailer, "/Info", "info"),
                                 (root, "/Metadata", "xmp_metadata")):
        if key in container:
            ref = container.raw_get(key)
            if hasattr(ref, "idnum") and hasattr(ref, "generation"):
                refs[(ref.generation, ref.idnum)] = role
    regions = []
    for generation, entries in reader.xref.items():
        for number, offset in entries.items():
            if number and 0 < offset < len(prefix):
                header = re.match(rb"\s*(\d+)\s+(\d+)\s+obj\b", prefix[offset:offset+80])
                if header and (int(header[1]), int(header[2])) == (number, generation):
                    regions.append((offset, generation, number, refs.get((generation, number), "other")))
    regions.sort()
    # End at the next object, but never classify its inter-object gap as metadata.
    result = []
    for i, (offset, generation, number, role) in enumerate(regions):
        limit = regions[i+1][0] if i+1 < len(regions) else len(prefix)
        end = prefix.rfind(b"endobj", offset, limit)
        if end >= offset:
            result.append((offset, end+6, generation, number, role))
    return result


def _date_spans(prefix, regions):
    # Only literal or hex PDF creation/modification date values in the parsed Info object.
    spans = []
    for start, end, _, _, role in regions:
        if role != "info":
            continue
        for match in re.finditer(
            rb"/(?:CreationDate|ModDate)\s*(?:\((D(?::|\\072)[0-9TZtz+\-']{4,40})\)|<([0-9a-fA-F]{8,160})>)",
            prefix[start:end],
        ):
            group = 1 if match[1] is not None else 2
            spans.append((start+match.start(group), start+match.end(group)))
    return spans


def byte_diff_attribution(left, right):
    """Attribute every differing byte, without logging document content or metadata values."""
    a, b = _prefix(left), _prefix(right)
    if len(a) != len(b) or len(a) > 2*1024*1024:
        return {"available": False}
    ra, rb = _object_regions(a), _object_regions(b)
    if ra != rb:
        return {"available": False, "same_object_layout": False}
    date_a, date_b = _date_spans(a, ra), _date_spans(b, rb)
    ids_a, ids_b = _trailer_id_spans(a), _trailer_id_spans(b)
    counts = {"info_date": 0, "trailer_id": 0, "info_other": 0,
              "xmp_metadata": 0, "other_object": 0, "outside_objects": 0}
    object_counts = {}
    first = last = None
    for i, (x, y) in enumerate(zip(a, b)):
        if x == y:
            continue
        first = i if first is None else first
        last = i
        if date_a == date_b and any(lo <= i < hi for lo, hi in date_a):
            counts["info_date"] += 1
            continue
        if ids_a == ids_b and any(lo <= i < hi for lo, hi in ids_a):
            counts["trailer_id"] += 1
            continue
        region = next((item for item in ra if item[0] <= i < item[1]), None)
        if region is None:
            counts["outside_objects"] += 1
            continue
        role = {"info": "info_other", "xmp_metadata": "xmp_metadata"}.get(region[4], "other_object")
        counts[role] += 1
        key = (region[2], region[3], role)
        object_counts[key] = object_counts.get(key, 0)+1
    total = sum(counts.values())
    return {"available": True, "same_object_layout": True, "changed_bytes": total,
            "first_changed_offset": first, "last_changed_offset": last,
            "counts": counts,
            "affected_objects": [{"generation": g, "object": n, "role": role, "bytes": count}
                                 for (g,n,role),count in sorted(object_counts.items())][:30],
            "only_literal_dates_and_trailer_ids": bool(total and total == counts["info_date"]+counts["trailer_id"])}


def _pdf_content(raw):
    reader = PdfReader(io.BytesIO(raw), strict=True)
    if reader.is_encrypted or not 1 <= len(reader.pages) <= 10:
        raise ValueError("Uventet dokumentstruktur")
    texts, contents, geometry, annotations = [], [], [], []
    for page in reader.pages:
        texts.append(page.extract_text() or "")
        stream = page.get_contents()
        contents.append(hashlib.sha256(stream.get_data() if stream is not None else b"").hexdigest())
        geometry.append((tuple(str(v) for v in page.mediabox),
                         tuple(str(v) for v in page.cropbox), int(page.rotation)))
        annotations.append(len(page.get("/Annots", []) or []))
    # Metadata values are compared only in memory; never publish them.
    metadata = reader.metadata or {}
    fields = {key: str(metadata.get(key, "")) for key in
              ("/Title", "/Author", "/Subject", "/Creator", "/Producer",
               "/CreationDate", "/ModDate", "/Keywords")}
    root = reader.trailer["/Root"]
    return {"texts": texts, "contents": contents, "geometry": geometry,
            "annotations": annotations, "metadata": fields,
            "metadata_keys": set(metadata.keys()),
            "signature_or_form": any(key in root for key in ("/AcroForm", "/Perms"))}


def _render_equal(left, right, pages):
    # Optional independent visual check. The workflow has no credentials in this step.
    binary = shutil.which("pdftoppm")
    if not binary:
        return None
    try:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            hashes = []
            for index, raw in enumerate((left, right)):
                pdf = base / f"{index}.pdf"
                pdf.write_bytes(raw)
                stem = base / f"render-{index}"
                subprocess.run([binary, "-f", "1", "-l", str(pages), "-r", "96",
                                "-scale-to", "1600", "-png", str(pdf), str(stem)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=30, check=True)
                rendered = sorted(base.glob(f"render-{index}-*.png"))
                if len(rendered) != pages:
                    return None
                hashes.append([hashlib.sha256(p.read_bytes()).hexdigest() for p in rendered])
            return hashes[0] == hashes[1]
    except (OSError, subprocess.SubprocessError):
        return None


def compare_pdf_sources(left, right, *, render=True):
    """Read-only comparison. Matching text/visuals alone never authorizes normalization."""
    a, b = _prefix(left), _prefix(right)
    same_length = len(a) == len(b)
    offsets = [i for i, (x, y) in enumerate(zip(a, b)) if x != y] if same_length else []
    spans_a, spans_b = _trailer_id_spans(a), _trailer_id_spans(b)
    id_only = bool(offsets and spans_a and spans_a == spans_b and
                   all(any(lo <= i < hi for lo, hi in spans_a) for i in offsets))
    # Compare full transport bodies under strict parser, not merely a repaired derivative.
    result = {"prefix_length_equal": same_length,
              "prefix_changed_bytes": len(offsets) if same_length else None,
              "differences_only_in_trailer_id": id_only}
    try:
        x, y = _pdf_content(left), _pdf_content(right)
        xt, yt = x["texts"], y["texts"]
        result.update(
            strict_parse=True,
            pages_left=len(xt), pages_right=len(yt),
            nonempty_text=any(t.strip() for t in xt) and any(t.strip() for t in yt),
            page_text_equal=xt == yt,
            values_missing_left_to_right=len(validate_preserved_values("\n".join(xt), "\n".join(yt))),
            values_missing_right_to_left=len(validate_preserved_values("\n".join(yt), "\n".join(xt))),
            decoded_page_streams_equal=x["contents"] == y["contents"],
            page_geometry_equal=x["geometry"] == y["geometry"],
            annotation_counts_equal=x["annotations"] == y["annotations"],
            metadata_keys_equal=x["metadata_keys"] == y["metadata_keys"],
            known_metadata_fields_changed=[key for key in x["metadata"]
                                           if x["metadata"][key] != y["metadata"][key]],
            signature_or_form=x["signature_or_form"] or y["signature_or_form"],
        )
        try:
            result["byte_attribution"] = byte_diff_attribution(left, right)
        except Exception:
            result["byte_attribution"] = {"available": False}
        result["rendered_pages_equal"] = (
            _render_equal(left, right, len(xt)) if render and len(xt) == len(yt) else None)
    except Exception:
        result["strict_parse"] = False
    return result


def unicode_recovery_diagnostic(source):
    """Reproduce the source-digit condition without model calls or publishing text."""
    import asyncio
    from bemobi_document_translation import _VALUE_RE
    from bemobi_numeric_recovery import recover_numeric_text

    class IdentityProvider:
        calls = 0

        async def complete(self, instruction, payload):
            self.calls += 1
            # Echo the digit-free JSON exactly, exercising the real splitter,
            # reconstruction, and row checks without an external AI provider.
            fields = json.loads(payload)
            if any(ch.isdigit() for value in fields.values() for ch in value):
                raise ValueError("unexpected_digit")
            return payload

    chunks = stable_chunks(source)
    candidates = [(chunk_id, chunk) for chunk_id, chunk in chunks
                  if any(ch.isdigit() and not ch.isdecimal() for ch in chunk)]
    result = {
        "nondecimal_digit_count": sum(ch.isdigit() and not ch.isdecimal() for ch in source),
        "candidate_chunks": len(candidates), "chunks_checked": 0,
        "identity_roundtrips": 0, "details": [],
    }
    for chunk_id, chunk in candidates[:MAX_DOCUMENT_CHUNKS]:
        provider = IdentityProvider()
        trace = {}
        recovered = asyncio.run(recover_numeric_text(
            provider, chunk, value_pattern=_VALUE_RE,
            row_signature=financial_row_signature, trace=trace,
        ))
        result["chunks_checked"] += 1
        accepted = recovered == chunk
        result["identity_roundtrips"] += int(accepted)
        result["details"].append({
            "chunk": chunk_id, "identity_roundtrip": accepted,
            "local_calls": provider.calls,
            "rejection": trace.get("numeric_recovery_rejection"),
        })
    result["all_candidates_verified"] = bool(candidates) and result["identity_roundtrips"] == len(candidates)
    return result


def numeric_batch_replay(source, *, wrap_single=False):
    """Exercise original source chunks with synthetic missing fields, no AI or writes."""
    import asyncio
    from bemobi_document_translation import _VALUE_RE
    from bemobi_numeric_recovery import recover_numeric_text

    class PartialIdentityProvider:
        async def complete(self, instruction, payload):
            if not payload.startswith("{"):
                return '"' + payload + '"' if wrap_single and '"' not in payload else payload
            try:
                fields = json.loads(payload)
            except ValueError:
                return payload
            if len(fields) > 1:
                return json.dumps(dict(list(fields.items())[:-1]), ensure_ascii=False)
            if wrap_single and "Behold nøkkelen" in instruction:
                return json.dumps({key: '"' + value + '"' if '"' not in value else value
                                   for key, value in fields.items()}, ensure_ascii=False)
            return payload

    details = []
    for chunk_id, chunk in stable_chunks(source)[:MAX_DOCUMENT_CHUNKS]:
        if not _VALUE_RE.search(chunk):
            continue
        trace = {}
        recovered = asyncio.run(recover_numeric_text(
            PartialIdentityProvider(), chunk, value_pattern=_VALUE_RE,
            row_signature=financial_row_signature, trace=trace))
        details.append({"chunk": chunk_id, "identity_roundtrip": recovered == chunk,
                        "local_calls": trace.get("numeric_recovery_calls", 0),
                        "partial_fields": trace.get("numeric_recovery_partial_fields", 0),
                        "edge_recovered": trace.get("numeric_recovery_edge_recovered", 0),
                        "rejection": trace.get("numeric_recovery_rejection"),
                        "detail": trace.get("numeric_recovery_batch_detail")})
    return {"synthetic_missing_fields": True, "synthetic_wrapped_single_fields": wrap_single,
            "chunks_checked": len(details),
            "identity_roundtrips": sum(item["identity_roundtrip"] for item in details),
            "details": details}


def numeric_request_profile_253(chunk):
    """Measure initial request shapes locally, not the observed provider response."""
    import asyncio
    from bemobi_document_translation import _VALUE_RE
    from bemobi_numeric_recovery import recover_numeric_text

    class ProfileComplete(Exception):
        pass

    async def simulate(*, omit_one):
        requests = []

        class LocalProvider:
            async def complete(self, _instruction, payload):
                fields = json.loads(payload) if payload.startswith("{") else None
                requests.append({
                    "payload_bytes": len(payload.encode("utf-8")),
                    "fields": len(fields) if isinstance(fields, dict) else 1,
                    "largest_field_chars": max(map(len, fields.values()), default=0)
                    if isinstance(fields, dict) else len(payload),
                })
                if len(requests) == 2:
                    raise ProfileComplete
                if omit_one and isinstance(fields, dict) and len(fields) > 1:
                    return json.dumps(dict(list(fields.items())[:-1]), ensure_ascii=False)
                return payload

        try:
            await recover_numeric_text(LocalProvider(), chunk, value_pattern=_VALUE_RE,
                                       row_signature=financial_row_signature, trace={})
        except ProfileComplete:
            pass
        return requests

    return {"complete_first": asyncio.run(simulate(omit_one=False)),
            "partial_first": asyncio.run(simulate(omit_one=True))}


SOURCE_252_IDENTITY = ("1413515", "938227", "1")
SOURCE_252_DELIVERY = "2025-08-14"
SOURCE_252_SQL = """
SELECT sd.url, substr(sd.published_at,1,10) AS delivery,
       CASE WHEN json_valid(sd.metadata_json) THEN
         json_extract(sd.metadata_json,'$.translation_post_1295_retry_252.verified_pdf_sha256')
       END AS digest
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE sd.id=252 AND s.code='CVM' AND sd.document_type='CVM_IPE_METADATA'
 AND CASE WHEN json_valid(sd.metadata_json) THEN
   json_extract(sd.metadata_json,'$.translation_post_1295_retry_252.previous_processed_at')
 END = '2026-12-17T07:01:50.245Z'
"""


def source_252_metadata(row):
    try:
        if (row["delivery"] != SOURCE_252_DELIVERY
                or filing_identity(row["url"]) != SOURCE_252_IDENTITY):
            raise SystemExit("source_252: identity_or_delivery_mismatch")
        if not re.fullmatch(r"[a-f0-9]{64}", row["digest"] or ""):
            raise SystemExit("source_252: attempt_hash_missing")
    except (ValueError, TypeError, KeyError):
        raise SystemExit("source_252: attempt_metadata_unavailable") from None
    return {key: row[key] for key in ("url", "delivery", "digest")}


def collect_252(folder):
    try:
        rows = d1_client("CLOUDFLARE_READ_TOKEN")(SOURCE_252_SQL, ())["results"]
    except Exception:
        raise SystemExit("source_252: attempt_metadata_unavailable") from None
    if len(rows) != 1:
        raise SystemExit("source_252: attempt_metadata_unverified")
    row = source_252_metadata(rows[0])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "source.json").write_text(json.dumps(row), encoding="utf-8")


def load_source_252_metadata(folder):
    try:
        row = json.loads((folder / "source.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit("source_252: attempt_metadata_unavailable") from None
    return source_252_metadata(row)


def read_r2_252(folder):
    row = load_source_252_metadata(folder)
    try:
        download = r2_downloader()
        with tempfile.TemporaryDirectory(dir=folder) as pending:
            class Bucket:
                async def get(self, key):
                    path = Path(pending) / "download"
                    download(key, path)
                    with path.open("rb") as handle:
                        data = bounded_read(handle, MAX_PDF)
                    path.unlink()

                    async def buffer():
                        return data

                    return SimpleNamespace(size=len(data), arrayBuffer=buffer)

            raw = asyncio.run(read_translation_mirror(Bucket(), row["url"], delivery=row["delivery"]))
    except (subprocess.SubprocessError, OSError):
        raise SystemExit("source_252: mirror_unavailable") from None
    except (ValueError, TypeError, KeyError):
        raise SystemExit("source_252: mirror_unverified") from None
    if hashlib.sha256(raw).hexdigest() != row["digest"]:
        raise SystemExit("source_252: attempt_hash_mismatch")
    (folder / "processing.pdf").write_bytes(raw)


def count_252_punctuation(block):
    # Match the numeric recovery slots without running recovery or a provider.
    from bemobi_numeric_recovery import _ENVELOPE, _INCOME_LABELS, _LINE_BREAKS

    extra = "".join(sorted({ch for ch in block if ch.isnumeric() and not ch.isdecimal()}))
    digits = r"\d+" if not extra else r"[\d" + re.escape(extra) + "]+"
    pieces = re.split(f"({_ENVELOPE}|{_VALUE_RE.pattern}|{digits}|{_LINE_BREAKS})", block, flags=re.IGNORECASE)
    by_text = {}
    for piece in pieces[::2]:
        letters = [index for index, char in enumerate(piece) if char.isalpha()]
        if letters:
            end = letters[-1] + 1
            by_text.setdefault(piece[letters[0]:end], []).append(piece[end:])
    income = ({"Receita líquida", "Lucro bruto", "Lucro operacional"} <= by_text.keys()
              and len(financial_row_signature(block)) >= 2)
    count = 0
    for fragment, suffixes in by_text.items():
        if income and fragment in _INCOME_LABELS:
            continue
        first_chars = {suffix.lstrip(" \t\u00a0")[:1] for suffix in suffixes}
        if (len(first_chars) == 1 and first_chars <= set(".:,;!?")
                and any(suffix.startswith((" ", "\t", "\u00a0")) for suffix in suffixes)):
            count += 1
    return count


def diagnose_252(folder):
    row = load_source_252_metadata(folder)
    try:
        with (folder / "processing.pdf").open("rb") as handle:
            raw = bounded_read(handle, MAX_PDF)
    except (OSError, ValueError):
        raise SystemExit("source_252: processing_pdf_unavailable") from None
    if hashlib.sha256(raw).hexdigest() != row["digest"]:
        raise SystemExit("source_252: attempt_hash_mismatch")
    try:
        source = extract_pdf_text(raw)
        chunks = stable_chunks(source)
    except Exception:
        raise SystemExit("source_252: extraction_or_split_failed") from None
    block = dict(chunks).get("chunk-0030")
    if (len(source) != 196350 or len(chunks) != 56 or not block or not _VALUE_RE.search(block)
            or _ordered_normalized_values(source)
            != _ordered_normalized_values("\n\n".join(part for _, part in chunks))):
        raise SystemExit("source_252: unexpected_split")
    count = count_252_punctuation(block)
    print(json.dumps({"document_id": 252, "slot": 30, "parser_branch_possible": count > 0,
                      "matching_fragment_groups": count}, sort_keys=True))


def diagnose(folder):
    ready_rows=load_ready_audit(folder)
    try:
        recovery_sources = json.loads((folder / "recovery-source.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        recovery_sources = {}
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    listings = {}
    for row in load_rows(folder):
        document_id = row["document_id"]
        observed = []
        comparison_bodies = []
        def observe(index, raw):
            shape = pdf_shape(raw)
            observed.append(shape)
            if document_id == 8624:
                comparison_bodies.append(raw)
            print(json.dumps({"document_id": document_id, "route": index + 1, **shape}, sort_keys=True))
        try:
            local = folder / str(document_id)
            if (local / "verified").is_file() and document_id not in PDF_PROBE_IDS:
                raw = audit_source_bytes(local, document_id)
                route = "verified_r2"
                if str(document_id) in recovery_sources:
                    comparison = recovery_source_comparison(recovery_sources[str(document_id)], raw)
                    print(json.dumps({"document_id": document_id, "recovery_source_comparison": comparison},
                                     sort_keys=True))
            else:
                manifest, raw = build_document(
                    opener, row, listings, observe_pdf=observe if document_id in PDF_PROBE_IDS else None
                )
                official = raw
                if manifest["schema"] == 2:
                    from bemobi_cvm_padding_normalization import processing_copy
                    raw = processing_copy(raw, manifest)
                route = "verified_official"
                if document_id in PDF_PROBE_IDS and (local / "verified").is_file():
                    with (local / "original.pdf").open("rb") as handle:
                        originals_match = official == bounded_read(handle, MAX_PDF)
                    matches = raw == audit_source_bytes(local, document_id)
                    print(json.dumps({"document_id": document_id, "r2_matches_official_original": originals_match,
                                      "r2_matches_official_processing": matches}))
                    if not (originals_match and matches):
                        raise ValueError("Arkivert PDF-par avviker fra CVM")
            source = extract_pdf_text(raw)
            metrics = source_metrics(source)
            print(json.dumps({"document_id": document_id, "original": route, **metrics}, sort_keys=True))
            if document_id in REPLAY_PARTS:
                prepare_replay(folder, document_id, source)
            if document_id == 1475:
                try:
                    print(json.dumps({"document_id": document_id, "numeric_batch_replay": numeric_batch_replay(source)}, sort_keys=True))
                    print(json.dumps({"document_id": document_id, "numeric_edge_replay": numeric_batch_replay(source, wrap_single=True)}, sort_keys=True))
                except Exception:
                    print(json.dumps({"document_id": document_id, "numeric_batch_replay": "unavailable"}))
            if document_id == 292:
                try:
                    print(json.dumps({"document_id": document_id, "unicode_recovery": unicode_recovery_diagnostic(source)}, sort_keys=True))
                except Exception:
                    print(json.dumps({"document_id": document_id, "unicode_recovery": "unavailable"}))
            audit_ready_original(folder,ready_rows,document_id,raw)
        except MirrorFailure as exc:
            print(json.dumps({"document_id": document_id, "original": "not_verified_or_unreadable",
                              "reason": exc.code}))
        except Exception:
            print(json.dumps({"document_id": document_id, "original": "not_verified_or_unreadable"}))
        if len(observed) == 2:
            print(json.dumps({"document_id": document_id, "identical_pdf_prefix":
                bool(observed[0]["prefix_sha256"] and
                     observed[0]["prefix_sha256"] == observed[1]["prefix_sha256"])}))
        if len(comparison_bodies) == 2:
            try:
                comparison = compare_pdf_sources(*comparison_bodies)
                print(json.dumps({"document_id": document_id, "source_comparison": comparison},
                                 sort_keys=True))
            except Exception:
                print(json.dumps({"document_id": document_id, "source_comparison": "unavailable"}))
    ir_path = folder / "ir-rows.json"
    if ir_path.is_file():
        ir_rows = json.loads(ir_path.read_text(encoding="utf-8"))
        if (not isinstance(ir_rows, list) or len(ir_rows) > len(IR_IDS)
                or any(item.get("document_id") not in IR_IDS for item in ir_rows)
                or len({item["document_id"] for item in ir_rows}) != len(ir_rows)):
            raise ValueError("Uventede IR-dokumenter")
        for item in ir_rows:
            try:
                metrics = diagnose_ir(item, opener, verify=lambda raw: audit_ready_original(
                    folder,ready_rows,item["document_id"],raw))
            except Exception:
                metrics = {"original": "ir_pdf_not_verified"}
            print(json.dumps({"document_id": item["document_id"], **metrics}, sort_keys=True))
    for row in load_queue_originals(folder):
        doc = row["document_id"]
        local = folder/str(doc)
        if not (local/"verified").is_file():
            print(json.dumps({"document_id":doc,"queue_original":"not_verified_r2"}))
            continue
        try:
            with (local/"original.pdf").open("rb") as handle:
                raw = bounded_read(handle,MAX_PDF)
            source = extract_pdf_text(raw)
            metrics = source_metrics(source)
            print(json.dumps({"document_id":doc,"queue_original":"verified_r2",**metrics},sort_keys=True))
            if doc == 253 and (len(source), metrics["chunks"]) == (197529, 62):
                chunk = dict(stable_chunks(source)).get("chunk-0013")
                if chunk is not None:
                    try:
                        profile = numeric_request_profile_253(chunk)
                    except Exception:
                        profile = {"status": "unavailable"}
                    print(json.dumps({"document_id": doc, "candidate_chunk": "chunk-0013",
                                      "local_request_profile": profile}, sort_keys=True))
            if doc in ready_rows:
                audit_ready_original(folder, ready_rows, doc, raw)
        except Exception:
            print(json.dumps({"document_id":doc,"queue_original":"verified_r2_extraction_failed"}))
    print("Diagnose fullført; ingen nye AI-kall, ingen endringer i D1, R2 eller køen.")


def main(argv=None):
    parser = argparse.ArgumentParser()
    commands = {"collect": collect, "read-r2": read_r2, "diagnose": diagnose,
                "collect-252": collect_252, "read-r2-252": read_r2_252, "diagnose-252": diagnose_252}
    parser.add_argument("mode", choices=commands)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    commands[args.mode](args.folder)


if __name__ == "__main__":
    main()
