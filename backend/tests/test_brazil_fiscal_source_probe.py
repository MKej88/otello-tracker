from datetime import date
from pathlib import Path
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from probe_brazil_fiscal_sources import parse_months, source_url

DAY = date(2026, 12, 6)

def rows():
    return [{"data": f"01/{month:02d}/{year}", "valor": "80.0"}
            for year in (2024, 2025, 2026) for month in range(1, 13)
            if date(2024, 10, 1) <= date(year, month, 1) <= date(2026, 10, 1)]

def test_months_and_signed_financing_need():
    data = rows()
    assert len(parse_months(data, DAY, "gross_debt")) == 25
    data[-1]["valor"] = "-0.5"
    assert parse_months(data, DAY, "primary_financing_need")[-1][1] == -0.5
    with pytest.raises(ValueError):
        parse_months(data, DAY, "gross_debt")
    assert "13762" in source_url("gross_debt", DAY)
    assert "5793" in source_url("primary_financing_need", DAY)

@pytest.mark.parametrize("mode", ["gap", "duplicate", "future", "nan", "stale"])
def test_bad_data(mode):
    data = rows()
    if mode == "gap":
        data.pop(5)
    elif mode == "duplicate":
        data[5] = data[4].copy()
    elif mode == "future":
        data[-1]["data"] = "01/01/2027"
    elif mode == "nan":
        data[-1]["valor"] = "NaN"
    else:
        data = [{"data": f"01/{month:02d}/{year}", "valor": "80"}
                for year in (2024, 2025, 2026) for month in range(1, 13)
                if date(2024, 10, 1) <= date(year, month, 1) <= date(2026, 8, 1)]
    with pytest.raises(ValueError):
        parse_months(data, DAY, "gross_debt")
