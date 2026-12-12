import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from probe_brazil_cds import screen_candidate


def candidate():
    return {
        "Underlying Asset Name": "Federative Republic of Brazil",
        "Product name": "Credit Default Swap",
        "Action type": "NEWT",
        "Event type": "TRAD",
        "Package indicator": "false",
        "Non-standardized term indicator": "false",
        "Execution Timestamp": "2026-12-10T14:10:00Z",
        "Spread-Leg 1": "0.015",
        "Spread notation-Leg 1": "3",
    }


def test_spread_screen():
    row = candidate()
    assert screen_candidate(row, "2026-12-10") == "rate_spread_candidate"
    assert screen_candidate({**row, "Spread-Leg 1": "150", "Spread notation-Leg 1": "4"},
                            "2026-12-10") == "rate_spread_candidate"
    for field, value, reason in [
        ("Underlying Asset Name", "Bank of Brazil", "identity_unconfirmed"),
        ("Product name", "CDS index", "product_unconfirmed"),
        ("Action type", "CORR", "not_new_trade"),
        ("Package indicator", "", "package_or_unknown"),
        ("Non-standardized term indicator", "true", "nonstandard_or_unknown"),
        ("Execution Timestamp", "2026-12-09T14:10:00Z", "execution_date_mismatch"),
        ("Spread notation-Leg 1", "1", "spread_notation_unqualified"),
        ("Spread-Leg 1", "NaN", "spread_outside_screen"),
        ("Spread-Leg 1", "", "missing_or_ambiguous_spread"),
    ]:
        assert screen_candidate({**row, field: value}, "2026-12-10") == reason


def test_coupon_does_not_count_as_spread():
    row = {**candidate(), "Spread-Leg 1": "", "Fixed rate-Leg 1": "0.01"}
    assert screen_candidate(row, "2026-12-10") == "missing_or_ambiguous_spread"


def test_lineage_excludes_referenced_and_duplicate_records_and_separates_contracts():
    from probe_brazil_cds import LineageScreen
    screen = LineageScreen()
    def add(identity, day, upi="product-a", expiry="2031-12-20", original=""):
        row = {"Dissemination Identifier": identity, "Original Dissemination Identifier": original,
               "Unique Product Identifier": upi, "Expiration Date": expiry}
        screen.observe(row)
        screen.candidate(row, day)
    add("a", "2026-12-07")
    add("b", "2026-12-08")
    add("c", "2026-12-08")
    add("d", "2026-12-07", expiry="2031-06-20")
    add("e", "2026-12-07")
    add("f", "2026-12-07")
    add("g", "2026-12-07", upi="")
    add("h", "2026-12-07", original="old")
    screen.observe({"Dissemination Identifier": "later", "Original Dissemination Identifier": "e"})
    screen.observe({"Dissemination Identifier": "f"})
    result = screen.summary(["2026-12-07", "2026-12-08"])
    assert result["remaining_candidates"] == 4
    assert result["exact_upi_expiry_groups"] == 2
    assert result["best_single_contract_days"] == 2
    assert result["best_single_contract_days_ge2"] == 1
    assert result["best_single_contract_days_ge3"] == 0
    assert result["excluded"] == {"referenced_by_later_or_linked_event": 1,
                                   "duplicate_dissemination_id": 1, "missing_upi": 1,
                                   "missing_or_linked_identity": 1}
    assert "product-a" not in str(result)
    screen.complete_schema = False
    assert screen.summary(["2026-12-07", "2026-12-08"])["remaining_candidates"] == 0


def test_isda_roll_boundary_and_year():
    from datetime import date
    from probe_brazil_cds import expected_on_run_expiry
    for day, expiry in [
        ("2026-01-01", "2030-12-20"), ("2026-03-19", "2030-12-20"),
        ("2026-03-20", "2031-06-20"), ("2026-09-19", "2031-06-20"),
        ("2026-09-20", "2031-12-20"), ("2026-12-11", "2031-12-20"),
        ("2027-01-01", "2031-12-20"),
    ]:
        assert expected_on_run_expiry(date.fromisoformat(day)).isoformat() == expiry


def test_price_evidence_is_not_a_conventional_spread_calculation():
    from probe_brazil_cds import price_evidence
    row = {**candidate(), "Fixed rate-Leg 1": "0.01", "Other payment type": "UFRO"}
    assert price_evidence(row) == ("differs_from_coupon", True)
    assert price_evidence({**row, "Spread-Leg 1": "0.01"}) == ("equals_coupon", True)
    assert price_evidence({**row, "Fixed rate-Leg 1": ""}) == ("no_usable_coupon", True)


def test_roll_summary_does_not_mix_off_run_maturities_or_products():
    from probe_brazil_cds import LineageScreen
    screen = LineageScreen()
    for identity, day, upi, expiry in [
        ("a", "2026-09-18", "product-a", "2031-06-20"),
        ("b", "2026-09-21", "product-a", "2031-12-20"),
        ("c", "2026-09-21", "product-b", "2031-12-20"),
        ("d", "2026-09-22", "product-a", "2031-12-20"),
        ("e", "2026-09-22", "product-a", "2031-06-20"),
    ]:
        row = {**candidate(), "Dissemination Identifier": identity, "Unique Product Identifier": upi,
               "Expiration Date": expiry}
        screen.observe(row)
        screen.candidate(row, day)
    result = screen.summary(["2026-09-18", "2026-09-21", "2026-09-22"])
    assert result["on_run_screen"][0]["best_contract_weekdays"] == 1
    assert result["on_run_screen"][1] == {
        "expected_expiry": "2031-12-20", "weekday_dates": 2, "distinct_upis": 2,
        "best_contract_weekdays": 2, "best_contract_weekdays_ge2": 0,
        "best_contract_observations": 2,
    }
    assert result["on_run_price_evidence"] == {"no_usable_coupon": 4}
