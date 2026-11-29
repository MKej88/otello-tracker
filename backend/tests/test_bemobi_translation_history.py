import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"tools"))
from backfill_bemobi_translation_history import COUNTS, BUFFER, SELECT, UPDATE, DEFER, BATCH, BUFFER_TARGET, refill_capacity


def test_refill_is_bounded_and_covers_schedule_gaps():
    from mirror_bemobi_translation_queue import MAX_DOCUMENTS
    assert BATCH <= MAX_DOCUMENTS
    assert BUFFER_TARGET == 24
    assert refill_capacity(0) == BATCH
    assert refill_capacity(12) == 12
    assert refill_capacity(19) == 5
    assert refill_capacity(24) == 0
    assert refill_capacity(30) == 0


def test_rolling_scope_and_compare_and_set():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER,code TEXT);
    INSERT INTO sources VALUES(1,'CVM'),(2,'BEMOBI_IR');
    CREATE TABLE source_documents(id INTEGER,source_id INTEGER,document_type TEXT,url TEXT,
       published_at TEXT,metadata_json TEXT,translation_status TEXT,translation_attempts INTEGER,
       extraction_status TEXT,summary_status TEXT);
    INSERT INTO source_documents VALUES
      (1,1,'CVM_IPE_METADATA','u1',date('now','-24 months'),'{"is_latest_version":true}',NULL,0,NULL,NULL),
      (2,1,'CVM_IPE_METADATA','u2',date('now','-24 months','-1 day'),'{"is_latest_version":true}',NULL,0,NULL,NULL),
      (3,1,'CVM_IPE_METADATA','u3',date('now'),'{"is_latest_version":false}',NULL,0,NULL,NULL),
      (4,1,'CVM_IPE_METADATA','u4',date('now'),'{"is_latest_version":true}','READY',1,NULL,NULL),
      (5,2,'CVM_IPE_METADATA','u5',date('now'),'{"is_latest_version":true}',NULL,0,NULL,NULL),
      (6,1,'CVM_IPE_METADATA','u6',date('now'),'{"is_latest_version":true}',NULL,0,NULL,NULL),
      (7,1,'CVM_IPE_METADATA','u7',date('now'),'invalid',NULL,0,NULL,NULL),
      (8,1,'CVM_IPE_METADATA','u8',date('now'),'{"is_latest_version":true}','FAILED',3,NULL,NULL),
      (9,1,'CVM_IPE_METADATA','u9',date('now','+1 day'),'{"is_latest_version":true}',NULL,0,NULL,NULL),
      (10,1,'CVM_IPE_METADATA','u10',date('now'),'{"is_latest_version":true}',NULL,0,NULL,NULL);
    """)
    rows = [dict(r) for r in db.execute(SELECT,(6,))]
    assert [r["document_id"] for r in rows] == [10,6,1]
    assert sum(r["candidates"] for r in db.execute(COUNTS)) == 3
    assert db.execute(BUFFER).fetchone()["staged"] == 0
    r=rows[0]
    params=(r["document_id"],r["url"],r["delivery"])
    assert db.execute(UPDATE,params).rowcount==1
    assert db.execute(UPDATE,params).rowcount==0
    assert db.execute(BUFFER).fetchone()["staged"]==1
    r=rows[1]
    params=(r["document_id"],r["url"],r["delivery"])
    assert db.execute(DEFER,params).rowcount==1
    assert [r["document_id"] for r in db.execute(SELECT,(6,))]==[1]
    assert db.execute("SELECT translation_status FROM source_documents WHERE id=6").fetchone()[0] is None
    db.close()


def test_only_document_306_gets_new_defer_policy():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER,code TEXT);
    INSERT INTO sources VALUES(1,'CVM');
    CREATE TABLE source_documents(id INTEGER,source_id INTEGER,document_type TEXT,url TEXT,
       published_at TEXT,metadata_json TEXT,translation_status TEXT,translation_attempts INTEGER,
       extraction_status TEXT,summary_status TEXT);
    """)
    import json
    metadata = json.dumps({"is_latest_version": True, "translation_backfill_policy": "padding-v1",
                           "translation_backfill_checked_at": db.execute(
                               "SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')").fetchone()[0]})
    for doc in (306,307):
        db.execute("INSERT INTO source_documents VALUES(?,1,'CVM_IPE_METADATA',?,'2026-05-15',?,NULL,0,NULL,NULL)",
                   (doc,str(doc),metadata))
    # The fixed delivery date remains inside the rolling window until May 2028.
    if db.execute("SELECT date('2026-05-15') BETWEEN date('now','-24 months') AND date('now')").fetchone()[0]:
        assert [r["document_id"] for r in db.execute(SELECT,(6,))] == [306]
        assert db.execute(DEFER,(306,"306","2026-05-15")).rowcount == 1
        assert list(db.execute(SELECT,(6,))) == []
    db.close()


