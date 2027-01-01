import sys
from pathlib import Path
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cloudflare" / "src"))
from nav_crosscheck import check_nav  # noqa: E402
sys.path.pop(0)


class TestNavCrosscheck(TestCase):
    def setUp(self):
        self.summary = dict(
            ready=True, as_of_date="2026-12-18", shares_outstanding=1000000,
            share_count=dict(total_shares=1100000, treasury_shares=100000, outstanding_shares=1000000),
            bemobi_shares=500000, bmob3_price=20, brl_nok=1.7, bemobi_value_mnok=17,
        )
        self.nav = dict(
            ready=True, as_of_date="2026-12-18", shares_outstanding=1000000,
            nav_total_mnok=20, nav_per_share=20, otec_price=16, discount_pct=20,
            option=dict(nav_before_option_per_share_nok=21, option_count=100000,
                        strike_nok=10, settlement_mnok=1),
        )
        self.data = dict(summary=self.summary, economic=self.nav)

    def test_redemption(self):
        self.assertEqual(check_nav(self.data)["status"], "ok")
        count = self.summary["share_count"]
        count.update(total_shares=1000000, treasury_shares=0)
        self.assertEqual(check_nav(self.data)["status"], "ok")
        count.update(treasury_shares=100000)
        self.assertEqual(check_nav(self.data)["failed"], ["shares"])

    def test_independent_errors(self):
        self.summary.update(brl_nok=1.8)
        self.nav.update(nav_total_mnok=19, discount_pct=18)
        self.nav["option"]["strike_nok"] = 11
        self.assertEqual(check_nav(self.data)["failed"],
                         ["bemobi", "nav_per_share", "option", "discount"])

    def test_missing_or_invalid(self):
        for value in (None, "NaN", "Infinity", True, {}, "1e999999"):
            self.nav["nav_total_mnok"] = value
            self.assertEqual(check_nav(self.data)["status"], "incomplete")
        self.assertEqual(check_nav({})["status"], "incomplete")

    def test_no_exercise(self):
        self.nav["option"].update(strike_nok=25, settlement_mnok=0,
                                  nav_before_option_per_share_nok=20)
        self.assertEqual(check_nav(self.data)["status"], "ok")
        self.nav["as_of_date"] = "2026-12-17"
        self.assertEqual(check_nav(self.data)["failed"], ["date"])
