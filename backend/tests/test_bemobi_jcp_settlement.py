import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from diagnose_bemobi_jcp_settlement import evaluate, PRE, PAID, EX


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
