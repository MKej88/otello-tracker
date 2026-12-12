from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest

import bemobi_distribution_reconciliation as audit


def action(**changes):
    return {
        "id": 21, "external_action_id": "bemobi-ir-distribution:example",
        "action_type": "JCP", "announcement_date": "2027-03-01",
        "record_date": "2027-03-05", "ex_date": "2027-03-06",
        "payment_date": "2027-03-20", "gross": "0.40",
        "net_amount_per_share": "0.33", "withholding_rate": "0.175",
        "tax_treatment": "PUBLISHED_NET", "holding_shares": 100,
        "currency": "BRL", "source_code": "BEMOBI_IR",
        "source_document_id": 42, "source_sha256": "a" * 64,
        "fx_rate": "2", "fx_date": "2027-03-19", **changes,
    }


def payments(a):
    common = dict(movement_date=a["payment_date"], currency="BRL",
                  source_document_id=a["source_document_id"], fx_rate_to_nok="2")
    return [
        dict(common, corporate_action_id=a["id"], external_movement_id=None,
             movement_type="BEMOBI_" + a["action_type"], amount_original="40", amount_nok="80"),
        dict(common, corporate_action_id=None,
             external_movement_id="bemobi-withholding:" + a["external_action_id"],
             movement_type="TAX", amount_original="-7", amount_nok="-14"),
    ]


def test_future_milestones_do_not_require_payment():
    a = action()
    assert audit.payment_errors(a, [], "2027-03-01") == []
    assert audit.payment_errors(a, [], "2027-03-06") == []
    assert audit.payment_errors(a, payments(a), "2027-03-01") == []
    assert audit.payment_errors(a, [], a["payment_date"])


def test_correct_payment_and_duplicate_early_or_incorrect_fx():
    a = action()
    assert audit.payment_errors(a, payments(a), a["payment_date"]) == []
    for key, value in (("movement_date", "2027-03-19"), ("fx_rate_to_nok", "1.9"),
                       ("amount_nok", "79"), ("source_document_id", 99)):
        rows = payments(a)
        rows[0][key] = value
        assert audit.payment_errors(a, rows, a["payment_date"])
    rows = payments(a)
    assert audit.payment_errors(a, rows + [rows[0]], a["payment_date"])
    assert audit.payment_errors(a, rows[:1], a["payment_date"])
    assert audit.payment_errors(action(fx_date="2027-03-01"), rows, a["payment_date"])


def test_dividend_and_unverified_tax_or_source():
    a = action(action_type="DIVIDEND", net_amount_per_share="0.40",
               withholding_rate=None)
    assert audit.payment_errors(a, payments(a)[:1], a["payment_date"]) == []
    for changes in (dict(net_amount_per_share="0.32"), dict(source_sha256=None),
                    dict(holding_shares=0), dict(currency="USD"),
                    dict(record_date="2027-03-07")):
        with pytest.raises(ValueError):
            audit.terms(action(**changes))


def test_receivable_presence_amount_and_overlap():
    c1 = dict(corporate_action_id=21, amount_nok="66", holding_shares=100,
              brl_nok="2", brl_nok_date="2027-03-19", quality="ESTIMATED_NET")
    c2 = dict(c1, corporate_action_id=22, amount_nok="20")
    expected = Decimal("86"), "ESTIMATED_NET", [c1, c2]
    row = dict(associated_receivable_nok="86", receivable_quality="ESTIMATED_NET",
               receivable_components_json=json.dumps([c1, c2]))
    assert audit.receivable_errors(row, expected, {21, 22}) == []
    assert audit.receivable_errors(dict(row, receivable_components_json=json.dumps([c1])), expected, {21, 22})
    assert audit.receivable_errors(dict(row, receivable_components_json=json.dumps([c1, c1, c2])), expected, {21, 22})
    assert audit.receivable_errors(row, (Decimal("0"), "NONE", []), {21, 22})
    clean = dict(associated_receivable_nok="0", receivable_quality="NONE",
                 receivable_components_json="[]")
    assert audit.receivable_errors(clean, (Decimal("0"), "NONE", []), {21, 22}) == []


class Repository:
    def __init__(self, *, cash="166", cumulative="66", duplicate=False):
        self.a = action()
        self.cash = cash
        self.cumulative = cumulative
        self.duplicate = duplicate

    async def all(self, sql, params):
        assert sql.lstrip().startswith("SELECT")
        if "FROM corporate_actions ca" in sql:
            return [self.a, dict(self.a, id=22)] if self.duplicate else [self.a]
        if "FROM nav_snapshots n" in sql:
            return [dict(day="2027-03-22", cash_estimate_nok=self.cash,
                         other_net_assets_nok="10", bemobi_value_nok="500",
                         nav_total_nok=str(Decimal(self.cash)+510),
                         associated_receivable_nok="0", receivable_quality="NONE",
                         receivable_components_json="[]", ona_nok="10",
                         cash_nok=self.cash, period_start_date="2027-02-28",
                         cumulative_known_movements_nok=self.cumulative)]
        if "WHERE corporate_action_id" in sql:
            return payments(self.a)
        if "FROM cash_movements" in sql:
            return payments(self.a)
        raise AssertionError(sql)


def test_automatic_reconciliation_and_stale_cash(monkeypatch):
    async def prepared(repository):
        return []

    async def expected(repository, day, actions):
        return Decimal("0"), "NONE", []

    monkeypatch.setattr(audit, "_receivable_actions", prepared)
    monkeypatch.setattr(audit, "_receivable_for_day", expected)
    def run(repository):
        return asyncio.run(audit.reconcile_bemobi_distributions(
            repository, target_date="2027-03-22", nav_date="2027-03-22"))
    assert run(Repository())["status"] == "ok"
    stale = run(Repository(cash="180", cumulative="80"))
    assert stale["status"] == "partial"
    assert {"date": "2027-03-22", "reason": "cash_cumulative"} in stale["failures"]
    assert run(Repository(duplicate=True))["status"] == "partial"
