from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from retry_bemobi_cvm_292 import (
    CUTOFF, EXPECTED, EXPECTED_LANGUAGE, SELECT_SQL, UPDATE_SQL, eligible, fingerprint, reactivate_one,
)


def row():
    return dict(document_id=298, url="https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?Tela=ext&descTipo=IPE&CodigoInstituicao=1&numProtocolo=123456&numSequencia=123456&numVersao=1",
                delivery="2026-08-11", status="FAILED", attempts=3,
                processed_at="2026-11-29T12:32:57.712Z",
                error="value_validation:ValueError: Finansielle tabellrader kunne ikke verifiseres")


@pytest.mark.parametrize("change", [
    {"document_id": 7540}, {"status": "READY"}, {"status": "PROCESSING"},
    {"status": "PENDING"}, {"attempts": 2}, {"delivery": "2026-11-13"},
    {"processed_at": "2026-11-30T08:30:17.000Z"}, {"processed_at": None},
    {"error": "download: HTTP 526"},
])
def test_eligibility(change):
    assert eligible(row())
    assert not eligible({**row(), **change})
    assert set(EXPECTED) == {298}


def test_compare_and_set():
    original = row()
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER, code TEXT);
    INSERT INTO sources VALUES(1, 'CVM');
    CREATE TABLE source_documents(id INTEGER, source_id INTEGER, url TEXT, published_at TEXT,
      translation_status TEXT, translation_attempts INTEGER, translation_processed_at TEXT,
      translation_error TEXT, extraction_status TEXT, summary_status TEXT);
    """)
    db.execute("INSERT INTO source_documents VALUES(?,1,?,?,?,?,?,?, 'FAILED','FAILED')",
               (original["document_id"], original["url"], original["delivery"], original["status"],
                original["attempts"], original["processed_at"], original["error"]))

    def query(sql, params):
        cur = db.execute(sql, params)
        if sql == SELECT_SQL:
            return {"results": [dict(r) for r in cur.fetchall()]}
        assert sql == UPDATE_SQL
        return {"meta": {"changes": cur.rowcount}}

    item = {"document_id": 298, "fingerprint": fingerprint(original)}
    assert reactivate_one({**item, "fingerprint": "wrong"}, query) == 0
    assert reactivate_one(item, query) == 1
    assert reactivate_one(item, query) == 0
    actual = query(SELECT_SQL, (298,))["results"][0]
    assert actual["status"] == "PENDING"
    assert actual["attempts"] == 2
    assert actual["error"] is None
    assert actual["processed_at"] is None
    db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,translation_processed_at='2026-11-30T09:00:00.000Z',translation_error=?", (original["error"],))
    assert reactivate_one(item, query) == 0


def test_concurrent_error_change_prevents_reset():
    original = row()
    calls = []

    def query(sql, params):
        calls.append(sql)
        if sql == SELECT_SQL:
            return {"results": [{**original, "error": original["error"] + " changed"}]}
        raise AssertionError("Ingen skriving ved endret rad")

    assert reactivate_one({"document_id": 298, "fingerprint": fingerprint(original)}, query) == 0
    assert calls == [SELECT_SQL]




def test_exact_document_scope():
    candidate = row()
    assert eligible(candidate)
    assert EXPECTED_LANGUAGE[298] == "pt"
    assert not eligible({**candidate, "error": "value_validation:ValuePreservationError: verdikontroll feilet (2 mangler)"})
    assert not eligible({**candidate, "processed_at": "2026-11-30T09:06:37.000Z"})
    for document_id in (292, 287, 7536, 8702, 8703, 311):
        assert not eligible({**candidate, "document_id": document_id})


def test_recover_refuses_unverified_extra_directory(tmp_path):
    import json
    from retry_bemobi_cvm_292 import recover
    (tmp_path / "verified.json").write_text(json.dumps([{"document_id": 298, "fingerprint": "x"}]))
    (tmp_path / "298").mkdir()
    (tmp_path / "292").mkdir()
    with pytest.raises(ValueError, match="Uventet dokumentmappe"):
        recover(tmp_path)
