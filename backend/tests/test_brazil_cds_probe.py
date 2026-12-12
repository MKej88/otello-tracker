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
