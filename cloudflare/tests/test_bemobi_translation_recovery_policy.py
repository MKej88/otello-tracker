import asyncio
import json
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bemobi_document_translation import (
    DEFAULT_WORKERS_AI_MODEL, TRANSLATION_ATTEMPT_POLICY, WorkersAIProvider,
)
from bemobi_translation_recovery import requeue_one_verified_failure


class Repository:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT);
        CREATE TABLE sources(id INTEGER PRIMARY KEY,code TEXT);
        INSERT INTO sources VALUES(1,'CVM'),(2,'BEMOBI_IR');
        CREATE TABLE source_documents(id INTEGER PRIMARY KEY,source_id INTEGER,
          url TEXT,external_id TEXT,published_at TEXT,document_type TEXT,
          translation_status TEXT,translation_attempts INTEGER,
          translation_processed_at TEXT,translation_error TEXT,
          metadata_json TEXT,content_sha256 TEXT,extraction_status TEXT,summary_status TEXT,translated_pdf_key TEXT);
        """)

    def add(self, doc, *, status="FAILED", attempts=3, latest=True, processed="2026-12-03T00:00:00Z",
            policy=None, error="value_validation:ValuePreservationError: verdikontroll feilet (1 mangler)"):
        today = datetime.now(timezone.utc).date().isoformat()
        self.db.execute("INSERT INTO source_documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (doc,1,"https://example.com/filing","external"+str(doc),today,"CVM_IPE_METADATA",
             status,attempts,processed,error,json.dumps({"is_latest_version":latest, "translation_attempt_policy":policy}),None,None,None,None))

    async def all(self, query, args):
        return [dict(row) for row in self.db.execute(query,args)]

    async def first(self, query, args):
        return next(iter(await self.all(query, args)), None)

    async def run(self, query,args):
        cursor=self.db.execute(query,args)
        return SimpleNamespace(meta=SimpleNamespace(changes=cursor.rowcount))


def test_recovery_once_and_no_parallel_retry():
    async def scenario():
        repo = Repository()
        repo.add(1)
        repo.add(2)
        provider = WorkersAIProvider(None,DEFAULT_WORKERS_AI_MODEL)
        with patch("bemobi_translation_recovery.verified_source",new=AsyncMock(return_value="c"*64)):
            first = await requeue_one_verified_failure(repo,None,provider)
            assert first["status"]=="requeued"
            assert await requeue_one_verified_failure(repo,None,provider) is None
            doc=first["document_id"]
            row=repo.db.execute("SELECT * FROM source_documents WHERE id=?",(doc,)).fetchone()
            assert row["translation_status"]=="PENDING" and row["translation_attempts"]==2
            assert json.loads(row["metadata_json"])["translation_numeric_recovery_v1"]["previous_attempts"]==3
            assert json.loads(row["metadata_json"])["translation_numeric_recovery_v1"]["verified_pdf_sha256"]=="c"*64
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                            "translation_processed_at='2026-12-03T00:00:00Z',translation_error="
                            "'verdikontroll feilet (1 mangler)' WHERE id=?",(doc,))
            second=await requeue_one_verified_failure(repo,None,provider)
            assert second["document_id"]!=doc
    asyncio.run(scenario())


def test_never_reset_unverified_current_policy_or_superseded():
    async def scenario():
        repo=Repository()
        repo.add(1,latest=False)
        repo.add(2,policy=TRANSLATION_ATTEMPT_POLICY)
        repo.add(3,error="download:HTTP 404")
        repo.add(4)
        provider=WorkersAIProvider(None,DEFAULT_WORKERS_AI_MODEL)
        with patch("bemobi_translation_recovery.verified_source",new=AsyncMock(return_value=None)) as verify:
            assert await requeue_one_verified_failure(repo,None,provider)=={"status":"no_verified_candidate"}
            assert verify.await_count==1
        assert repo.db.execute("SELECT COUNT(*) FROM source_documents WHERE translation_status='FAILED'").fetchone()[0]==4
    asyncio.run(scenario())



def test_campaign_select_update_errors_report_only_safe_stage_and_category():
    async def scenario():
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        repo = Repository()
        repo.all = AsyncMock(side_effect=RuntimeError("no such column: secret_column"))
        result = await requeue_one_verified_failure(repo, None, provider)
        assert result == {"status":"unavailable","stage":"select","error_kind":"missing_column"}
        repo = Repository()
        repo.add(1)
        repo.run = AsyncMock(side_effect=RuntimeError("not authorized: private SQL"))
        with patch("bemobi_translation_recovery.verified_source",new=AsyncMock(return_value="c"*64)):
            result = await requeue_one_verified_failure(repo,None,provider)
        assert result == {"status":"unavailable","stage":"update","error_kind":"not_authorized"}
        assert repo.db.execute("SELECT translation_status FROM source_documents").fetchone()[0]=="FAILED"
    asyncio.run(scenario())


def test_recovery_sql_respects_d1_pattern_byte_limit_and_full_interruption_message():
    import re
    from bemobi_translation_recovery import GUARD, SELECT_SQL, UPDATE_SQL
    for sql in (GUARD, SELECT_SQL, UPDATE_SQL):
        for pattern in re.findall(r"\b(?:LIKE|GLOB)\s+'([^']*)'", sql, re.IGNORECASE):
            assert len(pattern.encode("utf-8")) <= 50, pattern

    async def scenario():
        repo = Repository()
        error = "Maksimalt antall behandlingsforsøk etter avbrutt kjøring"
        repo.add(296, attempts=4, error=error)
        repo.add(297, attempts=4, error="avbrutt kjøring")
        repo.add(298, attempts=4, error="Maksimalt antall behandlingsforsøk etter annen kjøring")
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        rows = await repo.all(SELECT_SQL, (TRANSLATION_ATTEMPT_POLICY,))
        assert [row["id"] for row in rows] == [296]
        with patch("bemobi_translation_recovery.verified_source",new=AsyncMock(return_value="c"*64)):
            assert await requeue_one_verified_failure(repo,None,provider)=={
                "status":"requeued","document_id":296}
        row = repo.db.execute("SELECT * FROM source_documents WHERE id=296").fetchone()
        assert row["translation_status"]=="PENDING"
        assert json.loads(row["metadata_json"])["translation_numeric_recovery_v1"]["previous_attempts"]==4
        assert repo.db.execute("SELECT COUNT(*) FROM source_documents WHERE translation_status='FAILED'").fetchone()[0]==2
    asyncio.run(scenario())


def test_cvm_metadata_digest_is_not_pdf_digest_but_other_scopes_remain_strict():
    import hashlib
    from bemobi_translation_recovery import verified_pdf_hash
    raw = b"verified PDF content"
    digest = hashlib.sha256(raw).hexdigest()
    row = {"source_code":"CVM","url":"https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&Tela=ext&descTipo=IPE&numProtocolo=12&numSequencia=34&numVersao=2",
           "content_sha256":"a"*64,"metadata_json":json.dumps({"hash_scope":"CVM_IPE_METADATA_ROW"})}
    assert verified_pdf_hash(row,raw)
    assert not verified_pdf_hash({**row,"source_code":"BEMOBI_IR"},raw)
    assert not verified_pdf_hash({**row,"metadata_json":"{}"},raw)
    assert not verified_pdf_hash({**row,"translated_pdf_key":"translated/bemobi/"+"b"*64+"/bemobi-norsk.pdf"},raw)
    assert verified_pdf_hash({**row,"translated_pdf_key":f"translated/bemobi/{digest}/bemobi-norsk.pdf"},raw)
    assert not verified_pdf_hash({**row,"url":"https://example.com/unverified"},raw)


def test_prior_occurrence_failure_eligible_only_once_under_new_policy():
    from bemobi_translation_recovery import SELECT_SQL
    async def scenario():
        repo=Repository()
        error="value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        repo.add(230,policy="numeric-recovery-v1",error=error)
        repo.add(231,policy=TRANSLATION_ATTEMPT_POLICY,error=error)
        rows=await repo.all(SELECT_SQL,(TRANSLATION_ATTEMPT_POLICY,))
        assert [r["id"] for r in rows]==[230]
    asyncio.run(scenario())


def test_ready_repair_cas_is_bounded_and_excludes_unverified_source_ids():
    from bemobi_translation_recovery import requeue_one_verified_ready
    async def scenario():
        repo = Repository()
        for doc in (7538,7537,5282,1475,292,999):
            repo.add(doc, status="READY", attempts=1, error=None)
            repo.db.execute("UPDATE source_documents SET summary_status='READY', translated_pdf_key=? WHERE id=?",
                            ("translated/bemobi/"+"c"*64+"/bemobi-norsk.pdf",doc))
        provider = WorkersAIProvider(None,DEFAULT_WORKERS_AI_MODEL)
        async def verify(_bucket, row):
            return "c"*64 if row["id"] in (7538,7537,5282) else None
        with patch("bemobi_translation_recovery.verified_ready_discrepancy",new=AsyncMock(side_effect=verify)):
            first=await requeue_one_verified_ready(repo,None,provider)
            assert first=={"status":"requeued","document_id":7538,"kind":"ready_repair"}
            assert await requeue_one_verified_ready(repo,None,provider) is None
            row=repo.db.execute("SELECT * FROM source_documents WHERE id=7538").fetchone()
            assert row["translation_status"]=="PENDING" and row["translation_attempts"]==2
            assert json.loads(row["metadata_json"])["translation_ready_repair_v1"]["previous_attempts"]==1
            repo.db.execute("UPDATE source_documents SET translation_status='READY',summary_status='READY',"
                            "translation_processed_at='2026-12-05T00:00:00Z' WHERE id=7538")
            assert (await requeue_one_verified_ready(repo,None,provider))["document_id"]==7537
        assert repo.db.execute("SELECT COUNT(*) FROM source_documents WHERE id IN (1475,292,999) AND translation_status='READY'").fetchone()[0]==3
    asyncio.run(scenario())


def test_ready_repair_rechecks_actual_pdf_extras_and_exact_digest():
    import hashlib
    from bemobi_translation_recovery import verified_ready_discrepancy
    from bemobi_document_translation import render_norwegian_pdf
    async def scenario():
        raw=b"verified original"
        digest=hashlib.sha256(raw).hexdigest()
        date="2026-12-05"
        source="A companhia informa aos acionistas. "*4+"Receita 100 100 200"
        row={"source_code":"CVM","url":"https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&Tela=ext&descTipo=IPE&numProtocolo=12&numSequencia=34&numVersao=2",
             "published_at":date,"content_sha256":digest,
             "translated_pdf_key":f"translated/bemobi/{digest}/bemobi-norsk.pdf"}
        with patch("bemobi_translation_recovery.read_translation_mirror",new=AsyncMock(return_value=raw)), patch("bemobi_translation_recovery.extract_pdf_text",return_value=source), patch("bemobi_cvm_mirror._read",new=AsyncMock()) as read:
            read.return_value=render_norwegian_pdf("Rapport",date,"Inntekter 100 100 100 200")
            assert await verified_ready_discrepancy(None,row)==digest
            read.return_value=render_norwegian_pdf("Rapport",date,"Inntekter 100 100 200")
            assert await verified_ready_discrepancy(None,row) is None
            read.return_value=render_norwegian_pdf("Rapport",date,"Inntekter 100 200")
            assert await verified_ready_discrepancy(None,row) is None
            read.return_value=b"not PDF"
            assert await verified_ready_discrepancy(None,row) is None
            assert await verified_ready_discrepancy(None,{**row,"translated_pdf_key":"different"}) is None
    asyncio.run(scenario())


def test_transport_variant_requires_exact_source_bound_old_checkpoint():
    import hashlib
    from bemobi_translation_recovery import verified_ready_discrepancy
    from bemobi_document_translation import render_norwegian_pdf, _checkpoint_identity, _checkpoint_key
    async def scenario():
        raw=b"verified current mirror"
        digest=hashlib.sha256(raw).hexdigest()
        old="a"*64
        date="2026-12-05"
        source="A companhia informa aos acionistas. "*4+"Receita 100 200"
        translated="Inntekter 100 100 200"
        row={"id":1475,"source_code":"CVM",
             "url":"https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&Tela=ext&descTipo=IPE&numProtocolo=12&numSequencia=34&numVersao=2",
             "published_at":date,"content_sha256":old,
             "translated_pdf_key":f"translated/bemobi/{old}/bemobi-norsk.pdf"}
        identity=_checkpoint_identity(old,source,DEFAULT_WORKERS_AI_MODEL)
        record={"identity":identity,"translation":translated,
                "translation_sha256":hashlib.sha256(translated.encode()).hexdigest()}
        pdf=render_norwegian_pdf("Rapport",date,translated)
        async def read(_bucket,key,_maximum):
            if key==row["translated_pdf_key"]:
                return pdf
            assert key==_checkpoint_key(identity)
            return json.dumps(record).encode()
        with patch("bemobi_translation_recovery.read_translation_mirror",new=AsyncMock(return_value=raw)), patch("bemobi_translation_recovery.extract_pdf_text",return_value=source), patch("bemobi_cvm_mirror._read",new=AsyncMock(side_effect=read)):
            assert await verified_ready_discrepancy(None,row)==digest
            assert await verified_ready_discrepancy(None,{**row,"id":999}) is None
            record["translation_sha256"]="b"*64
            assert await verified_ready_discrepancy(None,row) is None
            record["translation_sha256"]=hashlib.sha256(translated.encode()).hexdigest()
            record["identity"]={**identity,"source_text_sha256":"b"*64}
            assert await verified_ready_discrepancy(None,row) is None
    asyncio.run(scenario())


def test_unicode_292_retry_exact_incident_once_and_busy_guard():
    from bemobi_translation_recovery import requeue_unicode_292
    async def scenario():
        repo = Repository()
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        for doc in (292, 1475):
            repo.add(doc, policy="numeric-recovery-v2", error=error,
                     processed="2026-12-06T13:31:58.353Z")
            repo.db.execute("UPDATE source_documents SET published_at='2026-08-12' WHERE id=?", (doc,))
        repo.add(297, status="PENDING", attempts=2)
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 6, tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.unicode_292_source_digest", new=AsyncMock(return_value="c"*64)) as verify:
            assert await requeue_unicode_292(repo, None, provider, now=now) is None
            assert verify.await_count == 0
            repo.db.execute("UPDATE source_documents SET translation_status='READY' WHERE id=297")
            assert await requeue_unicode_292(repo, None, provider, now=now) == {
                "status": "requeued", "document_id": 292, "kind": "unicode_retry_1181"}
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=292").fetchone()
            assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
            marker = json.loads(row["metadata_json"])["translation_unicode_retry_1181"]
            assert marker["verified_pdf_sha256"] == "c"*64
            assert marker["previous_processed_at"] == "2026-12-06T13:31:58.353Z"
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                            "translation_processed_at='2026-12-06T13:31:58.353Z',translation_error=? WHERE id=292", (error,))
            assert await requeue_unicode_292(repo, None, provider, now=now) is None
            assert verify.await_count == 1
            assert repo.db.execute("SELECT translation_attempts FROM source_documents WHERE id=1475").fetchone()[0] == 3
    asyncio.run(scenario())


def test_unicode_292_retry_rejects_changed_failure_or_unverified_original():
    from bemobi_translation_recovery import requeue_unicode_292
    async def scenario():
        repo = Repository()
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        repo.add(292, policy="numeric-recovery-v2", error=error, processed="2026-12-06T13:31:58.353Z")
        repo.db.execute("UPDATE source_documents SET published_at='2026-08-12' WHERE id=292")
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 6, tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.unicode_292_source_digest", new=AsyncMock(return_value=None)) as verify:
            assert await requeue_unicode_292(repo, None, provider, now=now) is None
            assert verify.await_count == 1
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-06T13:31:59.000Z' WHERE id=292")
            assert await requeue_unicode_292(repo, None, provider, now=now) is None
            assert verify.await_count == 1
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=292").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_unicode_292_source_gate_checks_real_value_boundaries_and_roundtrips():
    import hashlib
    from bemobi_translation_recovery import unicode_292_source_digest
    from bemobi_document_translation import _ordered_normalized_values

    # Synthetic eight-chunk source with the observed length and digit shape.
    pieces = ["123 receita " + ("texto " * 580) + " 456" for _ in range(8)]
    for i in (1, 5):
        pieces[i] = pieces[i].replace("receita", "receita²²²²²", 1)
    missing = 28064 - len("\n\n".join(pieces))
    assert 0 <= missing < 500
    pieces[0] = pieces[0].replace("receita", "receita" + "a" * missing, 1)
    source = "\n\n".join(pieces)
    chunks = [(f"chunk-{i:04d}", piece) for i, piece in enumerate(pieces, 1)]
    assert len(source) == 28064
    assert all(len(piece) <= 4000 for piece in pieces)
    assert _ordered_normalized_values(source) != _ordered_normalized_values(r"\n\n".join(pieces))
    raw = b"manifest-verified fixture"
    url = "https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&Tela=ext&descTipo=IPE&numProtocolo=12&numSequencia=34&numVersao=2"
    async def scenario():
        with patch("bemobi_translation_recovery.read_translation_mirror", new=AsyncMock(return_value=raw)), \
             patch("bemobi_translation_recovery.extract_pdf_text", return_value=source), \
             patch("bemobi_translation_recovery.stable_chunks", return_value=chunks):
            assert await unicode_292_source_digest(None, {"url":url}) == hashlib.sha256(raw).hexdigest()
        with patch("bemobi_translation_recovery.read_translation_mirror", new=AsyncMock(return_value=raw)), \
             patch("bemobi_translation_recovery.extract_pdf_text", return_value=source), \
             patch("bemobi_translation_recovery.stable_chunks", return_value=chunks[:-1]):
            assert await unicode_292_source_digest(None, {"url":url}) is None
    asyncio.run(scenario())


def test_numeric_1207_retry_exact_rows_once_and_source_required():
    from bemobi_translation_recovery import requeue_numeric_1207, NUMERIC_1207_SELECT
    async def scenario():
        repo = Repository()
        unknown = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        missing = "value_validation:ValuePreservationError: verdikontroll feilet (8 mangler)"
        for doc, date, processed, error in (
            (1475, "2026-08-27", "2026-12-06T13:03:18.139Z", unknown),
            (7537, "2026-11-13", "2026-12-06T10:04:26.468Z", unknown),
            (7536, "2026-11-12", "2026-12-07T05:33:10.896Z", missing),
            (999, "2026-11-12", "2026-12-07T05:33:10.896Z", missing),
        ):
            repo.add(doc, policy="numeric-recovery-v2", processed=processed, error=error)
            repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", (date, doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        assert [r["id"] for r in await repo.all(NUMERIC_1207_SELECT, ())] == [7536, 7537, 1475]
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value=None)):
            assert await requeue_numeric_1207(repo, None, provider, now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="c"*64)) as verify:
            assert await requeue_numeric_1207(repo, None, provider, now=datetime(2026, 12, 23, tzinfo=timezone.utc)) is None
            assert verify.await_count == 0
            first = await requeue_numeric_1207(repo, None, provider, now=now)
            assert first == {"status": "requeued", "document_id": 7536, "kind": "numeric_retry_1207"}
            assert await requeue_numeric_1207(repo, None, provider, now=now) is None
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=7536").fetchone()
            assert row["translation_attempts"] == 2 and row["translation_status"] == "PENDING"
            assert json.loads(row["metadata_json"])["translation_numeric_retry_1207"]["verified_pdf_sha256"] == "c"*64
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                            "translation_processed_at='2026-12-07T05:33:10.896Z',translation_error=? WHERE id=7536", (missing,))
            assert (await requeue_numeric_1207(repo, None, provider, now=now))["document_id"] == 7537
            repo.db.execute("UPDATE source_documents SET translation_status='READY' WHERE id=7537")
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-06T13:03:19.000Z' WHERE id=1475")
            assert await requeue_numeric_1207(repo, None, provider, now=now) is None
        assert repo.db.execute("SELECT translation_attempts FROM source_documents WHERE id=999").fetchone()[0] == 3
    asyncio.run(scenario())


def test_numeric_1207_compare_and_set_rejects_concurrent_change():
    from bemobi_translation_recovery import requeue_numeric_1207
    async def scenario():
        repo = Repository()
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        repo.add(1475, policy="numeric-recovery-v2", processed="2026-12-06T13:03:18.139Z", error=error)
        repo.db.execute("UPDATE source_documents SET published_at='2026-08-27' WHERE id=1475")
        async def verify(*_):
            repo.db.execute("UPDATE source_documents SET translation_status='READY' WHERE id=1475")
            return "c"*64
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(side_effect=verify)):
            assert await requeue_numeric_1207(repo, None, provider, now=datetime(2026,12,9,tzinfo=timezone.utc)) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=1475").fetchone()[0] == "READY"
    asyncio.run(scenario())



def test_hash_1475_retry_requires_verified_newer_digest_and_exact_failure():
    from bemobi_translation_recovery import requeue_hash_1475
    async def scenario():
        repo = Repository()
        error = "deduplication:ValueError: PDF avviker fra verifisert kampanjekilde"
        for doc in (1475, 999):
            repo.add(doc, policy="numeric-recovery-v2", processed="2026-12-09T20:31:55.329Z", error=error)
            repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", ("2026-08-27", doc))
            row = repo.db.execute("SELECT metadata_json FROM source_documents WHERE id=?", (doc,)).fetchone()
            metadata = json.loads(row[0])
            metadata.update({
                "translation_ready_repair_v1": {"verified_pdf_sha256": "a"*64, "queued_at": "2026-12-06T12:00:00.000Z"},
                "translation_numeric_retry_1207": {"verified_pdf_sha256": "b"*64, "queued_at": "2026-12-09T12:00:00.000Z"},
            })
            repo.db.execute("UPDATE source_documents SET metadata_json=? WHERE id=?", (json.dumps(metadata), doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,11,tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="a"*64)):
            assert await requeue_hash_1475(repo, None, provider, now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="b"*64)):
            assert await requeue_hash_1475(repo, None, provider, now=datetime(2026,12,23,tzinfo=timezone.utc)) is None
            assert (await requeue_hash_1475(repo, None, provider, now=now))["document_id"] == 1475
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=1475").fetchone()
            assert row["translation_attempts"] == 2 and row["translation_status"] == "PENDING"
            assert json.loads(row["metadata_json"])["translation_hash_retry_1475"]["verified_pdf_sha256"] == "b"*64
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,translation_processed_at='2026-12-09T20:31:55.329Z',translation_error=? WHERE id=1475", (error,))
            assert await requeue_hash_1475(repo, None, provider, now=now) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=999").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_batch_1475_retry_requires_exact_failure_and_verified_digest():
    from bemobi_translation_recovery import requeue_batch_1475
    async def scenario():
        repo = Repository()
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        for doc in (1475, 999):
            repo.add(doc, policy="numeric-recovery-v2", processed="2026-12-11T13:34:44.893Z", error=error)
            repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", ("2026-08-27", doc))
            row = repo.db.execute("SELECT metadata_json FROM source_documents WHERE id=?", (doc,)).fetchone()
            metadata = json.loads(row[0])
            metadata.update({
                "translation_numeric_retry_1207": {"verified_pdf_sha256": "b"*64, "queued_at": "2026-12-09T12:00:00.000Z"},
                "translation_hash_retry_1475": {"verified_pdf_sha256": "c"*64, "queued_at": "2026-12-11T12:00:00.000Z"},
            })
            repo.db.execute("UPDATE source_documents SET metadata_json=? WHERE id=?", (json.dumps(metadata), doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,12,tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="b"*64)):
            assert await requeue_batch_1475(repo, None, provider, now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="c"*64)):
            assert await requeue_batch_1475(repo, None, provider, now=datetime(2026,12,23,tzinfo=timezone.utc)) is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-11T13:34:45.000Z' WHERE id=1475")
            assert await requeue_batch_1475(repo, None, provider, now=now) is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-11T13:34:44.893Z' WHERE id=1475")
            repo.add(888, status="PROCESSING")
            assert await requeue_batch_1475(repo, None, provider, now=now) is None
            repo.db.execute("DELETE FROM source_documents WHERE id=888")
            assert (await requeue_batch_1475(repo, None, provider, now=now))["document_id"] == 1475
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=1475").fetchone()
            assert row["translation_attempts"] == 2 and row["translation_status"] == "PENDING"
            assert json.loads(row["metadata_json"])["translation_batch_retry_1475"]["verified_pdf_sha256"] == "c"*64
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,translation_processed_at='2026-12-11T13:34:44.893Z',translation_error=? WHERE id=1475", (error,))
            assert await requeue_batch_1475(repo, None, provider, now=now) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=999").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_edge_1475_retry_requires_exact_failure_and_verified_digest():
    from bemobi_translation_recovery import requeue_edge_1475
    async def scenario():
        repo = Repository()
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        for doc in (1475, 999):
            repo.add(doc, policy="numeric-recovery-v2", processed="2026-12-12T08:01:25.064Z", error=error)
            repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", ("2026-08-27", doc))
            row = repo.db.execute("SELECT metadata_json FROM source_documents WHERE id=?", (doc,)).fetchone()
            metadata = json.loads(row[0])
            metadata.update({
                "translation_numeric_retry_1207": {"verified_pdf_sha256": "b"*64, "queued_at": "2026-12-09T12:00:00.000Z"},
                "translation_hash_retry_1475": {"verified_pdf_sha256": "c"*64, "queued_at": "2026-12-11T12:00:00.000Z"},
                "translation_batch_retry_1475": {"verified_pdf_sha256": "d"*64, "queued_at": "2026-12-12T08:00:00.000Z"},
            })
            repo.db.execute("UPDATE source_documents SET metadata_json=? WHERE id=?", (json.dumps(metadata), doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,12,tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="b"*64)):
            assert await requeue_edge_1475(repo, None, provider, now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="d"*64)):
            assert await requeue_edge_1475(repo, None, provider, now=datetime(2026,12,23,tzinfo=timezone.utc)) is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-12T08:01:26.000Z' WHERE id=1475")
            assert await requeue_edge_1475(repo, None, provider, now=now) is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-12T08:01:25.064Z' WHERE id=1475")
            repo.add(888, status="PROCESSING")
            assert await requeue_edge_1475(repo, None, provider, now=now) is None
            repo.db.execute("DELETE FROM source_documents WHERE id=888")
            assert (await requeue_edge_1475(repo, None, provider, now=now))["document_id"] == 1475
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=1475").fetchone()
            assert row["translation_attempts"] == 2 and row["translation_status"] == "PENDING"
            assert json.loads(row["metadata_json"])["translation_edge_retry_1475"]["verified_pdf_sha256"] == "d"*64
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,translation_processed_at='2026-12-12T08:01:25.064Z',translation_error=? WHERE id=1475", (error,))
            assert await requeue_edge_1475(repo, None, provider, now=now) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=999").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_format_1475_retry_requires_exact_failure_and_verified_digest():
    from bemobi_translation_recovery import requeue_format_1475
    async def scenario():
        repo = Repository()
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        for doc in (1475, 999):
            repo.add(doc, policy="numeric-recovery-v2", processed="2026-12-12T14:32:31.431Z", error=error)
            repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", ("2026-08-27", doc))
            row = repo.db.execute("SELECT metadata_json FROM source_documents WHERE id=?", (doc,)).fetchone()
            metadata = json.loads(row[0])
            metadata.update({
                "translation_numeric_retry_1207": {"verified_pdf_sha256": "b"*64, "queued_at": "2026-12-09T12:00:00.000Z"},
                "translation_hash_retry_1475": {"verified_pdf_sha256": "c"*64, "queued_at": "2026-12-11T12:00:00.000Z"},
                "translation_batch_retry_1475": {"verified_pdf_sha256": "c"*64, "queued_at": "2026-12-12T08:00:00.000Z"},
                "translation_edge_retry_1475": {"verified_pdf_sha256": "d"*64, "queued_at": "2026-12-12T14:30:00.000Z"},
            })
            repo.db.execute("UPDATE source_documents SET metadata_json=? WHERE id=?", (json.dumps(metadata), doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,12,tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="b"*64)):
            assert await requeue_format_1475(repo, None, provider, now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="d"*64)):
            assert await requeue_format_1475(repo, None, provider, now=now) is None
            repo.db.execute("INSERT INTO runtime_state VALUES(?,?,NULL)", ("bemobi_1475_edge_probe_punctuation_v2", json.dumps({"status":"rejected","calls":10})))
            assert await requeue_format_1475(repo, None, provider, now=now) is None
            repo.db.execute("UPDATE runtime_state SET value=?", (json.dumps({"status":"accepted","calls":25}),))
            assert await requeue_format_1475(repo, None, provider, now=now) is None
            repo.db.execute("UPDATE runtime_state SET value=?", (json.dumps({"status":"accepted","calls":10}),))
            assert await requeue_format_1475(repo, None, provider, now=datetime(2026,12,23,tzinfo=timezone.utc)) is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-12T14:32:32.000Z' WHERE id=1475")
            assert await requeue_format_1475(repo, None, provider, now=now) is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-12T14:32:31.431Z' WHERE id=1475")
            repo.add(888, status="PROCESSING")
            assert await requeue_format_1475(repo, None, provider, now=now) is None
            repo.db.execute("DELETE FROM source_documents WHERE id=888")
            assert (await requeue_format_1475(repo, None, provider, now=now))["document_id"] == 1475
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=1475").fetchone()
            assert row["translation_attempts"] == 2 and row["translation_status"] == "PENDING"
            assert json.loads(row["metadata_json"])["translation_format_retry_1475"]["verified_pdf_sha256"] == "d"*64
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,translation_processed_at='2026-12-12T14:32:31.431Z',translation_error=? WHERE id=1475", (error,))
            assert await requeue_format_1475(repo, None, provider, now=now) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=999").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_text_only_campaign_requeues_exact_eleven_once_in_order():
    from bemobi_translation_recovery import TEXT_ONLY_CASES, TEXT_ONLY_SELECT, requeue_text_only_failure

    async def scenario():
        repo = Repository()
        errors = {
            "numeric": "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres",
            "missing1": "value_validation:ValuePreservationError: verdikontroll feilet (1 mangler)",
            "missing2": "value_validation:ValuePreservationError: verdikontroll feilet (2 mangler)",
            "interrupted": "Maksimalt antall behandlingsforsøk etter avbrutt kjøring",
        }
        for doc, delivery, processed, attempts, kind in TEXT_ONLY_CASES:
            repo.add(doc, policy=TRANSLATION_ATTEMPT_POLICY, processed=processed,
                     attempts=attempts, error=errors[kind])
            repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", (delivery, doc))
        row = repo.db.execute("SELECT metadata_json FROM source_documents WHERE id=1475").fetchone()
        metadata = json.loads(row[0])
        metadata["translation_format_retry_1475"] = {
            "verified_pdf_sha256": "c"*64, "queued_at": "2026-12-12T20:00:43.000Z"}
        repo.db.execute("UPDATE source_documents SET metadata_json=? WHERE id=1475", (json.dumps(metadata),))
        repo.add(999, policy=TRANSLATION_ATTEMPT_POLICY)
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,13,tzinfo=timezone.utc)
        assert len(await repo.all(TEXT_ONLY_SELECT, ())) == 11
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="c"*64)):
            assert await requeue_text_only_failure(repo, None, provider,
                now=datetime(2026,12,23,tzinfo=timezone.utc)) is None
            repo.add(888, status="PROCESSING")
            assert await requeue_text_only_failure(repo, None, provider, now=now) is None
            repo.db.execute("DELETE FROM source_documents WHERE id=888")
            for doc, delivery, processed, attempts, kind in TEXT_ONLY_CASES:
                result = await requeue_text_only_failure(repo, None, provider, now=now)
                assert result == {"status": "requeued", "document_id": doc, "kind": "text_only_retry_1245"}
                row = repo.db.execute("SELECT * FROM source_documents WHERE id=?", (doc,)).fetchone()
                assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
                metadata = json.loads(row["metadata_json"])
                marker = metadata["translation_text_only_retry_1245"]
                assert marker["previous_attempts"] == attempts
                assert marker["previous_processed_at"] == processed
                assert marker["verified_pdf_sha256"] == "c"*64
                assert await requeue_text_only_failure(repo, None, provider, now=now) is None
                # Selv samme feil på nytt skal ikke gi et nytt kampanjeforsøk.
                repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=?,"
                                "translation_processed_at=?,translation_error=? WHERE id=?",
                                (attempts, processed, errors[kind], doc))
            assert await requeue_text_only_failure(repo, None, provider, now=now) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=999").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_text_only_campaign_rejects_changed_failure_and_unverified_hash():
    from bemobi_translation_recovery import TEXT_ONLY_CASES, requeue_text_only_failure

    async def scenario():
        repo = Repository()
        doc, delivery, processed, attempts, kind = TEXT_ONLY_CASES[0]
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        repo.add(doc, policy=TRANSLATION_ATTEMPT_POLICY, processed=processed, error=error)
        repo.db.execute("UPDATE source_documents SET published_at=? WHERE id=?", (delivery, doc))
        row = repo.db.execute("SELECT metadata_json FROM source_documents WHERE id=?", (doc,)).fetchone()
        metadata = json.loads(row[0])
        metadata["translation_format_retry_1475"] = {"verified_pdf_sha256": "c"*64,
                                                     "queued_at": "2026-12-12T20:00:43.000Z"}
        repo.db.execute("UPDATE source_documents SET metadata_json=? WHERE id=?", (json.dumps(metadata), doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,13,tzinfo=timezone.utc)
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="d"*64)):
            assert await requeue_text_only_failure(repo, None, provider, now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="c"*64)) as verify:
            repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-13T00:00:00.000Z' WHERE id=?", (doc,))
            assert await requeue_text_only_failure(repo, None, provider, now=now) is None
            verify.assert_not_awaited()
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=?", (doc,)).fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_format_1612_campaign_exact_snapshot_hash_and_one_attempt():
    from bemobi_translation_recovery import FORMAT_1612_CASES, FORMAT_1612_SELECT, requeue_format_1612_failure
    from bemobi_document_translation import recovery_source_digest

    async def scenario():
        repo = Repository()
        errors = {
            "numeric": "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres",
            "interrupted": "claim:ValueError: Maksimalt antall behandlingsforsøk etter avbrutt kjøring",
        }
        prior = {"verified_pdf_sha256": "c"*64, "queued_at": "2026-12-13T08:00:00.000Z"}
        for doc, delivery, processed, attempts, kind in FORMAT_1612_CASES:
            repo.add(doc, policy=TRANSLATION_ATTEMPT_POLICY, processed=processed,
                     attempts=attempts, error=errors[kind])
            metadata = {"is_latest_version": True, "translation_attempt_policy": TRANSLATION_ATTEMPT_POLICY,
                        "translation_text_only_retry_1245": prior}
            repo.db.execute("UPDATE source_documents SET published_at=?,metadata_json=? WHERE id=?",
                            (delivery, json.dumps(metadata), doc))
        repo.add(999, policy=TRANSLATION_ATTEMPT_POLICY)
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,16,tzinfo=timezone.utc)
        assert [row["id"] for row in await repo.all(FORMAT_1612_SELECT, ())] == [250,251,252,253,296]
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="d"*64)):
            assert await requeue_format_1612_failure(repo,None,provider,now=now) is None
        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="c"*64)):
            assert await requeue_format_1612_failure(repo,None,provider,
                now=datetime(2026,12,30,tzinfo=timezone.utc)) is None
            repo.add(888,status="PROCESSING")
            assert await requeue_format_1612_failure(repo,None,provider,now=now) is None
            repo.db.execute("DELETE FROM source_documents WHERE id=888")
            for doc, delivery, processed, attempts, kind in FORMAT_1612_CASES:
                result = await requeue_format_1612_failure(repo,None,provider,now=now)
                assert result == {"status":"requeued","document_id":doc,"kind":"format_retry_1612"}
                row = repo.db.execute("SELECT * FROM source_documents WHERE id=?",(doc,)).fetchone()
                assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
                metadata = json.loads(row["metadata_json"])
                marker = metadata["translation_format_retry_1612"]
                assert marker["previous_attempts"] == attempts
                assert marker["previous_processed_at"] == processed
                assert marker["verified_pdf_sha256"] == "c"*64
                # The DB clock may differ from the injected campaign clock in CI.
                marker["queued_at"] = "2026-12-16T06:00:00.000Z"
                assert recovery_source_digest(metadata) == ("translation_format_retry_1612","c"*64)
                assert await requeue_format_1612_failure(repo,None,provider,now=now) is None
                repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=?,"
                                "translation_processed_at=?,translation_error=? WHERE id=?",
                                (attempts,processed,errors[kind],doc))
            assert await requeue_format_1612_failure(repo,None,provider,now=now) is None
        assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=999").fetchone()[0] == "FAILED"
    asyncio.run(scenario())


def test_interrupted_1612_campaign_checkpoints_after_one_new_part():
    from bemobi_document_translation import _translate_document_parts
    async def scenario():
        chunks = [("chunk-0001","primeiro"),("chunk-0002","segundo")]
        for doc in (250, 253, 296):
            trace = {"document_id":doc,"recovery_source_marker":"translation_format_retry_1612"}
            with patch("bemobi_document_translation._read_translation_checkpoint", new=AsyncMock(return_value=None)), \
                 patch("bemobi_document_translation.translate_text_only_chunk", new=AsyncMock(return_value="norsk")) as translate, \
                 patch("bemobi_document_translation._write_translation_checkpoint", new=AsyncMock()) as save:
                assert await _translate_document_parts(None,{},chunks,None,trace) is None
                assert translate.await_count == save.await_count == 1
                assert trace["parts_saved"] == 1
        trace = {"document_id":251,"recovery_source_marker":"translation_format_retry_1612"}
        with patch("bemobi_document_translation._read_translation_checkpoint", new=AsyncMock(return_value=None)), \
             patch("bemobi_document_translation.translate_text_only_chunk", new=AsyncMock(return_value="norsk")), \
             patch("bemobi_document_translation._write_translation_checkpoint", new=AsyncMock()):
            assert await _translate_document_parts(None,{},chunks,None,trace) == "norsk\n\nnorsk"
    asyncio.run(scenario())


def test_resume_only_exact_stale_claim_with_matching_source_and_durable_progress():
    import hashlib
    from bemobi_document_translation import _checkpoint_identity, _part_identity, run_translation_queue
    from bemobi_translation_recovery import resume_interrupted_250

    async def scenario():
        repo = Repository()
        stamp = "2026-12-16T15:32:57.263Z"
        repo.add(250, status="PROCESSING", processed=stamp, error=None)
        raw = b"verified mirror"
        digest = hashlib.sha256(raw).hexdigest()
        chunks = [(f"chunk-{n:04d}", f"parte {n}") for n in range(1, 67)]
        text = "\n\n".join(chunk for _, chunk in chunks)
        meta = {"is_latest_version": True, "translation_attempt_policy": TRANSLATION_ATTEMPT_POLICY,
                "translation_format_retry_1612": {"verified_pdf_sha256": digest,
                    "previous_processed_at": "2026-12-13T18:31:12.546Z",
                    "queued_at": "2026-12-16T15:32:57.200Z"}}
        repo.db.execute("""UPDATE source_documents SET published_at='2025-03-20',metadata_json=?,
            url='https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1&descTipo=IPE&numProtocolo=1&numSequencia=2&numVersao=1'""",
            (json.dumps(meta),))
        # Fix the D1 clock independently of the worker, including the SQL CAS.
        cutoff = ["2026-12-16T15:32:57.263Z"]
        repo.db.create_function("strftime", -1, lambda *a: cutoff[0] if "-6 hours" in a else "2026-12-16T22:00:00.000Z")
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 16, 22, tzinfo=timezone.utc)

        async def resume(at=now):
            return await resume_interrupted_250(repo, None, provider, now=at)

        with patch("bemobi_translation_recovery.read_translation_mirror", new=AsyncMock(return_value=raw)) as read, \
             patch("bemobi_translation_recovery.extract_pdf_text", return_value=text), \
             patch("bemobi_translation_recovery.stable_chunks", return_value=chunks), \
             patch("bemobi_translation_recovery._read_translation_checkpoint", new=AsyncMock(return_value=None)) as saved:
            assert await resume() is None
            cutoff[0] = "2026-12-16T16:00:00.000Z"
            assert await resume(now.replace(hour=21)) is None
            assert await resume(now.replace(day=30)) is None
            read.assert_not_awaited()
            read.return_value = b"changed"
            assert await resume() is None
            saved.assert_not_awaited()
            read.return_value = raw
            assert await resume() is None
            identity = _checkpoint_identity(digest, text, provider.model)
            saved.assert_awaited_once_with(None, _part_identity(identity, *chunks[18]), "parte 19")

            async def concurrent_change(*args):
                repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-16T15:33:00.000Z'")
                return "del 19"

            saved.side_effect = concurrent_change
            assert await resume() is None
            assert await resume() is None
            saved.side_effect = None
            saved.return_value = "del 19"
            repo.db.execute("UPDATE source_documents SET translation_processed_at=?, translation_status='READY'", (stamp,))
            assert await resume() is None
            repo.db.execute("UPDATE source_documents SET translation_status='PROCESSING'")
            # Run the actual stale-claim SELECT and queue routing before the
            # general max-attempt handler would classify this as exhausted.
            with patch("datetime.datetime", wraps=datetime) as clock, \
                 patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock()) as probe:
                clock.now.return_value = now
                probe.return_value = {"status":"error"}
                assert (await run_translation_queue(repo, object(), provider, limit=1))["selected"] == 0
                assert repo.db.execute("SELECT translation_status FROM source_documents").fetchone()[0] == "PROCESSING"
                probe.return_value = {"status":"ok"}
                result = await run_translation_queue(repo, object(), provider, limit=1)
                assert result["numeric_recovery_campaign"]["kind"] == "resume_250"
                assert result["selected"] == 0 and result["queue"]["pending"] == 1
            row = repo.db.execute("SELECT * FROM source_documents").fetchone()
            assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
            marker = json.loads(row["metadata_json"])["translation_resume_250"]
            assert marker["previous_processed_at"] == stamp and marker["verified_part"] == "chunk-0019"
            repo.db.execute("UPDATE source_documents SET translation_status='PROCESSING',translation_attempts=3,translation_processed_at=?", (stamp,))
            assert await resume() is None
    asyncio.run(scenario())


def test_verified_large_retry_waits_for_a_fresh_worker_budget():
    from bemobi_document_translation import run_translation_queue

    async def scenario():
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        repo = SimpleNamespace(first=AsyncMock(return_value={"id": 250}))
        for kind in ("format_retry_1612", "resume_250", "post_1295_retry_252"):
            staged = {"status": "requeued", "document_id": 250, "kind": kind}
            with patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock(return_value={"status":"ok"})), \
                 patch("bemobi_translation_recovery.requeue_one_verified_ready", new=AsyncMock(return_value=None)), \
                 patch("bemobi_translation_recovery.requeue_one_verified_failure", new=AsyncMock(return_value=staged)), \
                 patch("bemobi_document_translation.process_pending_translations", new=AsyncMock()) as process, \
                 patch("bemobi_document_translation.translation_queue_health",
                       new=AsyncMock(return_value={"failed":0,"overdue":0,"retry_pending":0,"pending":1})):
                result = await run_translation_queue(repo, object(), provider, limit=1)
                process.assert_not_awaited()
                assert result["numeric_recovery_campaign"] == staged
                assert result["completed"] == result["selected"] == 0
    asyncio.run(scenario())


def test_only_a_fully_verified_prefix_restores_normal_budget_for_250():
    from bemobi_document_translation import _translate_document_parts

    async def scenario():
        chunks = [(f"chunk-{i:04d}", f"parte {i}") for i in range(1, 24)]
        for doc, missing, count in ((250, 19, 1), (250, 20, 1), (250, 21, 3),
                                    (253, 21, 1), (296, 21, 1)):
            trace = {"document_id": doc, "recovery_source_marker": "translation_format_retry_1612"}

            async def checkpoint(bucket, identity, original):
                index = int(identity["part"][-4:])
                return None if index == missing or index > 20 else "lagret"

            with patch("bemobi_document_translation._read_translation_checkpoint", new=checkpoint), \
                 patch("bemobi_document_translation.translate_text_only_chunk", new=AsyncMock(return_value="ny")), \
                 patch("bemobi_document_translation._write_translation_checkpoint", new=AsyncMock()) as write:
                result = await _translate_document_parts(None, {}, chunks, None, trace)
                assert write.await_count == trace["parts_saved"] == count
                assert (result is None) == (count == 1)
    asyncio.run(scenario())


def test_terms_250_only_exact_failure_once_after_queue_idle():
    import hashlib
    from bemobi_document_translation import _checkpoint_identity, _part_identity, recovery_source_digest, run_translation_queue
    from bemobi_translation_recovery import requeue_terms_250

    async def scenario():
        repo = Repository()
        stamp = "2026-12-16T22:33:08.870Z"
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        repo.add(250, processed=stamp, error=error)
        raw = b"verified mirror"
        digest = hashlib.sha256(raw).hexdigest()
        chunks = [(f"chunk-{n:04d}", f"parte {n}") for n in range(1, 67)]
        source = "\n\n".join(part for _, part in chunks)
        url = ("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?CodigoInstituicao=1"
               "&descTipo=IPE&numProtocolo=1349482&numSequencia=874208&numVersao=1")
        meta = {"is_latest_version": True, "translation_attempt_policy": TRANSLATION_ATTEMPT_POLICY,
                "translation_format_retry_1612": {"verified_pdf_sha256": digest,
                    "previous_processed_at": "2026-12-13T18:31:12.546Z", "queued_at": "2026-12-16T08:00:00.000Z"},
                "translation_resume_250": {"verified_pdf_sha256": digest, "verified_part": "chunk-0019",
                    "previous_processed_at": "2026-12-16T15:32:57.263Z", "previous_attempts": 3}}
        repo.db.execute("UPDATE source_documents SET published_at='2025-03-20',metadata_json=?,url=?",
                        (json.dumps(meta), url))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)

        async def retry(at=now):
            return await requeue_terms_250(repo, None, provider, now=at)

        with patch("bemobi_translation_recovery.read_translation_mirror", new=AsyncMock(return_value=raw)) as read, \
             patch("bemobi_translation_recovery.extract_pdf_text", return_value=source), \
             patch("bemobi_translation_recovery.stable_chunks", return_value=chunks), \
             patch("bemobi_translation_recovery._read_translation_checkpoint", new=AsyncMock(return_value=None)) as saved:
            assert await retry(now.replace(day=30)) is None
            for field, value in (("translation_processed_at", "2026-12-16T22:33:08.871Z"),
                                 ("translation_error", error + "!"), ("translation_attempts", 4),
                                 ("translation_status", "READY"), ("url", url.replace("874208", "874209")),
                                 ("metadata_json", json.dumps(dict(meta, is_latest_version=False))),
                                 ("metadata_json", json.dumps(dict(meta, translation_resume_250={}))),
                                 ("id", 251)):
                repo.db.execute("SAVEPOINT changed")
                repo.db.execute(f"UPDATE source_documents SET {field}=?", (value,))
                assert await retry() is None
                repo.db.execute("ROLLBACK TO changed")
                repo.db.execute("RELEASE changed")
            repo.add(252, status="PENDING", attempts=2)
            assert await retry() is None
            read.assert_not_awaited()
            repo.db.execute("UPDATE source_documents SET translation_status='READY' WHERE id=252")
            assert await retry() is None  # unrecognized part 20
            saved.assert_not_awaited()
            with patch("bemobi_translation_recovery.TERMS_250_CHUNK_SHA256", hashlib.sha256(b"parte 20").hexdigest()):
                read.return_value = b"different mirror"
                assert await retry() is None
                saved.assert_not_awaited()
                read.return_value = raw
                assert await retry() is None
                identity = _checkpoint_identity(digest, source, provider.model)
                saved.assert_awaited_once_with(None, _part_identity(identity, *chunks[18]), "parte 19")

                async def concurrent_change(*args):
                    repo.db.execute("UPDATE source_documents SET translation_error='new' WHERE id=250")
                    return "del 19"

                saved.side_effect = concurrent_change
                assert await retry() is None
                repo.db.execute("UPDATE source_documents SET translation_error=? WHERE id=250", (error,))
                saved.side_effect = None
                saved.return_value = "del 19"
                with patch("datetime.datetime", wraps=datetime) as clock, \
                     patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock()) as probe:
                    clock.now.return_value = now
                    probe.return_value = {"status": "error"}
                    assert (await run_translation_queue(repo, object(), provider, limit=1))["selected"] == 0
                    probe.return_value = {"status": "ok"}
                    result = await run_translation_queue(repo, object(), provider, limit=1)
                    assert result["numeric_recovery_campaign"]["kind"] == "terms_retry_250"
                    assert result["selected"] == 0 and result["queue"]["pending"] == 1
                row = repo.db.execute("SELECT * FROM source_documents WHERE id=250").fetchone()
                assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
                state = json.loads(row["metadata_json"])
                marker = state["translation_terms_retry_250"]
                assert marker["previous_processed_at"] == stamp and marker["verified_part"] == "chunk-0019"
                assert recovery_source_digest(state) == ("translation_format_retry_1612", digest)
                assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=252").fetchone()[0] == "READY"
                repo.db.execute("""UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,
                    translation_processed_at=?,translation_error=? WHERE id=250""", (stamp, error))
                assert await retry() is None

    asyncio.run(scenario())


def test_post_1295_252_retry_requires_exact_failure_and_same_verified_original():
    from bemobi_translation_recovery import requeue_post_1295_252
    from bemobi_document_translation import recovery_source_digest

    async def scenario():
        repo = Repository()
        stamp = "2026-12-17T07:01:50.245Z"
        error = "value_validation:NumericOccurrenceError: Tallforekomster kunne ikke verifiseres"
        digest = "c"*64
        meta = {"is_latest_version": True, "translation_attempt_policy": TRANSLATION_ATTEMPT_POLICY,
                "translation_format_retry_1612": {"verified_pdf_sha256": digest,
                    "queued_at": "2026-12-17T04:30:43.000Z"}}
        for doc in (252, 253):
            repo.add(doc, policy=TRANSLATION_ATTEMPT_POLICY, processed=stamp, error=error)
            repo.db.execute("UPDATE source_documents SET published_at=?,metadata_json=? WHERE id=?",
                            ("2025-08-14", json.dumps(meta), doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)

        async def retry(at=now):
            return await requeue_post_1295_252(repo, None, provider, now=at)

        with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="d"*64)) as verify:
            assert await retry() is None
            verify.return_value = digest
            assert await retry(datetime(2026, 12, 30, tzinfo=timezone.utc)) is None
            repo.add(999, status="PROCESSING")
            assert await retry() is None
            repo.db.execute("DELETE FROM source_documents WHERE id=999")

            async def changed(*_args):
                repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-17T07:02:00Z' WHERE id=252")
                return digest

            verify.side_effect = changed
            assert await retry() is None
            verify.side_effect = None
            repo.db.execute("UPDATE source_documents SET translation_processed_at=? WHERE id=252", (stamp,))
            assert await retry() == {"status":"requeued","document_id":252,"kind":"post_1295_retry_252"}
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=252").fetchone()
            assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
            state = json.loads(row["metadata_json"])
            marker = state["translation_post_1295_retry_252"]
            assert marker["previous_processed_at"] == stamp and marker["verified_pdf_sha256"] == digest
            marker["queued_at"] = "2026-12-19T12:00:00.000Z"
            assert recovery_source_digest(state) == ("translation_post_1295_retry_252", digest)
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                            "translation_processed_at=?,translation_error=? WHERE id=252", (stamp,error))
            assert await retry() is None
            row = repo.db.execute("SELECT translation_status,translation_attempts FROM source_documents WHERE id=253").fetchone()
            assert tuple(row) == ("FAILED", 3)

    asyncio.run(scenario())


def test_timeout_253_resumes_only_exact_verified_prefix_once():
    import hashlib
    from bemobi_translation_recovery import requeue_timeout_253
    from bemobi_document_translation import recovery_source_digest, run_translation_queue

    async def scenario():
        repo = Repository()
        stamp = "2026-12-17T17:03:09.909Z"
        error = "translation:WorkersAIError: ai_category=timeout; ai_code=0; ai_http=0"
        raw = b"exact archived original"
        digest = hashlib.sha256(raw).hexdigest()
        parts = ["a"*3184]*61
        parts.append("b"*(197529 - 61*3184 - 2*61))
        chunks = [(f"chunk-{i:04d}", part) for i, part in enumerate(parts, 1)]
        text = "\n\n".join(parts)
        meta = {"is_latest_version": True, "translation_attempt_policy": TRANSLATION_ATTEMPT_POLICY,
                "translation_format_retry_1612": {"verified_pdf_sha256": digest,
                    "queued_at": "2026-12-17T10:30:43.000Z"}}
        url = ("https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?"
               "CodigoInstituicao=1&descTipo=IPE&numProtocolo=1&numSequencia=2&numVersao=1")
        for doc in (253, 296):
            repo.add(doc, policy=TRANSLATION_ATTEMPT_POLICY, processed=stamp, error=error)
            repo.db.execute("UPDATE source_documents SET published_at=?,metadata_json=?,url=? WHERE id=?",
                            ("2025-11-13", json.dumps(meta), url, doc))
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)

        async def retry(at=now):
            return await requeue_timeout_253(repo, None, provider, now=at)

        with patch("bemobi_translation_recovery.read_translation_mirror", new=AsyncMock(return_value=raw)) as read, \
             patch("bemobi_translation_recovery.extract_pdf_text", return_value=text), \
             patch("bemobi_translation_recovery.stable_chunks", return_value=chunks), \
             patch("bemobi_translation_recovery._read_translation_checkpoint", new=AsyncMock(return_value="validert")) as saved:
            assert await retry(datetime(2026, 12, 24, tzinfo=timezone.utc)) is None
            repo.db.execute("UPDATE source_documents SET translation_error='translation:other' WHERE id=253")
            assert await retry() is None
            read.assert_not_awaited()
            repo.db.execute("UPDATE source_documents SET translation_error=? WHERE id=253", (error,))
            read.return_value = b"changed"
            assert await retry() is None
            saved.assert_not_awaited()
            read.return_value = raw
            saved.side_effect = ["ok"]*10 + [None]
            assert await retry() is None
            assert saved.await_count == 11

            async def concurrent_change(*_args):
                repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-17T17:04:00Z' WHERE id=253")
                return "ok"

            saved.side_effect = concurrent_change
            assert await retry() is None
            repo.db.execute("UPDATE source_documents SET translation_processed_at=? WHERE id=253", (stamp,))
            saved.side_effect = None
            saved.reset_mock()
            # Exercise real idle-probe selection and stage the row, no new AI
            # translation in the same invocation as prefix verification.
            with patch("datetime.datetime", wraps=datetime) as clock, \
                 patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock()) as probe:
                clock.now.return_value = now
                probe.return_value = {"status":"error"}
                # A non-null bucket is required; use the guarded real queue path.
                assert (await run_translation_queue(repo, object(), provider))["selected"] == 0
                assert repo.db.execute("SELECT translation_status FROM source_documents WHERE id=253").fetchone()[0] == "FAILED"
                probe.return_value = {"status":"ok"}
                result = await run_translation_queue(repo, object(), provider, limit=1)
                assert result["numeric_recovery_campaign"]["kind"] == "timeout_resume_253"
                assert result["selected"] == 0
            assert saved.await_count == 12
            row = repo.db.execute("SELECT * FROM source_documents WHERE id=253").fetchone()
            assert row["translation_status"] == "PENDING" and row["translation_attempts"] == 2
            state = json.loads(row["metadata_json"])
            assert state["translation_timeout_resume_253"]["verified_prefix_parts"] == 12
            # Preserve one-part budget and same existing source digest.
            assert recovery_source_digest(state) == ("translation_format_retry_1612", digest)
            repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                            "translation_processed_at=?,translation_error=? WHERE id=253", (stamp,error))
            assert await retry() is None
            row = repo.db.execute("SELECT translation_status,translation_attempts FROM source_documents WHERE id=296").fetchone()
            assert tuple(row) == ("FAILED", 3)

    asyncio.run(scenario())


def test_fragment_recovery_only_exact_failures_and_verified_digest():
    from bemobi_translation_recovery import FRAGMENT_SELECT, FRAGMENT_UPDATE, _retry_verified_row

    async def run():
        for doc, date, processed, attempts, error in (
            (252, "2025-08-14", "2026-12-19T13:32:09.985Z", 3, "value_validation:NumericOccurrenceError: test"),
            (253, "2025-11-13", "2026-12-20T08:02:55.591Z", 3, "translation:WorkersAIError: ai_category=timeout;"),
            (296, "2026-03-19", "2026-12-18T01:01:40.364Z", 4,
             "claim:ValueError: Maksimalt antall behandlingsforsøk etter avbrutt kjøring"),
        ):
            repo = Repository()
            repo.add(doc, processed=processed, attempts=attempts, error=error, policy=TRANSLATION_ATTEMPT_POLICY)
            marker = json.dumps({"verified_pdf_sha256": "a"*64, "queued_at": processed})
            repo.db.execute("UPDATE source_documents SET published_at=?,metadata_json=json_set("
                            "metadata_json,'$.translation_format_retry_1612',json(?))", (date, marker))
            args = (repo, None, FRAGMENT_SELECT, FRAGMENT_UPDATE, "fragment_resume_983")
            with patch("bemobi_translation_recovery.verified_source", new=AsyncMock(return_value="b"*64)) as verify:
                assert await _retry_verified_row(*args) is None
                verify.return_value = "a"*64
                repo.db.execute("UPDATE source_documents SET translation_processed_at='newer'")
                assert await _retry_verified_row(*args) is None
                repo.db.execute("UPDATE source_documents SET translation_processed_at=?", (processed,))
                assert (await _retry_verified_row(*args))["document_id"] == doc
                repo.db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=?,"
                                "translation_processed_at=?,translation_error=?", (attempts, processed, error))
                assert await _retry_verified_row(*args) is None

    asyncio.run(run())


def test_extra_tick_only_claims_pending_verified_fragment_work():
    from bemobi_document_translation import resume_fragment_tick

    async def run():
        repo = Repository()
        repo.db.execute("ALTER TABLE source_documents ADD COLUMN title TEXT")
        bindings = SimpleNamespace(AI=object(), SOURCE_ARCHIVE=object())
        for doc in (252, 253, 296, 250):
            repo.db.execute("""INSERT INTO source_documents
                (id,source_id,translation_status,translation_attempts,metadata_json)
                VALUES (?,1,'PENDING',1,?)""",
                (doc, json.dumps({"is_latest_version": True, "translation_fragment_resume_983": {}})))
        repo.db.execute("UPDATE source_documents SET translation_status='READY' WHERE id=252")
        repo.db.execute("UPDATE source_documents SET translation_error='timeout' WHERE id=253")
        repo.db.execute("UPDATE source_documents SET metadata_json='{}' WHERE id=296")
        with patch("bemobi_document_translation.probe_workers_ai", new=AsyncMock(return_value={"status":"ok"})) as probe:
            assert await resume_fragment_tick(repo, bindings) is None
            probe.assert_not_called()
            repo.db.execute("UPDATE source_documents SET translation_error=NULL WHERE id=253")
            async def claim_only(query, args):
                assert args == (253,)
                assert (await Repository.run(repo, query, args)).meta.changes == 1
                assert (await Repository.run(repo, query, args)).meta.changes == 0
                return SimpleNamespace(meta=SimpleNamespace(changes=0))
            repo.run = claim_only
            await resume_fragment_tick(repo, bindings)
            probe.assert_awaited_once()
            assert repo.db.execute("SELECT id FROM source_documents WHERE translation_status='PROCESSING'").fetchone()[0] == 253

    asyncio.run(run())


def test_only_exact_253_rejection_may_spend_remaining_attempt_early():
    from bemobi_document_translation import _FRAGMENT_PENDING

    repo = Repository()
    stamp = "2026-12-21T17:53:33.873Z"
    for doc in (252, 253, 296):
        repo.add(doc, processed=stamp, attempts=2, error="value_validation:NumericOccurrenceError: test")
    repo.db.execute("UPDATE source_documents SET metadata_json=json_set(metadata_json,"
                    "'$.translation_fragment_resume_983',json('{}'))")
    query = "SELECT id FROM source_documents WHERE " + _FRAGMENT_PENDING.format(prefix="")
    assert [row[0] for row in repo.db.execute(query)] == [253]
    repo.db.execute("UPDATE source_documents SET translation_processed_at='newer'")
    assert not list(repo.db.execute(query))
    repo.db.execute("UPDATE source_documents SET translation_processed_at=?,translation_attempts=3", (stamp,))
    assert not list(repo.db.execute(query))


def test_only_observed_interrupted_296_claim_can_resume_early():
    from bemobi_document_translation import _FRAGMENT_PENDING

    repo = Repository()
    repo.add(296, status="PROCESSING", processed="2026-12-21T18:46:47.334Z", attempts=2, error=None)
    repo.db.execute("UPDATE source_documents SET published_at='2026-03-19',metadata_json=json_set("
                    "metadata_json,'$.translation_fragment_resume_983',json('{}'))")
    query = "SELECT id FROM source_documents WHERE " + _FRAGMENT_PENDING.format(prefix="")
    assert not list(repo.db.execute(query.replace("'now'", "'2026-12-21T18:59:00Z'")))
    after = query.replace("'now'", "'2026-12-21T19:19:00Z'")
    assert [row[0] for row in repo.db.execute(after)] == [296]
    repo.db.execute("UPDATE source_documents SET translation_processed_at='2026-12-21T18:47:00.000Z'")
    assert not list(repo.db.execute(after))


def test_296_private_parts_release_only_after_full_readback(monkeypatch):
    import bemobi_296_parts as recovery
    for name in ("GUARD", "CLAIM", "RELEASE"):
        monkeypatch.setattr(recovery, name, getattr(recovery, name).replace("'now'", "'2026-12-21T21:00:00Z'"))
    import hashlib
    from bemobi_296_parts import CLAIM, STATE, resume_private_parts
    from bemobi_document_translation import _checkpoint_identity, _part_identity, _write_translation_checkpoint
    from test_bemobi_timeout_checkpoint import Bucket

    async def run():
        repo, bucket = Repository(), Bucket()
        repo.add(296, status="PROCESSING", processed="2026-12-21T19:43:47.885Z", attempts=3, error=None)
        raw = b"verified PDF"
        digest = hashlib.sha256(raw).hexdigest()
        marker = json.dumps({"verified_pdf_sha256": digest, "queued_at": "2026-12-21T18:00:00.000Z"})
        repo.db.execute("UPDATE source_documents SET published_at='2026-03-19',metadata_json=json_set("
                        "metadata_json,'$.translation_fragment_resume_983',json(?))", (marker,))
        assert (await repo.run(CLAIM, (STATE,))).meta.changes == 1
        assert (await repo.run(CLAIM, (STATE,))).meta.changes == 0
        repo.db.execute("UPDATE runtime_state SET updated_at='2026-12-20T00:00:00.000Z'")
        parts = [(f"chunk-{i:04d}", f"Receita {i}") for i in range(1, 88)]
        source = ("\n\n".join(t for _, t in parts) + " ").ljust(290596, "x")
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        identity = _checkpoint_identity(digest, source, provider.model)
        for key, text in parts[:-2]:
            await _write_translation_checkpoint(bucket, _part_identity(identity, key, text),
                                                text.replace("Receita", "Inntekt"))

        async def translate(self, instruction, payload):
            return json.dumps({k: "Inntekt" for k in json.loads(payload)})

        with patch("bemobi_296_parts.filing_identity", return_value=True), \
             patch("bemobi_296_parts.read_translation_mirror", new=AsyncMock(return_value=raw)), \
             patch("bemobi_296_parts.extract_pdf_text", return_value=source), \
             patch("bemobi_296_parts.stable_chunks", return_value=parts), \
             patch("bemobi_296_parts.probe_workers_ai", new=AsyncMock(return_value={"status":"ok"})), \
             patch.object(WorkersAIProvider, "complete", new=translate):
            await resume_private_parts(repo, bucket, provider)
            assert repo.db.execute("SELECT translation_status FROM source_documents").fetchone()[0] == "PROCESSING"
            assert json.loads(repo.db.execute("SELECT value FROM runtime_state").fetchone()[0])["parts"] == 87
            await resume_private_parts(repo, bucket, provider)
            row = repo.db.execute("SELECT translation_status,translation_attempts FROM source_documents").fetchone()
            assert tuple(row) == ("PENDING", 2)
            assert (await repo.run(CLAIM, (STATE,))).meta.changes == 0

    asyncio.run(run())


def test_296_counter_accepts_only_in_range_whole_numbers():
    from bemobi_296_parts import saved_count
    assert saved_count({"parts": 65.0}) == 65
    for bad in (None, True, 67.5, "70", -5, 88):
        assert saved_count({"parts": bad}) == 44


def test_final_296_summary_and_pdf_in_separate_ticks(monkeypatch):
    import hashlib
    import bemobi_296_parts as recovery
    from bemobi_document_translation import _checkpoint_identity, _write_translation_checkpoint
    from test_bemobi_timeout_checkpoint import Bucket

    for name in ("FINAL_GUARD", "FINAL_CLAIM", "PUBLISH"):
        monkeypatch.setattr(recovery, name, getattr(recovery, name).replace("'now'", "'2026-12-22T01:00:00Z'"))

    async def run():
        repo, bucket = Repository(), Bucket()
        repo.add(296, status="PROCESSING", processed="2026-12-21T23:49:47.847Z", attempts=3, error=None)
        for column in ("original_language", "norwegian_title", "norwegian_summary", "translator_model",
                       "translator_version", "translation_character_count"):
            repo.db.execute("ALTER TABLE source_documents ADD COLUMN " + column)
        raw = b"verified PDF"
        digest = hashlib.sha256(raw).hexdigest()
        marker = json.dumps({"verified_pdf_sha256": digest, "queued_at": "2026-12-21T18:00:00.000Z"})
        repo.db.execute("UPDATE source_documents SET published_at='2026-03-19',metadata_json=json_set("
                        "metadata_json,'$.translation_fragment_resume_983',json(?))", (marker,))
        repo.db.execute("INSERT INTO runtime_state VALUES(?,?,?)",
                        (recovery.STATE, json.dumps({"busy":0,"parts":87}), "2026-12-21"))
        source = ("Receita 100. " * 23000)[:290596]
        provider = WorkersAIProvider(None, DEFAULT_WORKERS_AI_MODEL)
        identity = _checkpoint_identity(digest, source, provider.model)
        await _write_translation_checkpoint(bucket, identity, source.replace("Receita", "Inntekt"))
        model = AsyncMock(return_value=json.dumps({"title":"Rapport","summary":"Kort fortalt: Rapport."}))
        with patch("bemobi_296_parts.filing_identity", return_value=True), \
             patch("bemobi_296_parts.read_translation_mirror", new=AsyncMock(return_value=raw)), \
             patch("bemobi_296_parts.extract_pdf_text", return_value=source), \
             patch("bemobi_document_translation.archive_verified_translation", new=AsyncMock()) as archive, \
             patch.object(WorkersAIProvider, "complete", new=model):
            for _ in range(10):
                model.reset_mock()
                await recovery.finish_report(repo, bucket, provider)
                assert model.await_count <= 2
                if archive.await_count:
                    assert model.await_count == 0
                    break
            archive.assert_awaited_once()
            assert repo.db.execute("SELECT translation_status FROM source_documents").fetchone()[0] == "READY"

    asyncio.run(run())
