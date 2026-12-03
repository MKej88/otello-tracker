from datetime import UTC, datetime
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import retry_bemobi_immutable_rows as retry

NOW = datetime(2026, 12, 2, 15, tzinfo=UTC)


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(retry, "filing_identity", lambda url: "identity" if url.startswith("https://") else None)
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE sources(id INTEGER,code TEXT);
    INSERT INTO sources VALUES(1,'CVM');
    CREATE TABLE source_documents(id INTEGER,source_id INTEGER,url TEXT,published_at TEXT,
      document_type TEXT,translation_status TEXT,translation_attempts INTEGER,
      translation_processed_at TEXT,translation_error TEXT,extraction_status TEXT,
      summary_status TEXT,metadata_json TEXT);
    """)
    for doc in (*retry.IDS, 311):
        db.execute("INSERT INTO source_documents VALUES(?,1,?, '2026-08-12','CVM_IPE_METADATA','FAILED',3,? ,?, 'FAILED','FAILED',?)",
                   (doc, f"https://example.invalid/{doc}", "2026-12-01T06:00:00.000Z",
                    "translation:ValueError: Finansielle tabellrader kunne ikke verifiseres",
                    '{"is_latest_version":1}'))

    def query(sql, params):
        cur = db.execute(sql, params)
        if sql == retry.SELECT:
            return {"results": [dict(row) for row in cur.fetchall()]}
        assert sql == retry.UPDATE
        return {"meta": {"changes": cur.rowcount}}
    return db, query


def test_retry_only_verified_unchanged_rows_once(tmp_path, monkeypatch, setup):
    db, query = setup

    def verify(row, folder, download):
        if row["document_id"] == 287:
            raise ValueError("R2 unavailable")
    monkeypatch.setattr(retry, "verify_stored_document", verify)
    assert retry.collect(tmp_path, query, None, now=NOW) == 2
    db.execute("UPDATE source_documents SET translation_error='new failure' WHERE id=7536")
    assert retry.recover(tmp_path, query, now=NOW) == 1
    assert retry.recover(tmp_path, query, now=NOW) == 0
    row = query(retry.SELECT, (292,))["results"][0]
    assert row["status"] == "PENDING" and row["attempts"] == 2
    assert row["retried"] is not None and row["error"] is None
    for doc in (287, 7536, 311):
        assert query(retry.SELECT, (doc,))["results"][0]["status"] == "FAILED"
    db.execute("UPDATE source_documents SET translation_status='FAILED', translation_attempts=3,"
               "translation_processed_at='2026-12-01T06:00:00.000Z',"
               "translation_error='verdikontroll feilet' WHERE id=292")
    assert not retry.eligible(query(retry.SELECT, (292,))["results"][0])


def test_expired_or_newer_failure_never_requeued(tmp_path, monkeypatch, setup):
    db, query = setup
    db.execute("UPDATE source_documents SET translation_processed_at='2026-12-02T07:00:00.000Z' WHERE id=292")
    db.execute("UPDATE source_documents SET metadata_json='{\"is_latest_version\":0}' WHERE id=287")
    db.execute("UPDATE source_documents SET translation_error='download error' WHERE id=7536")
    assert all(not retry.eligible(query(retry.SELECT, (doc,))["results"][0]) for doc in retry.IDS)
    monkeypatch.setattr(retry, "verify_stored_document", lambda *args: pytest.fail("unexpected download"))
    assert retry.collect(tmp_path, query, None, now=NOW) == 0
    def no_query(*args):
        pytest.fail("no database calls after expiry")
    assert retry.collect(tmp_path, no_query, None, now=retry.EXPIRES) == 0
    assert retry.recover(tmp_path, no_query, now=retry.EXPIRES) == 0


def test_failed_verification_logs_only_bounded_stage_and_preserves_state(tmp_path, monkeypatch, setup, capsys):
    import subprocess

    db, query = setup

    def verify(row, folder, download):
        doc = row["document_id"]
        if doc == 292:
            download("private-key", folder / "manifest.json")
        elif doc == 287:
            download("private-key", folder / "original.pdf")
        else:
            raise ValueError("Publiseringsdato avviker")

    def download(key, path):
        if path.name == "manifest.json":
            raise subprocess.CalledProcessError(1, ["private-token", key], stderr="private-output")
        raise subprocess.TimeoutExpired(["private-token", key], 45)

    monkeypatch.setattr(retry, "verify_stored_document", verify)
    assert retry.collect(tmp_path, query, download, now=NOW) == 0
    assert retry.recover(tmp_path, query, now=NOW) == 0
    log = capsys.readouterr().out
    assert "manifest_download_failed" in log
    assert "pdf_timeout" in log
    assert "manifest_delivery_mismatch" in log
    assert "private-" not in log
    assert all(query(retry.SELECT, (doc,))["results"][0]["status"] == "FAILED" for doc in retry.IDS)



def test_r2_child_uses_explicit_credential_without_d1_read_token():
    env = {"CLOUDFLARE_READ_TOKEN": "d1-read", "CLOUDFLARE_R2_API_TOKEN": "r2",
           "CLOUDFLARE_API_TOKEN": "other", "PATH": "/bin"}
    assert retry.r2_download_env(env) == {"CLOUDFLARE_API_TOKEN": "r2", "PATH": "/bin"}
    assert env["CLOUDFLARE_READ_TOKEN"] == "d1-read"
    assert env["CLOUDFLARE_R2_API_TOKEN"] == "r2"
    for bad in ({}, {"CLOUDFLARE_API_TOKEN": "other"}, {"CLOUDFLARE_R2_API_TOKEN": " "}):
        with pytest.raises(ValueError, match="R2-tilgang"):
            retry.r2_download_env(bad)
