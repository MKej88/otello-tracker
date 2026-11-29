import unittest
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from probe_free_oslo_fx import awesome_points, biquote_points, candidates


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


if __name__ == "__main__":
    unittest.main()