def test_verified_306_prioritized_without_bypassing_capacity_scope_or_defer():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER,code TEXT);
    INSERT INTO sources VALUES(1,'CVM');
    CREATE TABLE source_documents(id INTEGER,source_id INTEGER,document_type TEXT,url TEXT,
       published_at TEXT,metadata_json TEXT,translation_status TEXT,translation_attempts INTEGER,
       extraction_status TEXT,summary_status TEXT);
    INSERT INTO source_documents VALUES
      (306,1,'CVM_IPE_METADATA','u306','2026-05-15','{"is_latest_version":true}',NULL,0,NULL,NULL),
      (9000,1,'CVM_IPE_METADATA','u9000',date('now'),'{"is_latest_version":true}',NULL,0,NULL,NULL);
    """)
    if db.execute("SELECT date('2026-05-15') BETWEEN date('now','-24 months') AND date('now')").fetchone()[0]:
        assert list(db.execute(SELECT,(0,))) == []
        assert [r["document_id"] for r in db.execute(SELECT,(1,))] == [306]
        assert db.execute(DEFER,(306,"u306","2026-05-15")).rowcount == 1
        assert [r["document_id"] for r in db.execute(SELECT,(1,))] == [9000]
        db.execute("UPDATE source_documents SET metadata_json='{\"is_latest_version\":false}' WHERE id=306")
        assert [r["document_id"] for r in db.execute(SELECT,(6,))] == [9000]
    db.close()


def test_8624_recheck_is_scoped_and_prioritized():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER,code TEXT);
    INSERT INTO sources VALUES(1,'CVM');
    CREATE TABLE source_documents(id INTEGER,source_id INTEGER,document_type TEXT,url TEXT,
       published_at TEXT,metadata_json TEXT,translation_status TEXT,translation_attempts INTEGER,
       extraction_status TEXT,summary_status TEXT);
    INSERT INTO source_documents VALUES
      (8624,1,'CVM_IPE_METADATA','u8624','2026-11-13','{"is_latest_version":true}',NULL,0,NULL,NULL),
      (8625,1,'CVM_IPE_METADATA','u8625','2026-11-13','{"is_latest_version":true}',NULL,0,NULL,NULL),
      (9000,1,'CVM_IPE_METADATA','u9000',date('now'),'{"is_latest_version":true}',NULL,0,NULL,NULL);
    UPDATE source_documents SET metadata_json=json_set(metadata_json,
       '$.translation_backfill_policy','padding-v1',
       '$.translation_backfill_checked_at',strftime('%Y-%m-%dT%H:%M:%fZ','now'))
       WHERE id IN (8624,8625);
    """)
    if db.execute("SELECT date('2026-11-13') BETWEEN date('now','-24 months') AND date('now')").fetchone()[0]:
        assert [r["document_id"] for r in db.execute(SELECT,(1,))] == [8624]
        assert db.execute(DEFER,(8624,"u8624","2026-11-13")).rowcount == 1
        assert [r["document_id"] for r in db.execute(SELECT,(6,))] == [9000]
    db.close()
