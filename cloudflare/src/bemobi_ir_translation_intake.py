"""Bounded translation intake for official Bemobi IR snapshot documents."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from urllib.parse import urlsplit

from bemobi_ir_news import COMPANY_ID, STATE_KEY

DOCUMENT_TYPE = "BEMOBI_IR_FILING_PDF"
STAGE_LIMIT = 4
BUFFER_TARGET = 8


def official_identity(record):
    try:
        identifier = record["id"]
        published = date.fromisoformat(record["date"]).isoformat()
        url = record["url"]
        if not isinstance(identifier, str) or not 0 < len(identifier) <= 128:
            return None
        parsed = urlsplit(url)
        uuid = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
        if parsed.scheme != "https" or parsed.netloc not in {"api.mziq.com", "filemanager-cdn.mziq.com"} or parsed.fragment:
            return None
        if parsed.netloc == "filemanager-cdn.mziq.com":
            valid = re.fullmatch(rf"/published/{COMPANY_ID}/{uuid}", parsed.path) and not parsed.query
        else:
            valid = re.fullmatch(rf"/mzfilemanager/v2/d/{COMPANY_ID}/{uuid}", parsed.path) and parsed.query in {"", "origin=2"}
        if not valid:
            return None
        return "bemobi-ir-translation:" + hashlib.sha256(
            json.dumps([identifier, published, url], separators=(",", ":")).encode()
        ).hexdigest()
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


async def stage_ir_translations(repository, *, target_date):
    # Use only the last validated official feed; no network I/O here.
    snapshot = await repository.first("SELECT value FROM runtime_state WHERE key=? LIMIT 1", (STATE_KEY,))
    records = []
    if snapshot:
        payload = json.loads(snapshot["value"])
        records = payload.get("rows", [])
        if not isinstance(records, list) or len(records) > 3000:
            raise ValueError("Ugyldig Bemobi IR-snapshot")
    existing = await repository.all(
        """SELECT sd.external_id,sd.translation_status,sd.translation_attempts
           FROM source_documents sd JOIN sources s ON s.id=sd.source_id
           WHERE s.code='BEMOBI_IR' AND sd.document_type=?""", (DOCUMENT_TYPE,))
    seen = {row["external_id"] for row in existing}
    staged = sum(row.get("translation_status") in {"PENDING","PROCESSING","FAILED"}
                 and int(row.get("translation_attempts") or 0)<3 for row in existing)
    capacity = min(STAGE_LIMIT, max(0, BUFFER_TARGET-staged))
    today = date.fromisoformat(target_date)
    try:
        cutoff = today.replace(year=today.year-2)
    except ValueError:
        cutoff = today.replace(year=today.year-2, day=28)
    count = 0
    for record in sorted((r for r in records if isinstance(r, dict)),
                         key=lambda r: str(r.get("date") or ""), reverse=True):
        if count >= capacity:
            break
        external_id = official_identity(record)
        if not external_id or external_id in seen or not cutoff.isoformat() <= record["date"] <= target_date:
            continue
        title = str(record.get("title") or "").strip()
        if not title or len(title)>1000:
            continue
        # Immutable feed ID/date/URL combination: rediscovery never overwrites status.
        await repository.run(
            """INSERT INTO source_documents(source_id,external_id,document_type,title,published_at,url,
                      metadata_json,translation_status,extraction_status,summary_status)
               SELECT s.id,?,?,?,?,?,json_set(?,'$.translation_backfill_queued_at',
                   strftime('%Y-%m-%dT%H:%M:%fZ','now')),'PENDING','PENDING','PENDING' FROM sources s
               WHERE s.code='BEMOBI_IR' AND NOT EXISTS
               (SELECT 1 FROM source_documents sd WHERE sd.source_id=s.id AND sd.external_id=?)""",
            (external_id,DOCUMENT_TYPE,title,record["date"]+"T00:00:00Z",record["url"],
             json.dumps({"discovered_via":"bemobi_official_ir_news"}),external_id))
        seen.add(external_id)
        count += 1
    # Requeue only previously detected English, latest CVM filings, without resetting attempts.
    await repository.run(
        """UPDATE source_documents SET translation_status='PENDING',summary_status='PENDING'
           WHERE id IN (SELECT sd.id FROM source_documents sd JOIN sources s ON s.id=sd.source_id
             WHERE s.code='CVM' AND sd.document_type='CVM_IPE_METADATA'
               AND sd.translation_status='NOT_REQUIRED' AND sd.original_language='en'
               AND COALESCE(sd.translation_attempts,0)<3
               AND date(sd.published_at) BETWEEN ? AND ?
               AND CASE WHEN json_valid(sd.metadata_json) THEN json_extract(sd.metadata_json,'$.is_latest_version')=1 ELSE 0 END
             ORDER BY sd.published_at DESC,sd.id DESC LIMIT 4)
           AND translation_status='NOT_REQUIRED' AND original_language='en'""",
        (cutoff.isoformat(),target_date))
    return {"status":"ok","ir_staged":count}
