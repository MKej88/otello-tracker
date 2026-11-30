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
import urllib.request
from datetime import date
from pathlib import Path

from reactivate_bemobi_translation_documents import d1_client, verify_stored_document
from mirror_bemobi_translation_queue import ROOT, NoRedirect, MirrorFailure, build_document, bounded_read
from bemobi_7540_normalization import MAX_PADDING, PADDING
from bemobi_cvm_mirror import MAX_PDF
from pypdf import PdfReader
from bemobi_financial_rows import financial_row_signature, plan_financial_rows
from bemobi_ir_translation_intake import DOCUMENT_TYPE, official_identity
from bemobi_ir_news import STATE_KEY
from bemobi_web_refresh import _official_mziq_document_fallbacks
from bemobi_document_translation import (
    AI_ERROR_CODES, MAX_DOCUMENT_CHUNKS, MAX_CHUNK_CHARACTERS,
    detect_language, extract_pdf_text, stable_chunks, validate_preserved_values,
    _VALUE_RE, _protected_value_input, _restore_protected_values, _split_for_value_recovery,
    _translate_protected_values, WorkersAIProvider, WorkersAIError, DEFAULT_WORKERS_AI_MODEL,
)

IDS = (7538, 7537, 5282, 1475, 292, 306, 8624, 287, 301, 7536, 298, 311, 297, 8702, 8703)
IR_IDS = frozenset({8702, 8703})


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


def diagnose_ir(item, opener):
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
    "source_chunks", "source_characters", "value_missing_count", "value_chunk_retries",
    "value_chunk_splits", "protected_value_attempts", "protected_value_recovered",
    "protected_value_leaf_attempts", "protected_value_leaf_recovered",
    "table_attempts", "table_fallbacks", "table_rows_unverified",
    "table_batch_attempts", "table_batch_recovered", "ai_provider_calls",
    "ai_binding_calls", "ai_responses", "parts_saved", "parts_reused",
)


def safe_failure_trace(row, document_id):
    trace = json.loads(row["trace"]) if isinstance(row.get("trace"), str) else row.get("trace")
    if (not isinstance(trace, dict) or trace.get("document_id") != document_id
            or trace.get("outcome") != "error"):
        return None
    result = {"document_id": document_id, "history": "failed_attempt"}
    if type(row.get("run_id")) is int and row["run_id"] > 0:
        result["run_id"] = row["run_id"]
    started = row.get("started_at")
    if isinstance(started, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", started):
        result["started_at"] = started
    for key in TRACE_COUNTERS:
        count = trace.get(key)
        if type(count) is int and 0 <= count <= 1_000_000:
            result[key] = count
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
    # Ephemeral only, not an artifact. The next step sends only masked text to Workers AI.
    (folder / f"value-replay-{document_id}.json").write_text(json.dumps({"leaf": leaf}), encoding="utf-8")


class ReplayBinding:
    def __init__(self, account, token):
        self.account, self.token = account, token
        self.opener = urllib.request.build_opener(NoRedirect())

    def run(self, model, payload):
        if model != DEFAULT_WORKERS_AI_MODEL:
            raise ValueError("Uventet modell")
        url = f"https://api.cloudflare.com/client/v4/accounts/{self.account}/ai/run/{model}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with self.opener.open(req, timeout=90) as response:
            body = json.loads(bounded_read(response, 1024 * 1024))
        if body.get("success") is not True:
            raise WorkersAIError("provider_error")
        return body["result"]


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


def replay(folder):
    account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
    if not re.fullmatch(r"[a-fA-F0-9]{32}", account):
        raise ValueError("Ugyldig konto")
    token = os.environ.get("CLOUDFLARE_AI_DIAGNOSTIC_TOKEN")
    if not token:
        for document_id in REPLAY_PARTS:
            (folder / f"value-replay-{document_id}.json").unlink(missing_ok=True)
        print(json.dumps({"replay": "missing_ai_diagnostic_token"}))
        return
    provider = WorkersAIProvider(ReplayBinding(account, token), DEFAULT_WORKERS_AI_MODEL)
    for document_id in REPLAY_PARTS:
        path = folder / f"value-replay-{document_id}.json"
        if not path.is_file():
            continue
        try:
            leaf = json.loads(path.read_text(encoding="utf-8"))["leaf"]
            if not isinstance(leaf, str) or not 0 < len(leaf) <= MAX_CHUNK_CHARACTERS:
                raise ValueError("Ugyldig del")
            result = asyncio.run(replay_one(provider, leaf))
        except WorkersAIError as exc:
            result = {"replay": "ai_unavailable", "category": exc.category if exc.category in AI_CATEGORIES else "unknown",
                      "http": exc.http if type(exc.http) is int and 400 <= exc.http <= 599 else None}
        except Exception:
            result = {"replay": "unavailable"}
        finally:
            path.unlink(missing_ok=True)
        print(json.dumps({"document_id": document_id, **result}, sort_keys=True))


def classify_error(error):
    # Only fixed labels and bounded numeric fields may leave this function.
    error = error if isinstance(error, str) else ""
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
        "max_unique_values_per_chunk": max(
            (len(validate_preserved_values(chunk, "")) for _, chunk in chunks), default=0),
    }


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


def read_r2(folder):
    bucket = os.environ["CLOUDFLARE_R2_BUCKET_NAME"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", bucket):
        raise ValueError("Ugyldig R2-bucket")
    wrangler = ROOT / "cloudflare" / "node_modules" / ".bin" / "wrangler"

    def download(key, path):
        # Read-only token, fixed GET operation; suppress raw CLI output.
        subprocess.run([str(wrangler), "r2", "object", "get", bucket + "/" + key,
                        "--file=" + str(path), "--remote"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)

    for row in load_rows(folder):
        document_id = row["document_id"]
        try:
            verify_stored_document(row, folder, download)
            (folder / str(document_id) / "verified").write_text("yes")
            print(f"Dokument {document_id}: R2-original verifisert")
        except Exception:
            print(f"Dokument {document_id}: R2-original ikke bekreftet")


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


def diagnose(folder):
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
                with (local / "original.pdf").open("rb") as handle:
                    raw = bounded_read(handle, MAX_PDF)
                route = "verified_r2"
            else:
                manifest, raw = build_document(
                    opener, row, listings, observe_pdf=observe if document_id in PDF_PROBE_IDS else None
                )
                if manifest["schema"] == 2:
                    from bemobi_cvm_padding_normalization import processing_copy
                    raw = processing_copy(raw, manifest)
                route = "verified_official"
            source = extract_pdf_text(raw)
            metrics = source_metrics(source)
            print(json.dumps({"document_id": document_id, "original": route, **metrics}, sort_keys=True))
            if document_id in REPLAY_PARTS:
                prepare_replay(folder, document_id, source)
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
                metrics = diagnose_ir(item, opener)
            except Exception:
                metrics = {"original": "ir_pdf_not_verified"}
            print(json.dumps({"document_id": item["document_id"], **metrics}, sort_keys=True))
    print("Diagnose fullført; ingen nye AI-kall, ingen endringer i D1, R2 eller køen.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("collect", "read-r2", "diagnose", "replay"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    {"collect": collect, "read-r2": read_r2, "diagnose": diagnose, "replay": replay}[args.mode](args.folder)
