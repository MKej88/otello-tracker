import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from diagnose_bemobi_jcp_settlement import (
    evaluate, PRE, PAID, EX, report_q4, q4_progress, report_q4_ex_date, cash_bridge_evidence, evaluate_public_jcp,
)


class SettlementTest(unittest.TestCase):
    def fixture(self):
        action = dict(id=20,source_document_id=88,external_action_id="a",record_date="2026-11-17",
                      ex_date=EX,payment_date=PAID,gross_per_share="0.19178292",
                      net_amount_per_share="0.15822091",withholding_rate="0.175",tax_treatment="PUBLISHED_NET")
        common = dict(movement_date=PAID,currency="BRL",fx_rate_to_nok="2",source_document_id=88,confidence="ESTIMATED")
        receipt = dict(common,corporate_action_id=20,external_movement_id=None,movement_type="BEMOBI_JCP",
                       amount_original="19.178292",amount_nok="38.356584")
        tax = dict(common,corporate_action_id=None,external_movement_id="bemobi-withholding:a",movement_type="TAX",
                   amount_original="-3.356201",amount_nok="-6.712402")
        cash = {PRE: dict(cash_nok="100",quality="FORECAST_PARTIAL",period_start_date="2026-09-30",cumulative_known_movements_nok="0"),
                PAID: dict(cash_nok="131.644182",quality="FORECAST_PARTIAL",period_start_date="2026-09-30",cumulative_known_movements_nok="31.644182")}
        ona = {PRE:dict(receivable_components_json='[{"corporate_action_id":20}]',associated_receivable_nok="31.644182"),
               PAID:dict(receivable_components_json="[]",associated_receivable_nok="0",receivable_quality="NONE",amount_nok="20")}
        nav = dict(nav_scope="FULL",status="ESTIMATED",cash_estimate_nok="131.644182",other_net_assets_nok="20",
                   bemobi_value_nok="500",nav_total_nok="651.644182")
        return [action,dict(shares=100),dict(rate="2"),[receipt,tax],cash,ona,nav,"31.644182",
                dict(target_date=PAID,status="SUCCESS",id=1)]

    def test_balanced(self):
        self.assertTrue(evaluate(*self.fixture())["verified"])

    def test_missing_tax_duplicate_and_unmaterialized_cash(self):
        for mode in ("missing","duplicate","cash","receivable","wrong_target"):
            with self.subTest(mode=mode):
                a = self.fixture()
                if mode == "missing":
                    a[3].pop()
                elif mode == "duplicate":
                    a[3].append(a[3][0])
                elif mode == "cash":
                    a[4][PAID]["cash_nok"] = "100"
                elif mode == "receivable":
                    a[5][PAID]["receivable_components_json"] = '[{"corporate_action_id":20}]'
                else:
                    a[8]["target_date"] = "2026-11-29"
                self.assertFalse(evaluate(*a)["verified"])


    def test_degraded_forecast_quality_does_not_invalidate_reconciled_amounts(self):
        a = self.fixture()
        a[6]["status"] = "DEGRADED"
        self.assertTrue(evaluate(*a)["verified"])
        self.assertEqual(evaluate(*a)["amounts"]["full_nav_status"], "DEGRADED")
        for field in ("cash_estimate_nok", "other_net_assets_nok", "nav_total_nok"):
            with self.subTest(field=field):
                a = self.fixture()
                a[6]["status"] = "DEGRADED"
                a[6][field] = "0"
                self.assertFalse(evaluate(*a)["verified"])
        a = self.fixture()
        a[6]["status"] = "UNKNOWN"
        self.assertFalse(evaluate(*a)["verified"])


