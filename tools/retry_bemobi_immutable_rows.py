"""One controlled retry for the three reproduced financial-row failures (#983)."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from diagnose_bemobi_five_documents import classify_error
from bemobi_cvm_rad import filing_identity
from mirror_bemobi_translation_queue import ROOT
from reactivate_bemobi_translation_documents import d1_client, verify_stored_document

IDS = (292, 287, 7536)
# All three were exhausted before #1094 entered production. Never reset a newer attempt.
CUTOFF = "2026-12-02T05:58:00.000Z"
EXPIRES = datetime(2026, 12, 6, tzinfo=UTC)
MARKER = "$.translation_immutable_rows_retry_1094"
SELECT = """
SELECT sd.id AS document_id, sd.url, substr(sd.published_at,1,10) AS delivery,
       sd.translation_status AS status, sd.translation_attempts AS attempts,
       sd.translation_processed_at AS processed_at, sd.translation_error AS error,
       CASE WHEN json_valid(sd.metadata_json) THEN
         json_extract(sd.metadata_json,'$.is_latest_version') END AS latest,
       CASE WHEN json_valid(sd.metadata_json) THEN
         json_extract(sd.metadata_json,'$.translation_immutable_rows_retry_1094') END AS retried
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='CVM' AND sd.document_type='CVM_IPE_METADATA' AND sd.id=?
"""
UPDATE = """
UPDATE source_documents
SET translation_status='PENDING', translation_attempts=2, translation_error=NULL,
    translation_processed_at=NULL, extraction_status='PENDING', summary_status='PENDING',
    metadata_json=json_set(metadata_json,'$.translation_immutable_rows_retry_1094',
      strftime('%Y-%m-%dT%H:%M:%fZ','now'))
WHERE id=? AND url=? AND substr(published_at,1,10)=?
  AND source_id IN (SELECT id FROM sources WHERE code='CVM')
  AND document_type='CVM_IPE_METADATA'
  AND translation_status='FAILED' AND translation_attempts=3
  AND translation_processed_at=? AND translation_processed_at<=? AND translation_error=?
  AND CASE WHEN json_valid(metadata_json) THEN
    json_extract(metadata_json,'$.is_latest_version')=1
    AND json_extract(metadata_json,'$.translation_immutable_rows_retry_1094') IS NULL
    ELSE 0 END
"""


def eligible(row):
    timestamp = row.get("processed_at")
    return (row.get("document_id") in IDS and row.get("status") == "FAILED"
            and type(row.get("attempts")) is int and row["attempts"] == 3
            and row.get("latest") == 1 and row.get("retried") is None
            and isinstance(timestamp, str)
            and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", timestamp))
            and timestamp <= CUTOFF
            and isinstance(row.get("delivery"), str)
            and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["delivery"]))
            and isinstance(row.get("url"), str) and bool(filing_identity(row["url"]))
            and classify_error(row.get("error"))["reason"] in
            {"missing_values", "financial_rows_unverified", "value_validation_unknown"})


def verification_reason(exc, stage):
    """Log only bounded categories; never print credentials, paths or raw CLI output."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return f"{stage}_timeout"
    if isinstance(exc, subprocess.CalledProcessError):
        return f"{stage}_download_failed"
    if isinstance(exc, json.JSONDecodeError):
        return "manifest_invalid_json"
    if isinstance(exc, ValueError):
        known = {
            "Publiseringsdato avviker": "manifest_delivery_mismatch",
            "CVM-reservens identitet stemmer ikke": "manifest_identity_mismatch",
            "CVM-reservens manifest er ugyldig": "manifest_invalid",
            "CVM-reserven avviker fra tidligere verifisert SHA-256": "manifest_sha_mismatch",
            "CVM-reservens PDF består ikke integritetskontrollen": "pdf_integrity_failed",
            "Ugyldig SHA-256": "manifest_invalid_sha",
        }
        return known.get(str(exc), f"{stage}_validation_failed")
    if isinstance(exc, OSError):
        return f"{stage}_io_failed"
    return f"{stage}_unexpected"


