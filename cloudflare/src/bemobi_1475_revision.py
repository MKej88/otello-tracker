"""One source-checked replacement of the published link, retaining the old PDF."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from bemobi_cvm_mirror import _read
from bemobi_cvm_rad import filing_identity
from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, TRANSLATOR_VERSION, MAX_PDF_BYTES,
    _checkpoint_identity, _read_translation_checkpoint, archive_verified_translation,
    extract_pdf_text, recovery_source_digest, render_norwegian_pdf,
)
from bemobi_percentage_words import reconcile_percentage_words
from bemobi_translation_keys import translated_object_key
from bemobi_translation_mirror import read_translation_mirror
from bemobi_translation_recovery import verified_pdf_hash

# Audited 16 Dec 2026 against CVM filing 1562202 and news item 824.
# Transport wrappers can vary. Require both the exact verified R2 PDF digest
# from the last recovery and the independently extracted official text digest.
SOURCE_TEXT_SHA256 = "0bba116b4800a06da2d10bb324e09e25482c9017dddd6d177bb80f2341fcba75"
PREVIOUS_PDF_SHA256 = "acb840f28a1ca13699ba9f38a72234b377a50ed84092623c1a8bb2b2a09f0b2b"
_GUARD = """
id=1475 AND document_type='CVM_IPE_METADATA'
 AND source_id IN (SELECT id FROM sources WHERE code='CVM')
 AND substr(published_at,1,10)='2026-08-27'
 AND translation_status='READY' AND summary_status='READY'
 AND translation_error IS NULL AND translation_processed_at IS NOT NULL
 AND CASE WHEN json_valid(metadata_json) THEN
     json_extract(metadata_json,'$.is_latest_version')=1
     AND json_type(metadata_json,'$.translation_percentage_revision') IS NULL
 ELSE 0 END
"""
_SELECT = """
SELECT url, published_at, metadata_json, content_sha256, translated_pdf_key,
 norwegian_title, translation_processed_at, translator_model, translator_version, 'CVM' AS source_code
FROM source_documents WHERE """ + _GUARD
_UPDATE = """
UPDATE source_documents SET translated_pdf_key=?,
 metadata_json=json_set(metadata_json,'$.translation_percentage_revision',
   json_object('previous_key',translated_pdf_key,'previous_sha256',?,
     'published_sha256',?,'published_at',strftime('%Y-%m-%dT%H:%M:%fZ','now')))
WHERE """ + _GUARD + """
 AND translated_pdf_key=? AND metadata_json=? AND translation_processed_at=?
 AND url=? AND published_at=? AND content_sha256 IS ? AND norwegian_title=?
 AND translator_model=? AND translator_version=?
"""


async def publish_verified_revision(repository, bucket, *, now=None):
    """Only on an idle tick. No AI call, requeue or overwrite of the old edition."""
    if (now or datetime.now(timezone.utc)) >= datetime(2026, 12, 19, tzinfo=timezone.utc):
        return None
    row = await repository.first(_SELECT, ())
    if not row:
        return None
    if (filing_identity(row["url"]) != ("1562202", "1086908", "1")
            or row["translator_model"] != DEFAULT_WORKERS_AI_MODEL or row["translator_version"] != TRANSLATOR_VERSION):
        return {"status": "identity_mismatch"}
    marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
    if marker != "translation_text_only_retry_1245" or row["translated_pdf_key"] != translated_object_key(digest):
        return {"status": "source_mismatch"}
    date = row["published_at"][:10]
    raw = await read_translation_mirror(bucket, row["url"], delivery=date)
    if hashlib.sha256(raw).hexdigest() != digest or not verified_pdf_hash(row, raw):
        return {"status": "source_mismatch"}
    source = extract_pdf_text(raw)
    if (hashlib.sha256(source.encode()).hexdigest() != SOURCE_TEXT_SHA256
            or "49% (quarenta e nove por cento)" not in " ".join(source.split())):
        return {"status": "source_text_mismatch"}
    old = await _read(bucket, row["translated_pdf_key"], MAX_PDF_BYTES)
    if hashlib.sha256(old).hexdigest() != PREVIOUS_PDF_SHA256:
        return {"status": "previous_pdf_mismatch"}
    identity = _checkpoint_identity(digest, source, row["translator_model"])
    text = await _read_translation_checkpoint(bucket, identity, source)
    if not text or render_norwegian_pdf(row["norwegian_title"], date, text) != old:
        return {"status": "checkpoint_mismatch"}
    revised = reconcile_percentage_words(source, text)
    if (" ".join(text.split()).count("49% (førtifem prosent") != 1
            or " ".join(revised.split()).count("49% (førtini prosent)") != 1):
        return {"status": "unexpected_translation"}
    pdf = render_norwegian_pdf(row["norwegian_title"], date, revised)
    key = translated_object_key(digest, percent_revision=True)
    await archive_verified_translation(bucket, key, source, date, pdf)
    # Switch the pointer only after both files have passed readback and the
    # database still describes the exact row that was initially inspected.
    if await _read(bucket, row["translated_pdf_key"], MAX_PDF_BYTES) != old:
        return {"status": "previous_pdf_changed"}
    result = await repository.run(_UPDATE, (
        key, PREVIOUS_PDF_SHA256, hashlib.sha256(pdf).hexdigest(),
        row["translated_pdf_key"], row["metadata_json"], row["translation_processed_at"],
        row["url"], row["published_at"], row["content_sha256"], row["norwegian_title"],
        row["translator_model"], row["translator_version"],
    ))
    changed = getattr(getattr(result, "meta", None), "changes", 0)
    return {"status": "published" if int(changed) == 1 else "row_changed"}
