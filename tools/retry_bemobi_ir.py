"""One additional attempt for two explicitly verified IR PDF failures."""
from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path

from diagnose_bemobi_five_documents import classify_error, diagnose_ir, ir_record
from bemobi_ir_translation_intake import DOCUMENT_TYPE
from mirror_bemobi_translation_queue import NoRedirect
from reactivate_bemobi_translation_documents import d1_client
from retry_bemobi_cvm_292 import fingerprint

CUTOFF = "2026-11-30T10:18:02.000Z"
EXPECTED = {
    8702: ("2026-11-12", {"reason": "missing_values", "missing_count": 2},
           "ae8144a7eaf40ded49dff88f78379afbcc4456d4a18b0a099f23f0ec54523870", "en", 1),
    8703: ("2026-10-14", {"reason": "ai_error", "ai_code": None, "ai_category": "binding_error"},
           "2f71433675af46e1f2a9c29f5542e3b665a3e95f45e64b230d8efe04ef994599", "pt", 2),
}
SELECT_SQL = """
SELECT sd.id AS document_id, sd.url, sd.external_id, sd.document_type,
       substr(sd.published_at,1,10) AS delivery, sd.translation_status AS status,
       sd.translation_attempts AS attempts, sd.translation_processed_at AS processed_at,
       sd.translation_error AS error
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='BEMOBI_IR' AND sd.id=?
"""
UPDATE_SQL = """
UPDATE source_documents SET translation_status='PENDING', translation_attempts=2,
    translation_error=NULL, extraction_status='PENDING', summary_status='PENDING',
    translation_processed_at=NULL
WHERE id=? AND url=? AND external_id=? AND document_type=? AND substr(published_at,1,10)=?
 AND source_id IN (SELECT id FROM sources WHERE code='BEMOBI_IR')
 AND translation_status='FAILED' AND translation_attempts=3
 AND translation_processed_at=? AND translation_processed_at<=? AND translation_error=?
"""


def eligible(row):
    expected = EXPECTED.get(row.get("document_id"))
    timestamp = row.get("processed_at")
    return bool(expected and row.get("delivery") == expected[0]
                and row.get("document_type") == DOCUMENT_TYPE
                and row.get("status") == "FAILED" and type(row.get("attempts")) is int
                and row["attempts"] == 3 and isinstance(timestamp, str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", timestamp)
                and timestamp <= CUTOFF and classify_error(row.get("error")) == expected[1])


def collect(folder):
    folder.mkdir(parents=True, exist_ok=True)
    query = d1_client("CLOUDFLARE_READ_TOKEN")
    selected = []
    for document_id in EXPECTED:
        rows = query(SELECT_SQL, (document_id,))["results"]
        if len(rows) == 1 and rows[0]["document_id"] == document_id and eligible(rows[0]):
            item = ir_record(rows[0], query)
            if item:
                selected.append({**item, "fingerprint": fingerprint(rows[0])})
                continue
        print(f"Dokument {document_id}: ikke kvalifisert eller identitet ikke bekreftet")
    (folder / "rows.json").write_text(json.dumps(selected), encoding="utf-8")


def load_items(path):
    items = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(items, list) or len(items) > len(EXPECTED)
            or any(item.get("document_id") not in EXPECTED for item in items)
            or len({item["document_id"] for item in items}) != len(items)):
        raise ValueError("Ugyldig avgrenset dokumentliste")
    return items


def verified_metrics(document_id, metrics):
    _, _, digest, language, pages = EXPECTED[document_id]
    return (metrics.get("original") == "verified_ir_snapshot_pdf"
            and metrics.get("pdf_sha256") == digest and metrics.get("language") == language
            and metrics.get("pages") == pages and metrics.get("chunks") == 1
            and metrics.get("values_lost_by_chunking") == 0
            and metrics.get("exceeds_limit") is False)


def verify(folder):
    opener = urllib.request.build_opener(NoRedirect())
    verified = []
    for item in load_items(folder / "rows.json"):
        document_id = item["document_id"]
        try:
            metrics = diagnose_ir(item, opener)
            if verified_metrics(document_id, metrics):
                verified.append(item)
                print(f"Dokument {document_id}: originalens eksakte hash og tekst verifisert")
                continue
        except Exception:
            pass
        print(f"Dokument {document_id}: original ikke bekreftet; ingen reaktivering")
    (folder / "verified.json").write_text(json.dumps(verified), encoding="utf-8")


def reactivate_one(item, query):
    document_id = item["document_id"]
    if document_id not in EXPECTED:
        raise ValueError("Uventet dokument-ID")
    rows = query(SELECT_SQL, (document_id,))["results"]
    if len(rows) != 1:
        return 0
    row = rows[0]
    if row["document_id"] != document_id or not eligible(row) or fingerprint(row) != item["fingerprint"]:
        return 0
    current = ir_record(row, query)
    if not current or current != {k: item[k] for k in ("document_id", "record", "external_id")}:
        return 0
    result = query(UPDATE_SQL, (document_id, row["url"], row["external_id"], row["document_type"],
                                row["delivery"], row["processed_at"], CUTOFF, row["error"]))
    changes = result.get("meta", {}).get("changes")
    if changes not in (0, 1):
        raise ValueError("Uventet antall endrede rader")
    return changes


def recover(folder):
    items = load_items(folder / "verified.json")
    selected = {item["document_id"]: item for item in load_items(folder / "rows.json")}
    if any(selected.get(item["document_id"]) != item for item in items):
        raise ValueError("Uventet verifikasjonsliste")
    if not items:
        print("Ingen verifiserte dokumenter; ingen endring")
        return
    query = d1_client("CLOUDFLARE_API_TOKEN")
    count = 0
    for item in items:
        changed = reactivate_one(item, query)
        count += changed
        print(f"Dokument {item['document_id']}: " + ("reaktivert" if changed else "uendret"))
    print(f"Reaktivert: {count}; maksimalt to; ett nytt forsøk per dokument. Ingen oversettelser publisert.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("collect", "verify", "recover"))
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    {"collect": collect, "verify": verify, "recover": recover}[args.mode](args.folder)
