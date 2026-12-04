import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from probe_free_oslo_fx import awesome_points, biquote_points, candidates, pilot_date, close_benchmark, compare_close_reference


class ProbeTests(unittest.TestCase):
    def test_closed_bar_end_not_open_time(self):
        payload = {"symbol": "USDNOK", "interval": "1m", "bars": [
            {"openTime": "2026-11-27T15:24:00Z", "close": 10, "isOpen": False},
            {"openTime": "2026-11-27T15:25:00Z", "close": 11, "isOpen": True},
        ]}
        points = biquote_points(payload, "USDNOK")
        self.assertEqual(points, {datetime(2026,11,27,15,25,tzinfo=UTC): Decimal(10)})
        with self.assertRaises(ValueError):
            biquote_points(payload, "USDBRL")

    def test_awesome_mid_and_pair_identity(self):
        data = [{"code": "USD", "codein": "BRL", "timestamp": "1795793040",
                 "bid": "5.00", "ask": "5.02"}]
        self.assertEqual(list(awesome_points(data, "USDBRL").values()), [Decimal("5.01")])
        with self.assertRaises(ValueError):
            awesome_points(data, "USDNOK")

    def test_cross_excludes_later_and_stale_legs(self):
        close = datetime(2026,11,27,15,25,tzinfo=UTC)
        earlier = close-timedelta(minutes=1)
        series = {"USDNOK": {earlier: Decimal("10"), close+timedelta(seconds=1): Decimal("11")},
                  "USDBRL": {earlier: Decimal("5"), close-timedelta(seconds=1): Decimal("6")}}
        result = candidates(series, close-timedelta(minutes=5), close)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][3], Decimal("2"))
        series["USDBRL"] = {close-timedelta(seconds=10): Decimal("5")}
        self.assertEqual(candidates(series, close-timedelta(minutes=5), close, max_skew=30), [])

    def test_direct_preferred_and_inverse(self):
        t = datetime(2026,11,27,15,25,tzinfo=UTC)
        result = candidates({"NOKBRL": {t: Decimal("0.5")}}, t-timedelta(minutes=5), t)
        self.assertEqual(result[0][2:], ("inverse", Decimal("2")))


    def test_pilot_is_limited_to_ten_sessions_and_postclose_window(self):
        for day in (30,):
            self.assertEqual(pilot_date(datetime(2026,11,day,16,15,tzinfo=UTC)).isoformat(), "2026-11-30")
        for day in range(1,5):
            self.assertEqual(pilot_date(datetime(2026,12,day,16,15,tzinfo=UTC)).day, day)
        for day in range(7,12):
            self.assertEqual(pilot_date(datetime(2026,12,day,16,15,tzinfo=UTC)).day, day)
        for stamp in ("2026-11-27T16:15:00Z", "2026-11-30T15:15:00Z",
                      "2026-12-04T18:30:00Z", "2026-12-14T16:15:00Z"):
            self.assertIsNone(pilot_date(datetime.fromisoformat(stamp)))

    def test_close_comparison_requires_correct_session_and_matching_bar(self):
        close = datetime(2026,11,30,15,25,tzinfo=UTC)
        observed = close-timedelta(seconds=1)
        public = {"oslo_close_at": close.isoformat(), "fx_movement": {
            "reference_source": "EXCHANGERATE_DEV", "reference_at": observed.isoformat(),
            "reference_rate": "2.0", "latest_rate": "999"}}
        reference = close_benchmark(public, close)
        self.assertEqual(reference, (observed, Decimal("2.0")))
        series = {"USDNOK": {close: Decimal("10.01")},
                  "USDBRL": {close: Decimal("5")}}
        report = compare_close_reference(series, close, reference)
        self.assertEqual(report["close_comparison"], "approximate_same_minute")
        self.assertEqual(report["difference_pct"], 0.1)
        self.assertEqual(compare_close_reference({}, close, reference)["close_comparison"], "no_matching_bar")
        self.assertIsNone(close_benchmark(public, close+timedelta(days=1)))


if __name__ == "__main__":
    unittest.main()
