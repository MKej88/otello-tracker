from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from retry_bemobi_ir import EXPECTED, SELECT_SQL, UPDATE_SQL, eligible, verified_metrics, reactivate_one, fingerprint
from bemobi_ir_translation_intake import DOCUMENT_TYPE

def row(document_id):
    return {"document_id": document_id, "delivery": EXPECTED[document_id][0],
            "document_type": DOCUMENT_TYPE, "status": "FAILED", "attempts": 3,
            "processed_at": "2026-11-30T09:00:00.000Z",
            "url": "official", "external_id": "identity",
            "error": "value_validation:ValuePreservationError: verdikontroll feilet (2 mangler)"
            if document_id == 8702 else "translation:WorkersAIError: ai_category=binding_error; ai_code=0; ai_http=0"}

@pytest.mark.parametrize("document_id", [8702, 8703])
def test_scope_and_hash(document_id):
    original = row(document_id)
    assert eligible(original)
    assert set(EXPECTED) == {8702, 8703}
    for change in ({"document_id": 298}, {"status": "READY"}, {"attempts": 2},
                   {"processed_at": "2026-11-30T10:18:03.000Z"}, {"error": "new error"},
                   {"document_type": "CVM_IPE_METADATA"}):
        assert not eligible({**original, **change})
    _, _, digest, language, pages = EXPECTED[document_id]
    metrics = {"original": "verified_ir_snapshot_pdf", "pdf_sha256": digest, "language": language,
               "pages": pages, "chunks": 1, "values_lost_by_chunking": 0, "exceeds_limit": False}
    assert verified_metrics(document_id, metrics)
    assert not verified_metrics(document_id, {**metrics, "pdf_sha256": "changed"})
    assert not verified_metrics(document_id, {**metrics, "values_lost_by_chunking": 1})

def test_compare_and_set_requires_unchanged_row_and_snapshot():
    original = row(8702)
    identity = {"document_id": 8702, "record": {"id": "feed"}, "external_id": "identity"}
    item = {**identity, "fingerprint": fingerprint(original)}
    calls = []
    def query(sql, params):
        calls.append(sql)
        if sql == SELECT_SQL:
            return {"results": [original]}
        assert sql == UPDATE_SQL
        assert params[0] == 8702 and params[2] == "identity"
        original["status"] = "PENDING"
        return {"meta": {"changes": 1}}
    with patch("retry_bemobi_ir.ir_record", return_value=None):
        assert reactivate_one(item, query) == 0
    assert calls == [SELECT_SQL]
    with patch("retry_bemobi_ir.ir_record", return_value=identity):
        assert reactivate_one({**item, "fingerprint": "wrong"}, query) == 0
        assert reactivate_one(item, query) == 1
        assert reactivate_one(item, query) == 0
    assert calls.count(UPDATE_SQL) == 1
