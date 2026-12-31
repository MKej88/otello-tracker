import json
import sqlite3

from bemobi_252_frame_probe import CLAIM, KEY, SELECT, safe_frame_result


def test_safe_frame_result_omits_arbitrary_fields():
    assert safe_frame_result({
        "status": "rejected", "numeric_frame_result": "fragment_rejected",
        "numeric_frame_last_class": "punctuation", "raw": "private",
    }) == {"status": "rejected", "numeric_frame_result": "fragment_rejected",
           "numeric_frame_last_class": "punctuation"}
    assert safe_frame_result({
        "status": "rejected", "numeric_frame_result": "private",
        "numeric_frame_last_class": ["punctuation"],
    }) == {"status": "rejected"}


def test_probe_claim_matches_exact_unchanged_exhausted_row_once():
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
        CREATE TABLE sources(id INTEGER, code TEXT);
        INSERT INTO sources VALUES (1, 'CVM');
        CREATE TABLE source_documents(id INTEGER,source_id INTEGER,url TEXT,metadata_json TEXT,
            document_type TEXT,published_at TEXT,translation_status TEXT,translation_attempts INTEGER,
            translation_processed_at TEXT,translation_error TEXT);
        CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT);
        """)
        meta = json.dumps({"is_latest_version": 1, "translation_post_1295_retry_252": {}})
        db.execute("INSERT INTO source_documents VALUES (252,1,'https://example.test',?,"
                   "'CVM_IPE_METADATA','2025-08-14','FAILED',3,'2026-12-19T13:32:09.985Z',?)",
                   (meta, "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"))
        row = db.execute(SELECT, (KEY,)).fetchone()
        assert row == ("https://example.test", meta)
        args = (KEY, '{"status":"claimed"}', KEY, *row)
        db.execute("UPDATE source_documents SET translation_status='PENDING'")
        assert db.execute(CLAIM, args).rowcount == 0
        db.execute("UPDATE source_documents SET translation_status='FAILED'")
        assert db.execute(CLAIM, args).rowcount == 1
        assert db.execute(CLAIM, args).rowcount == 0
        assert db.execute("SELECT translation_status,translation_attempts FROM source_documents").fetchone() == ("FAILED", 3)
