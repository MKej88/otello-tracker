"""Complete private parts of the interrupted March report before publication."""
import hashlib
import json

from bemobi_document_translation import (
    _checkpoint_identity, _new_trace, _ObservedProvider, _ordered_normalized_values,
    _part_identity, _read_translation_checkpoint, _translate_document_parts,
    _write_translation_checkpoint, extract_pdf_text, probe_workers_ai,
    reconcile_percentage_words, recovery_source_digest, stable_chunks,
)
from bemobi_translation_mirror import read_translation_mirror
from bemobi_translation_recovery import filing_identity, verified_pdf_hash

GUARD = """
id=296 AND document_type='CVM_IPE_METADATA'
AND source_id IN (SELECT id FROM sources WHERE code='CVM')
AND substr(published_at,1,10)='2026-03-19'
AND translation_status='PROCESSING' AND translation_attempts=3 AND translation_error IS NULL
AND translation_processed_at='2026-12-21T19:43:47.885Z'
AND translation_processed_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-30 minutes')
AND CASE WHEN json_valid(metadata_json) THEN
 json_extract(metadata_json,'$.is_latest_version')=1
 AND json_type(metadata_json,'$.translation_fragment_resume_983')='object'
 ELSE 0 END
"""
STATE = "bemobi_296_private_parts_v1"
# A stopped invocation releases its lease after the maximum scheduled runtime.
# Limit repeated interruptions even if no exception reaches Python.
CLAIM = """
INSERT INTO runtime_state(key,value,updated_at)
SELECT ?,json_object('runs',1,'stalls',1,'busy',1),strftime('%Y-%m-%dT%H:%M:%fZ','now')
FROM source_documents WHERE """ + GUARD + """
ON CONFLICT(key) DO UPDATE SET
 value=json_set(value,'$.busy',1,'$.runs',json_extract(value,'$.runs')+1,
                '$.stalls',json_extract(value,'$.stalls')+1),
 updated_at=excluded.updated_at
WHERE json_extract(value,'$.runs')<80 AND json_extract(value,'$.stalls')<3
AND (json_extract(value,'$.busy')=0 OR updated_at<strftime('%Y-%m-%dT%H:%M:%fZ','now','-16 minutes'))
"""
RELEASE = """
UPDATE source_documents SET translation_status='PENDING',translation_attempts=translation_attempts-1,
 translation_processed_at=NULL WHERE """ + GUARD + """
AND url=? AND metadata_json=? AND content_sha256 IS ? AND translated_pdf_key IS ?
"""


def saved_count(state):
    # D1 can encode a bound JavaScript integer as a JSON real (e.g. 57.0).
    count = state.get("parts")
    if type(count) in (int, float) and 44 <= count <= 87 and int(count) == count:
        return int(count)
    return 44


async def resume_private_parts(repository, bucket, provider):
    row = await repository.first(
        "SELECT url,metadata_json,content_sha256,translated_pdf_key,'CVM' AS source_code "
        "FROM source_documents WHERE " + GUARD, ())
    if not row or not filing_identity(row["url"]):
        return
    marker, digest = recovery_source_digest(json.loads(row["metadata_json"]))
    if marker != "translation_fragment_resume_983":
        return
    claim = await repository.run(CLAIM, (STATE,))
    if claim.meta.changes != 1:
        return
    raw = await read_translation_mirror(bucket, row["url"], delivery="2026-03-19")
    if hashlib.sha256(raw).hexdigest() != digest or not verified_pdf_hash(row, raw):
        return
    source = extract_pdf_text(raw)
    parts = stable_chunks(source)
    if (len(source) != 290596 or len(parts) != 87
            or _ordered_normalized_values(source) != _ordered_normalized_values(
                "\n\n".join(text for _, text in parts))):
        return
    identity = _checkpoint_identity(digest, source, provider.model)
    if (await probe_workers_ai(provider))["status"] != "ok":
        return
    trace = _new_trace(296, "CVM", provider)
    trace["recovery_source_marker"] = marker
    # Run 6645 verified the first 44 parts. Recheck every part for final assembly.
    record = await repository.first("SELECT value FROM runtime_state WHERE key=?", (STATE,))
    start = saved_count(json.loads(record["value"]))
    if start < len(parts):
        await _translate_document_parts(bucket, identity, parts[start:], _ObservedProvider(provider, trace), trace)
        count = start + trace["parts_reused"] + trace["parts_saved"]
    else:
        # Give final readback its own invocation, without any translation calls.
        count = len(parts)
        translations = []
        for key, text in parts:
            part = await _read_translation_checkpoint(bucket, _part_identity(identity, key, text), text)
            if not part:
                return
            translations.append(part)
        body = reconcile_percentage_words(source, "\n\n".join(translations))
        if _ordered_normalized_values(source) != _ordered_normalized_values(body):
            return
        await _write_translation_checkpoint(bucket, identity, body)
        if await _read_translation_checkpoint(bucket, identity, source) != body:
            return
        # Return the interrupted attempt only after the complete translation
        # is durable. The regular path still validates, summarizes and renders.
        await repository.run(RELEASE, (row["url"], row["metadata_json"], row["content_sha256"],
                                       row["translated_pdf_key"]))
    await repository.run(
        """UPDATE runtime_state SET value=json_set(value,'$.busy',0,'$.stalls',0,'$.parts',CAST(? AS INTEGER)),
           updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE key=?""",
        (count, STATE))


