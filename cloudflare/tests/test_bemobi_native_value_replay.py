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