class Q4AnnouncementTest(unittest.TestCase):
    def fixture(self):
        return dict(id=21, source_document_id=99, external_action_id="q4",
                    source_code="BEMOBI_IR", currency="BRL", digest_length=64,
                    announcement_date="2026-12-11", gross_total_amount="24000000", net_total_amount="19800000",
                    record_date="2026-12-16", ex_date="2026-12-17",
                    payment_date="2026-12-30", gross_per_share="0.28767439",
                    net_amount_per_share="0.23733137", withholding_rate="0.175",
                    tax_treatment="PUBLISHED_NET")

    def check(self, actions, pre=None, cash=None):
        if pre is None:
            pre = [dict(estimate_date="2026-12-12", receivable_components_json="[]")]
        if cash is None:
            cash = []
        def query(sql, params):
            self.assertTrue(sql.lstrip().upper().startswith("SELECT "))
            if "FROM corporate_actions" in sql:
                return {"results": actions}
            if "FROM other_net_assets_daily_estimates" in sql:
                self.assertEqual(params, ("2026-12-11", "2026-12-17"))
                return {"results": pre}
            if "FROM cash_movements" in sql:
                self.assertEqual(params[-1], "2026-12-30")
                return {"results": cash}
            self.fail("Unexpected query")
        return report_q4(query)

    def test_announcement_before_ex_date(self):
        self.assertTrue(self.check([self.fixture()])["verified"])

    def test_q4_ex_date_requires_matching_daily_estimate_full_nav_and_entitlement(self):
        action = self.fixture()
        announcement = self.check([action])
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE bemobi_holdings(id INTEGER,shares INTEGER,effective_from TEXT,effective_to TEXT);
            INSERT INTO bemobi_holdings VALUES(1,32719588,'2026-06-30',NULL),(2,1,'2026-12-18',NULL);
            CREATE TABLE cash_daily_estimates(estimate_date TEXT,cash_nok TEXT);
            INSERT INTO cash_daily_estimates VALUES('2026-12-17','1000');
            CREATE TABLE other_net_assets_daily_estimates(estimate_date TEXT,receivable_components_json TEXT,
                associated_receivable_nok TEXT,base_amount_nok TEXT,option_liability_nok TEXT,amount_nok TEXT);
            INSERT INTO other_net_assets_daily_estimates VALUES('2026-12-17','[]','15530769.29175112',
                '200','80','15530889.29175112');
            CREATE TABLE nav_snapshots(id INTEGER PRIMARY KEY,nav_scope TEXT,calculation_version TEXT,
                as_of_at TEXT,status TEXT,other_net_assets_nok TEXT,nav_total_nok TEXT,bemobi_value_nok TEXT,
                cash_estimate_nok TEXT,components_json TEXT);
        """)
        def query(sql, params):
            self.assertTrue(sql.startswith("SELECT "))
            return {"results": [dict(r) for r in db.execute(sql, params)]}

        def status():
            return report_q4_ex_date(query, announcement)["status"]

        self.assertEqual(status(), "pending")
        db.execute("""INSERT INTO nav_snapshots VALUES(1,'FULL','full-market-nav-daily-v2',
            '2026-12-18T00:00:00Z','DEGRADED','15530889.29175112','15536889.29175112','5000','1000','{}')""")
        self.assertEqual(status(), "unverified")
        db.execute("UPDATE nav_snapshots SET as_of_at='2026-12-17T00:00:00Z'")
        component = dict(corporate_action_id=21, holding_shares=32719588, action_type="JCP",
                         ex_date=action["ex_date"], payment_date=action["payment_date"], quality="ESTIMATED_NET",
                         brl_nok="2", brl_nok_date="2026-12-17", gross_brl="9412587.51895132",
                         amount_nok="15530769.29175112", calibration=dict(basis="PUBLISHED_NET",
                         source_document_id=99, shareholder_specific_tax_confirmed=False))

        def insert(items):
            db.execute("UPDATE other_net_assets_daily_estimates SET receivable_components_json=?", (json.dumps(items),))
            db.execute("UPDATE nav_snapshots SET components_json=?",
                       (json.dumps({"other_net_assets": {"receivable_components": items}}),))

        for items in ([], [component, component], [dict(component, brl_nok_date="2026-12-18")],
                      [dict(component, brl_nok_date="2026-12-09")], [dict(component, amount_nok="15530770")],
                      [dict(component, quality="ESTIMATED_GROSS")], [dict(component, holding_shares=1)],
                      [dict(component, calibration=dict(component["calibration"], source_document_id=10))]):
            insert(items)
            self.assertEqual(status(), "unverified")
        insert([component])
        result = report_q4_ex_date(query, announcement)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["net_brl"], "7765384.64587556")
        db.execute("UPDATE nav_snapshots SET nav_total_nok='15536890'")
        self.assertEqual(status(), "unverified")
        db.execute("UPDATE nav_snapshots SET nav_total_nok='15536889.29175112',components_json='{}'")
        self.assertEqual(status(), "unverified")

    def test_q4_requires_the_actual_nav_dates_and_ingestion_evidence(self):
        action = self.fixture()
        announcement = self.check([action])
        ex, paid = action["ex_date"], action["payment_date"]
        for day, stage, days in (("2026-12-15", "announced", []), (ex, "receivable", [ex]),
                                 (paid, "settlement_due", [ex, paid])):
            audit = dict(status="ok", failure_count=0, target_date=day, nav_date=day,
                         checked_days=days or [day], actions=[dict(action, type="JCP", stage=stage)])
            job = dict(status="SUCCESS", ingestion_status="ok", review_required=0,
                       notices_checked=1, target_date=day, lifecycle=audit)
            result = q4_progress(job, announcement)
            self.assertTrue(result["verified"])
            self.assertEqual(result["all_dates_verified"], day == paid)
            self.assertFalse(q4_progress(dict(job, review_required=1), announcement)["verified"])
            for key, value in (("actions", []), ("failure_count", 1), ("actions", audit["actions"] * 2)):
                bad = dict(job, lifecycle=dict(audit, **{key: value}))
                self.assertFalse(q4_progress(bad, announcement)["verified"])
            if days:
                audit["checked_days"] = days[:-1]
                self.assertFalse(q4_progress(job, announcement)["verified"])

    def test_missing_duplicate_or_incorrect_terms(self):
        self.assertFalse(self.check([])["verified"])
        self.assertFalse(self.check([self.fixture(), self.fixture()])["verified"])
        for field, value in (("net_amount_per_share", "0.20"),
                             ("source_document_id", None), ("digest_length", 0), ("gross_total_amount", "16000000"),
                             ("payment_date", "2026-12-29")):
            action = self.fixture()
            action[field] = value
            self.assertFalse(self.check([action])["verified"])

    def test_early_receivable_cash_and_missing_nav(self):
        action = self.fixture()
        self.assertFalse(self.check([action], pre=[])["verified"])
        self.assertFalse(self.check([action], pre=[dict(
            estimate_date="2026-12-12",
            receivable_components_json='[{"corporate_action_id":21}]')])["verified"])
        self.assertFalse(self.check([action], cash=[dict(id=1,
            movement_date="2026-12-12", movement_type="BEMOBI_JCP")])["verified"])


class CashBridgeEvidenceTest(unittest.TestCase):
    def fixture(self):
        anchor = dict(as_of_date="2026-09-30", id=1)
        cash = {
            PRE: dict(cash_nok="90", cumulative_known_movements_nok="-10", period_start_date="2026-09-30"),
            PAID: dict(cash_nok="120", cumulative_known_movements_nok="20", period_start_date="2026-09-30"),
        }
        rows = [
            dict(id=1, movement_date="2026-11-27", movement_type="OTELLO_BUYBACK",
                 amount_nok="-10", source_document_id=1, description="during 2026-11-23–2026-11-27"),
            dict(id=2, movement_date=PAID, movement_type="BEMOBI_JCP",
                 amount_nok="30", source_document_id=2, description=""),
            dict(id=3, movement_date=PAID, movement_type="OTELLO_BUYBACK",
                 amount_nok="-5", source_document_id=3, description="during 2026-09-28–2026-11-30"),
        ]
        return cash, anchor, rows

    def test_cross_anchor_exclusion_matches_policy(self):
        result = cash_bridge_evidence(*self.fixture())
        self.assertTrue(result["verified"])
        self.assertEqual(result["raw_interval_nok"], "25")
        self.assertEqual(result["modeled_interval_nok"], "30")
        self.assertEqual(result["cross_anchor_exclusions"][0]["id"], 3)

    def test_late_buyback_requires_updated_estimates(self):
        cash, anchor, rows = self.fixture()
        rows[2]["description"] = "during 2026-11-23–2026-11-30"
        result = cash_bridge_evidence(cash, anchor, rows)
        self.assertFalse(result["verified"])
        self.assertEqual(result["modeled_interval_nok"], "25")
        self.assertEqual(result["dates"][PAID]["cumulative_difference_nok"], "5")
        cash[PAID].update(cash_nok="115", cumulative_known_movements_nok="15")
        self.assertTrue(cash_bridge_evidence(cash, anchor, rows)["verified"])

    def test_both_stale_even_if_interval_unchanged(self):
        cash, anchor, rows = self.fixture()
        cash[PRE].update(cash_nok="91", cumulative_known_movements_nok="-9")
        cash[PAID].update(cash_nok="121", cumulative_known_movements_nok="21")
        self.assertFalse(cash_bridge_evidence(cash, anchor, rows)["verified"])


class PublicJcpTest(unittest.TestCase):
    def fixture(self):
        shares = 32719588
        def row(ex, paid, gross, per_share, net_share):
            return dict(type="JCP", ex_date=ex, payment_date=paid, gross_total_mbrl=gross,
                        gross_per_share_brl=per_share, net_per_share_brl=net_share,
                        source_url="https://example.com/official.pdf",
                        otello_withholding_rate_pct=15,
                        otello_treaty_net_mbrl=per_share*shares*0.85/1_000_000)
        return dict(ready=True, otello=dict(shares=shares), jcp_2026_distributions=[
            row(EX, PAID, 16, 0.19178292, 0.15822091),
            row("2026-12-17", "2026-12-30", 24, 0.28767439, 0.23733137)])

    def test_both_confirmed_actions(self):
        result = evaluate_public_jcp(self.fixture())
        self.assertTrue(result["verified"])
        self.assertEqual(result["amounts"]["q4"]["gross_mbrl"], "24")

    def test_rejects_missing_duplicate_or_stale_estimate(self):
        for mode in ("missing", "duplicate", "estimate", "tax", "net", "source", "date", "not_ready"):
            with self.subTest(mode=mode):
                payload = self.fixture()
                rows = payload["jcp_2026_distributions"]
                if mode == "missing":
                    rows.pop(0)
                elif mode == "duplicate":
                    rows.append(rows[1])
                elif mode == "estimate":
                    rows[1]["gross_total_mbrl"] = 16
                elif mode == "tax":
                    rows[1]["otello_withholding_rate_pct"] = 17.5
                elif mode == "net":
                    rows[1]["otello_treaty_net_mbrl"] = 0
                elif mode == "source":
                    rows[1]["source_url"] = None
                elif mode == "date":
                    rows[1]["payment_date"] = "2026-12-29"
                else:
                    payload["ready"] = False
                self.assertFalse(evaluate_public_jcp(payload)["verified"])