# The full translation was read back successfully, but its subsequent
# publication invocation did not finish. No document attempts are reset.
FINAL_GUARD = GUARD.replace("2026-12-21T19:43:47.885Z", "2026-12-21T23:49:47.847Z").replace(
    "-30 minutes", "-16 minutes") + """
 AND EXISTS (SELECT 1 FROM runtime_state WHERE key='bemobi_296_private_parts_v1'
 AND json_extract(value,'$.parts')=87 AND json_extract(value,'$.busy')=0)
"""
FINAL_STATE = "bemobi_296_final_v1"
FINAL_CLAIM = CLAIM.replace(GUARD, FINAL_GUARD).replace("<80", "<12")
PUBLISH = """
UPDATE source_documents SET content_sha256=?,original_language='pt',
 extraction_status='READY',translation_status='READY',summary_status='READY',
 norwegian_title=?,norwegian_summary=?,translated_pdf_key=?,
 translation_processed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
 translator_model=?,translator_version=?,translation_character_count=?
WHERE """ + FINAL_GUARD + """
 AND url=? AND metadata_json=? AND content_sha256 IS ? AND translated_pdf_key IS ?
"""


class SummaryPause(Exception):
    pass


class SummaryBudget:
    calls = 0

    def __init__(self, provider):
        self.provider = provider

    async def complete(self, instruction, text):
        if self.calls >= 2:
            raise SummaryPause()
        self.calls += 1
        return await self.provider.complete(instruction, text)


async def finish_report(repository, bucket, provider):
    from bemobi_document_translation import (
        TRANSLATOR_VERSION, _checkpoint_key, _summarize_document,
        archive_verified_translation, render_norwegian_pdf, translated_object_key,
    )
    from bemobi_cvm_mirror import _read

    row = await repository.first(
        "SELECT url,metadata_json,published_at,content_sha256,translated_pdf_key,'CVM' AS source_code "
        "FROM source_documents WHERE " + FINAL_GUARD, ())
    if not row or not filing_identity(row["url"]):
        return
    metadata = json.loads(row["metadata_json"])
    marker, digest = recovery_source_digest(metadata)
    if marker != "translation_fragment_resume_983":
        return
    claim = await repository.run(FINAL_CLAIM, (FINAL_STATE,))
    if claim.meta.changes != 1:
        return
    raw = await read_translation_mirror(bucket, row["url"], delivery="2026-03-19")
    if hashlib.sha256(raw).hexdigest() != digest or not verified_pdf_hash(row, raw):
        return
    record = await repository.first("SELECT value FROM runtime_state WHERE key=?", (FINAL_STATE,))
    state = json.loads(record["value"])
    # Avoid parsing the 290k-character source PDF and the output PDF in
    # the same invocation. Bind the cached extract to the verified original.
    key = _checkpoint_key({"pdf_sha256": digest, "stage": FINAL_STATE})
    if not state.get("source"):
        source = extract_pdf_text(raw)
        if len(source) != 290596:
            return
        identity = _checkpoint_identity(digest, source, provider.model)
        if not await _read_translation_checkpoint(bucket, identity, source):
            return
        await bucket.put(key, source.encode(), http_metadata={"contentType": "text/plain"})
        state["source"] = identity["source_text_sha256"]
    else:
        source = (await _read(bucket, key, 2_000_000)).decode()
        identity = _checkpoint_identity(digest, source, provider.model)
        if identity["source_text_sha256"] != state["source"]:
            return
        budget = SummaryBudget(provider)
        try:
            title, summary = await _summarize_document(budget, source, bucket=bucket, identity=identity)
        except SummaryPause:
            pass
        else:
            # Reserve an entire invocation for PDF generation and readback.
            if not budget.calls:
                body = await _read_translation_checkpoint(bucket, identity, source)
                if not body or _ordered_normalized_values(source) != _ordered_normalized_values(body):
                    return
                pdf_key = translated_object_key(digest)
                pdf = render_norwegian_pdf(title, row["published_at"], body)
                await archive_verified_translation(bucket, pdf_key, source, row["published_at"], pdf)
                stored = row["content_sha256"] if metadata.get("hash_scope") == "CVM_IPE_METADATA_ROW" else None
                await repository.run(PUBLISH, (
                    stored or digest, title, summary, pdf_key, provider.model, TRANSLATOR_VERSION,
                    len(source), row["url"], row["metadata_json"], row["content_sha256"], row["translated_pdf_key"]))
    state.update(busy=0, stalls=0)
    await repository.run("UPDATE runtime_state SET value=? WHERE key=?", (json.dumps(state), FINAL_STATE))
