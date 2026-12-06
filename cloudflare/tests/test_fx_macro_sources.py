from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fx_macro_sources import collect_fx_macro, metric, parse_series, rate_spread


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
