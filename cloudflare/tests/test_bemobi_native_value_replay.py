"""Native replay uses the existing binding with a durable once-only claim."""
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bemobi_document_translation import WorkersAIProvider, DEFAULT_WORKERS_AI_MODEL
from bemobi_native_value_replay import (
    run_native_value_replay, SELECT_SQL, CLAIM_SQL, RESULT_SQL, PREFIX, safe_replay_result,
)


class NativeReplayTest(unittest.IsolatedAsyncioTestCase):
    async def test_once_only_claim_and_no_document_writes(self):
        row = {"document_id": 292, "url": "verified", "delivery": "2026-08-12",
               "error": "verdikontroll feilet (2 mangler)"}
        class Repository:
            def __init__(self):
                self.state = {}
            async def all(self, sql, params):
                assert sql == SELECT_SQL and params == (PREFIX,)
                return [] if PREFIX + "292" in self.state else [row]
            async def run(self, sql, params):
                if sql == CLAIM_SQL:
                    key, value = params
                    if key in self.state:
                        return SimpleNamespace(meta=SimpleNamespace(changes=0))
                    self.state[key] = value
                elif sql == RESULT_SQL:
                    value, key, prior = params
                    assert self.state[key] == prior
                    self.state[key] = value
                else:
                    raise AssertionError("Unexpected write")
                return SimpleNamespace(meta=SimpleNamespace(changes=1))
        repo = Repository()
        provider = WorkersAIProvider(object(), DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        leaf = "Receita R$ 123,45"
        with patch("bemobi_native_value_replay.read_translation_mirror", new=AsyncMock(return_value=b"pdf")), \
             patch("bemobi_native_value_replay.extract_pdf_text", return_value="text"), \
             patch("bemobi_native_value_replay.replay_leaf", return_value=leaf), \
             patch.dict("bemobi_native_value_replay.EXPECTED_LEAF", {292: (len(leaf), 1)}), \
             patch("bemobi_native_value_replay.replay_one", new=AsyncMock(return_value={
                 "replay": "model_response", "accepted": False, "markers_missing": 1,
                 "raw_response": "private"})) as call:
            first = await run_native_value_replay(repo, object(), provider, now=now)
            second = await run_native_value_replay(repo, object(), provider, now=now)
            self.assertEqual(call.await_count, 1)
            self.assertIs(call.call_args.args[0], provider)
            self.assertEqual(first, {"document_id": 292, "replay": "model_response",
                                     "accepted": False, "markers_missing": 1})
            self.assertIsNone(second)
            self.assertNotIn("private", json.dumps(repo.state))

    async def test_claim_failure_never_calls_ai(self):
        repo = SimpleNamespace(
            all=AsyncMock(return_value=[{"document_id": 287, "delivery": "2026-08-12",
                                         "error": "verdikontroll feilet (7 mangler)"}]),
            run=AsyncMock(return_value=SimpleNamespace(meta=SimpleNamespace(changes=0))),
        )
        provider = WorkersAIProvider(object(), DEFAULT_WORKERS_AI_MODEL)
        with patch("bemobi_native_value_replay.read_translation_mirror", new=AsyncMock()) as read:
            self.assertIsNone(await run_native_value_replay(repo, object(), provider,
                              now=datetime(2026, 11, 30, tzinfo=timezone.utc)))
            read.assert_not_awaited()

    async def test_expired_or_non_native_provider_does_no_work(self):
        repo = SimpleNamespace(all=AsyncMock())
        provider = WorkersAIProvider(object(), DEFAULT_WORKERS_AI_MODEL)
        self.assertIsNone(await run_native_value_replay(repo, object(), provider,
                          now=datetime(2026, 12, 4, tzinfo=timezone.utc)))
        self.assertIsNone(await run_native_value_replay(repo, object(), object(),
                          now=datetime(2026, 11, 30, tzinfo=timezone.utc)))
        repo.all.assert_not_awaited()

    def test_redaction(self):
        self.assertEqual(safe_replay_result({"replay": "ai_unavailable", "category": "timeout",
                                            "http": 503, "raw_response": "secret"}),
                         {"replay": "ai_unavailable", "category": "timeout", "http": 503})


class ImmutableReplayTest(unittest.IsolatedAsyncioTestCase):
    async def test_immutable_replay_exercises_real_validator_and_counts_calls(self):
        from bemobi_native_value_replay import replay_immutable_one

        leaf = "Receita 123,45\nMargem 12,5 %"
        class Provider:
            async def complete(self, instruction, text):
                return json.dumps({key: value.replace("Receita", "Inntekt").replace("Margem", "Margin")
                                   for key, value in json.loads(text).items()})
        result = await replay_immutable_one(Provider(), leaf)
        self.assertEqual(result, {"replay": "immutable_row_result", "accepted": True,
                                  "calls": 1, "numeric_rows": 2, "immutable_row_rejection": None,
                                  "immutable_json_envelope": "plain"})
        class Invalid:
            async def complete(self, instruction, text):
                return "private invalid answer"
        result = safe_replay_result(await replay_immutable_one(Invalid(), leaf))
        self.assertEqual(result["immutable_row_rejection"], "invalid_json")
        self.assertFalse(result["accepted"])
        self.assertEqual(result["calls"], 1)
        self.assertNotIn("private", json.dumps(result))
        result = await replay_immutable_one(Invalid(), "Receita 123,45")
        self.assertEqual(result["calls"], 0)
        self.assertEqual(result["immutable_row_rejection"], "source_ineligible")

    async def test_immutable_claim_is_separate_and_expiry_bounded(self):
        from bemobi_native_value_replay import IMMUTABLE_PREFIX, IMMUTABLE_EXPIRES

        row = {"document_id": 292, "url": "verified", "delivery": "2026-08-12",
               "error": "verdikontroll feilet (2 mangler)"}
        repo = SimpleNamespace(all=AsyncMock(return_value=[row]),
                               run=AsyncMock(return_value=SimpleNamespace(meta=SimpleNamespace(changes=1))))
        provider = WorkersAIProvider(object(), DEFAULT_WORKERS_AI_MODEL)
        leaf = "Receita 123,45\nMargem 12,5 %"
        with patch("bemobi_native_value_replay.read_translation_mirror", new=AsyncMock(return_value=b"pdf")), \
             patch("bemobi_native_value_replay.extract_pdf_text", return_value="text"), \
             patch("bemobi_native_value_replay.replay_leaf", return_value=leaf), \
             patch.dict("bemobi_native_value_replay.EXPECTED_LEAF", {292: (len(leaf), 2)}), \
             patch("bemobi_native_value_replay.replay_immutable_one", new=AsyncMock(return_value={
                 "replay": "immutable_row_result", "accepted": False, "calls": 1,
                 "immutable_row_rejection": "key_mismatch"})) as replay:
            result = await run_native_value_replay(repo, object(), provider, immutable=True,
                now=datetime(2026, 12, 4, tzinfo=timezone.utc))
            self.assertEqual(result["immutable_row_rejection"], "key_mismatch")
            self.assertEqual(repo.all.await_args.args, (SELECT_SQL, (IMMUTABLE_PREFIX,)))
            self.assertEqual(repo.run.await_args_list[0].args[1][0], IMMUTABLE_PREFIX + "292")
            self.assertEqual(replay.await_count, 1)
            self.assertIsNone(await run_native_value_replay(repo, object(), provider,
                immutable=True, now=IMMUTABLE_EXPIRES))


    def test_json_replay_preserves_v2_results_and_only_safe_fields(self):
        from bemobi_native_value_replay import IMMUTABLE_PREFIX, IMMUTABLE_PREVIOUS_PREFIX
        self.assertEqual(IMMUTABLE_PREVIOUS_PREFIX, "bemobi_value_replay_immutable_v2:")
        self.assertNotEqual(IMMUTABLE_PREFIX, IMMUTABLE_PREVIOUS_PREFIX)
        for reason in ("invalid_json_fence", "duplicate_json_key", "json_extra_data"):
            self.assertEqual(safe_replay_result({"replay": "immutable_row_result",
                "accepted": False, "immutable_row_rejection": reason,
                "immutable_json_envelope": "private raw output"}),
                {"replay": "immutable_row_result", "accepted": False,
                 "immutable_row_rejection": reason})
        self.assertEqual(safe_replay_result({"replay": "immutable_row_result",
            "accepted": True, "immutable_json_envelope": "fenced"}),
            {"replay": "immutable_row_result", "accepted": True, "immutable_json_envelope": "fenced"})


class FragmentDetailTest(unittest.IsolatedAsyncioTestCase):
    async def test_requeue_292_requires_verified_original_and_cas(self):
        import sqlite3
        from bemobi_native_value_replay import requeue_accepted_292, REQUEUE_SELECT_SQL, REQUEUE_UPDATE_SQL

        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE sources(id INTEGER,code TEXT);
          INSERT INTO sources VALUES(1,'CVM');
          CREATE TABLE runtime_state(key TEXT,value TEXT);
          CREATE TABLE source_documents(id INTEGER,source_id INTEGER,url TEXT,published_at TEXT,
            document_type TEXT,translation_status TEXT,translation_attempts INTEGER,
            translation_processed_at TEXT,translation_error TEXT,extraction_status TEXT,
            summary_status TEXT,metadata_json TEXT);
        """)
        for doc in (292,287,7536):
            db.execute("INSERT INTO source_documents VALUES(?,1,'verified','2026-08-12',"
                "'CVM_IPE_METADATA','FAILED',3,'2026-12-03T23:31:00.000Z',"
                "'value_validation:ValuePreservationError: verdikontroll feilet (2 mangler)',"
                "'READY','FAILED','{\"is_latest_version\":1}')", (doc,))
        class Repository:
            async def all(self, sql, args):
                assert sql == REQUEUE_SELECT_SQL
                return [dict(row) for row in db.execute(sql, args).fetchall()]
            async def run(self, sql, args):
                assert sql == REQUEUE_UPDATE_SQL
                return SimpleNamespace(meta=SimpleNamespace(changes=db.execute(sql, args).rowcount))
        repo = Repository()
        provider = WorkersAIProvider(object(), DEFAULT_WORKERS_AI_MODEL)
        now = datetime(2026,12,4,tzinfo=timezone.utc)
        leaf = "Receita 123,45\nMargem 12,5 %"
        with patch("bemobi_native_value_replay.read_translation_mirror", new=AsyncMock(return_value=b"pdf")) as read, \
             patch("bemobi_native_value_replay.extract_pdf_text", return_value="text"), \
             patch("bemobi_native_value_replay.replay_leaf", return_value=leaf), \
             patch.dict("bemobi_native_value_replay.EXPECTED_LEAF", {292:(len(leaf),2)}):
            self.assertIsNone(await requeue_accepted_292(repo, object(), provider, now=now))
            read.assert_not_awaited()
            db.execute("INSERT INTO runtime_state VALUES(?,?)", ("bemobi_value_replay_immutable_v3:292",
                json.dumps({"replay":"immutable_row_result","accepted":True,"calls":1,
                            "numeric_rows":12,"immutable_json_envelope":"plain"})))
            read.side_effect = ValueError("invalid mirror")
            self.assertIsNone(await requeue_accepted_292(repo, object(), provider, now=now))
            read.side_effect = None
            self.assertTrue(await requeue_accepted_292(repo, object(), provider, now=now))
            rows = db.execute("SELECT id,translation_status,translation_attempts FROM source_documents ORDER BY id").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(287,"FAILED",3),(292,"PENDING",2),(7536,"FAILED",3)])
            db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                       "translation_processed_at='2026-12-03T23:31:00.000Z',"
                       "translation_error='verdikontroll feilet (2 mangler)' WHERE id=292")
            self.assertIsNone(await requeue_accepted_292(repo, object(), provider, now=now))

    async def test_v4_only_prior_fragment_failures_and_safe_reasons(self):
        from bemobi_native_value_replay import FRAGMENT_PREFIX, FRAGMENT_SELECT_SQL
        row = {"document_id":287,"url":"verified","delivery":"2026-08-12",
               "error":"verdikontroll feilet (7 mangler)"}
        repo = SimpleNamespace(all=AsyncMock(return_value=[row]),
                               run=AsyncMock(return_value=SimpleNamespace(meta=SimpleNamespace(changes=1))))
        provider = WorkersAIProvider(object(), DEFAULT_WORKERS_AI_MODEL)
        leaf = "Receita 123,45\nMargem 12,5 %"
        with patch("bemobi_native_value_replay.read_translation_mirror", new=AsyncMock(return_value=b"pdf")), \
             patch("bemobi_native_value_replay.extract_pdf_text", return_value="text"), \
             patch("bemobi_native_value_replay.replay_leaf", return_value=leaf), \
             patch.dict("bemobi_native_value_replay.EXPECTED_LEAF", {287:(len(leaf),2)}), \
             patch("bemobi_native_value_replay.replay_immutable_one", new=AsyncMock(return_value={
                 "replay":"immutable_row_result","accepted":False,"calls":1,
                 "immutable_row_rejection":"fragment_digit","raw_response":"private"})):
            result = await run_native_value_replay(repo, object(), provider, fragment_detail=True,
                now=datetime(2026,12,4,tzinfo=timezone.utc))
            self.assertEqual(repo.all.await_args.args, (FRAGMENT_SELECT_SQL,(FRAGMENT_PREFIX,)))
            self.assertEqual(repo.run.await_args_list[0].args[1][0], FRAGMENT_PREFIX+"287")
            self.assertEqual(result["immutable_row_rejection"],"fragment_digit")
            self.assertNotIn("private",json.dumps(result))


class VerifiedBatchRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_batch_requires_exact_failure_evidence_and_requeues_once(self):
        import sqlite3
        from bemobi_native_value_replay import (
            BATCH_RETRY_CASES, BATCH_RETRY_BUSY, BATCH_RETRY_SELECT,
            BATCH_RETRY_UPDATE, BATCH_RETRY_HISTORY, BATCH_RETRY_EXPIRES,
            requeue_verified_batch,
        )
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.executescript("""
          CREATE TABLE sources(id INTEGER,code TEXT);
          INSERT INTO sources VALUES(1,'CVM');
          CREATE TABLE source_documents(id INTEGER,source_id INTEGER,url TEXT,published_at TEXT,
            document_type TEXT,translation_status TEXT,translation_attempts INTEGER,
            translation_processed_at TEXT,translation_error TEXT,extraction_status TEXT,
            summary_status TEXT,metadata_json TEXT);
          CREATE TABLE job_runs(id INTEGER,job_name TEXT,metadata_json TEXT);
        """)
        for doc, (delivery, processed, missing, chars, old_count, _, _, run_id) in BATCH_RETRY_CASES.items():
            db.execute("INSERT INTO source_documents VALUES(?,1,'verified',?,'CVM_IPE_METADATA',"
                "'FAILED',3,?,?,'READY','FAILED','{\"is_latest_version\":1}')",
                (doc,delivery,processed,f"verdikontroll feilet ({missing} mangler)"))
            trace = {"document_id":doc,"outcome":"error","source_characters":chars,
                     "source_chunks":old_count,"value_missing_count":missing}
            if doc == 230:
                trace.update(ai_binding_calls=0,parts_reused=8)
            else:
                trace.update(immutable_row_attempts=1,immutable_row_rejection="invalid_json",
                    value_failed_chunk={250:"chunk-0024-2-1",254:"chunk-0018-1-1"}[doc])
            metadata = {"steps":{"bemobi_translation":{"diagnostics":[trace]}}}
            db.execute("INSERT INTO job_runs VALUES(?,'cloudflare_fast_refresh',?)",(run_id,json.dumps(metadata)))

        class Repository:
            async def all(self,sql,args):
                assert sql in (BATCH_RETRY_BUSY,BATCH_RETRY_SELECT,BATCH_RETRY_HISTORY)
                return [dict(row) for row in db.execute(sql,args)]
            async def run(self,sql,args):
                assert sql == BATCH_RETRY_UPDATE
                return SimpleNamespace(meta=SimpleNamespace(changes=db.execute(sql,args).rowcount))

        repo=Repository()
        provider=WorkersAIProvider(object(),DEFAULT_WORKERS_AI_MODEL)
        now=datetime(2026,12,4,tzinfo=timezone.utc)
        with patch("bemobi_native_value_replay.read_translation_mirror",new=AsyncMock(return_value=b"pdf")) as read, \
             patch("bemobi_native_value_replay.extract_pdf_text",return_value="source"), \
             patch("bemobi_native_value_replay._batch_retry_source_matches",return_value=True) as shape:
            self.assertIsNone(await requeue_verified_batch(repo,object(),provider,now=BATCH_RETRY_EXPIRES))
            read.assert_not_awaited()
            # A newer failure is not eligible. A failed mirror check cannot reset the row.
            db.execute("UPDATE source_documents SET translation_processed_at='2026-12-04T15:00:00.000Z' WHERE id=250")
            read.side_effect=ValueError("invalid mirror")
            self.assertIsNone(await requeue_verified_batch(repo,object(),provider,now=now))
            read.side_effect=None
            shape.return_value=False
            self.assertIsNone(await requeue_verified_batch(repo,object(),provider,now=now))
            shape.return_value=True
            self.assertEqual(await requeue_verified_batch(repo,object(),provider,now=now),230)
            self.assertIsNone(await requeue_verified_batch(repo,object(),provider,now=now))
            # Even an identical old failure cannot be reset again after the marker.
            db.execute("UPDATE source_documents SET translation_status='FAILED',translation_attempts=3,"
                "translation_processed_at=?,translation_error='verdikontroll feilet (1 mangler)' WHERE id=230",
                (BATCH_RETRY_CASES[230][1],))
            self.assertEqual(await requeue_verified_batch(repo,object(),provider,now=now),254)
            rows=db.execute("SELECT id,translation_status,translation_attempts FROM source_documents ORDER BY id")
            self.assertEqual([tuple(row) for row in rows],[(230,"FAILED",3),(250,"FAILED",3),(254,"PENDING",2)])
            self.assertIsNone(await requeue_verified_batch(repo,object(),provider,now=now))

    def test_batch_rejects_wrong_history_and_requires_real_split_repair(self):
        from bemobi_native_value_replay import _batch_retry_history_matches, _batch_retry_source_matches
        self.assertFalse(_batch_retry_history_matches(230,[]))
        self.assertFalse(_batch_retry_history_matches(250,[{"trace":"{}"}]))
        self.assertFalse(_batch_retry_source_matches(230,"unrelated source"))
