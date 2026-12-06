from __future__ import annotations

import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fx_macro_sources import collect_fx_macro, fetch_metric, metric, parse_policy_rate_json, parse_series, rate_spread


class FxMacroSourcesTest(unittest.IsolatedAsyncioTestCase):
    def test_norges_bank_csv_and_future_dates(self):
        target = date(2026, 12, 6)
        rows = parse_series("FREQ,INSTRUMENT_TYPE,TIME_PERIOD,OBS_VALUE\nB,KPRA,2026-11-05,4.25\nB,KPRA,2026-12-04,4.50\nB,KPRA,2026-12-07,5\nB,NOWA,2026-12-06,9\n", key="nok_policy_rate", as_of=target)
        self.assertEqual(rows[-1], (date(2026, 12, 4), 4.5))
        self.assertFalse(metric(rows, key="nok_policy_rate", as_of=target)["stale"])

    def test_brent_csv_missing_and_invalid(self):
        target = date(2026, 12, 6)
        rows = parse_series("observation_date,DCOILBRENTEU\n2026-11-01,80\n2026-12-01,84\n2026-12-04,.\n2026-12-05,NaN\n", key="brent", as_of=target)
        self.assertEqual(metric(rows, key="brent", as_of=target)["change_30d_pct"], 5)
        with self.assertRaises(ValueError):
            parse_series("<html>error</html>", key="brent", as_of=target)

    def test_spread_requires_recent_verified_rates(self):
        target = date(2026, 12, 6)
        selic = {"date": "2026-12-04", "value": 15}
        nok = {"date": "2026-12-04", "value": 4.5}
        self.assertEqual(rate_spread(selic, nok, as_of=target), 10.5)
        self.assertIsNone(rate_spread(selic, {**nok, "fallback": True}, as_of=target))
        self.assertIsNone(rate_spread(selic, {**nok, "date": "2026-11-01"}, as_of=target))
        self.assertIsNone(rate_spread(None, nok, as_of=target))

    async def test_source_failure_keeps_labeled_last_good_value(self):
        target = date(2026, 12, 6)
        with patch("fx_macro_sources.fetch_metric", AsyncMock(side_effect=RuntimeError("offline"))):
            result = await collect_fx_macro(as_of=target, previous={"brent": {"date": "2026-12-01", "value": 80}})
        self.assertTrue(result["brent"]["fallback"])
        self.assertEqual(result["brent"]["value"], 80)
        self.assertIsNone(result["nok_policy_rate"]["value"])

    async def test_failure_is_structured_without_raw_response(self):
        target = date(2026, 12, 6)
        with patch("fx_macro_sources.fetch_metric", AsyncMock(side_effect=ValueError("private upstream response"))):
            result = await collect_fx_macro(as_of=target)
        self.assertEqual(result["brent"]["error_kind"], "invalid_series")
        self.assertNotIn("private upstream response", str(result))


    def policy_json(self):
        return {"data": {"structure": {"dimensions": {
            "series": [
                {"id": "FREQ", "values": [{"id": "B"}]},
                {"id": "INSTRUMENT_TYPE", "values": [{"id": "KPRA"}]},
                {"id": "TENOR", "values": [{"id": "RR"}, {"id": "SD"}]},
                {"id": "UNIT_MEASURE", "values": [{"id": "R"}]},
            ],
            "observation": [{"id": "TIME_PERIOD", "values": [
                {"id": "2026-11-04"}, {"id": "2026-12-04"}, {"id": "2026-12-07"}
            ]}],
        }}, "dataSets": [{"series": {
            "0:0:0:0": {"observations": {"1": [3.5]}},
            "0:0:1:0": {"observations": {"0": [4.25], "1": [4.5], "2": [9]}},
        }}]}}

    def test_policy_sdmx_json_checks_exact_series_and_dates(self):
        target = date(2026, 12, 6)
        rows = parse_policy_rate_json(json.dumps(self.policy_json()), as_of=target)
        self.assertEqual(rows, [(date(2026, 11, 4), 4.25), (date(2026, 12, 4), 4.5)])
        self.assertEqual(metric(rows, key="nok_policy_rate", as_of=target)["change_30d"], 0.25)
        root = self.policy_json()["data"]
        del root["dataSets"][0]["series"]["0:0:1:0"]
        with self.assertRaises(ValueError):
            parse_policy_rate_json(json.dumps(root), as_of=target)

    async def test_policy_fetch_requests_json_and_reads_json_response(self):
        body = json.dumps(self.policy_json())

        class Response:
            ok = True
            status = 200

            async def text(self):
                return body

        fetcher = AsyncMock(return_value=Response())
        result = await fetch_metric("nok_policy_rate", as_of=date(2026, 12, 6), fetcher=fetcher)
        self.assertEqual(result["value"], 4.5)
        self.assertIn("format=sdmx-json", fetcher.await_args.args[0])
        self.assertIn("application/vnd.sdmx.data+json", fetcher.await_args.kwargs["headers"]["Accept"])