def collect(folder, query, download, *, now):
    folder.mkdir(parents=True, exist_ok=True)
    verified = []
    if now < EXPIRES:
        for doc in IDS:
            rows = query(SELECT, (doc,))["results"]
            if len(rows) != 1 or rows[0].get("document_id") != doc or not eligible(rows[0]):
                print(f"Dokument {doc}: ikke kvalifisert")
                continue
            row = rows[0]
            stage = "manifest"

            def tracked_download(key, path):
                nonlocal stage
                stage = "manifest" if path.name == "manifest.json" else "pdf"
                download(key, path)

            try:
                verify_stored_document(row, folder, tracked_download)
            except Exception as exc:
                print(f"Dokument {doc}: R2-verifikasjon feilet ({verification_reason(exc, stage)}); uendret")
                continue
            verified.append(row)
            print(f"Dokument {doc}: original og manifest verifisert")
    (folder / "verified.json").write_text(json.dumps(verified), encoding="utf-8")
    return len(verified)


def recover(folder, query, *, now):
    if now >= EXPIRES:
        print("Engangsvindu utløpt; ingen endring")
        return 0
    items = json.loads((folder / "verified.json").read_text(encoding="utf-8"))
    if (not isinstance(items, list) or len(items) > len(IDS)
            or any(not eligible(item) for item in items)
            or len({item["document_id"] for item in items}) != len(items)):
        raise ValueError("Ugyldig avgrenset verifikasjonsliste")
    count = 0
    for item in items:
        doc = item["document_id"]
        rows = query(SELECT, (doc,))["results"]
        if rows != [item]:
            print(f"Dokument {doc}: endret siden kontroll; uendret")
            continue
        result = query(UPDATE, (doc, item["url"], item["delivery"],
                              item["processed_at"], CUTOFF, item["error"]))
        changed = result.get("meta", {}).get("changes")
        if changed not in (0, 1):
            raise ValueError("Uventet antall oppdaterte rader")
        count += changed
        print(f"Dokument {doc}: " + ("ett nytt forsøk i kø" if changed else "uendret"))
    print(f"Reaktivert: {count}; maksimalt tre; ingen oversettelser publisert")
    return count


def r2_download_env(environ):
    """Use the established R2 credential only for Wrangler; retain separate D1 access."""
    child = dict(environ)
    token = child.pop("CLOUDFLARE_R2_API_TOKEN", "")
    child.pop("CLOUDFLARE_READ_TOKEN", None)
    if not token.strip():
        raise ValueError("Mangler etablert R2-tilgang")
    child["CLOUDFLARE_API_TOKEN"] = token
    return child


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("collect", "recover"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    now = datetime.now(UTC)
    if args.mode == "recover":
        if now >= EXPIRES:
            print("Engangsvindu utløpt; ingen endring")
            return
        recover(args.folder, d1_client("CLOUDFLARE_API_TOKEN"), now=now)
        return
    if now >= EXPIRES:
        args.folder.mkdir(parents=True, exist_ok=True)
        (args.folder / "verified.json").write_text("[]", encoding="utf-8")
        return
    bucket = os.environ["CLOUDFLARE_R2_BUCKET_NAME"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,63}", bucket):
        raise ValueError("Ugyldig R2-bucket")
    wrangler = ROOT / "cloudflare" / "node_modules" / ".bin" / "wrangler"
    r2_env = r2_download_env(os.environ)

    def download(key, path):
        subprocess.run([str(wrangler), "r2", "object", "get", bucket + "/" + key,
                        "--file=" + str(path), "--remote"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45,
                       env=r2_env)

    collect(args.folder, d1_client("CLOUDFLARE_READ_TOKEN"), download, now=now)


if __name__ == "__main__":
    main()
