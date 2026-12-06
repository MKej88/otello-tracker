from pathlib import Path
import sys
from datetime import date
import base64
import json
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from probe_b3_index_history import BASE, source_url, dates_from_payload

def matrix():
    return {"results": [{"day": day, **{f"rateValue{month}": None for month in range(1, 13)}} for day in range(1, 32)]}

def test_exact_source_and_allowlist():
    url = source_url("SMLL", 2025)
    assert url.startswith(BASE)
    assert json.loads(base64.b64decode(url[len(BASE):])) == {"language": "pt-br", "index": "SMLL", "year": "2025"}
    with pytest.raises(ValueError):
        source_url("unknown", 2025)

def test_matrix_and_cutoff():
    payload = matrix()
    payload["results"][1]["rateValue1"] = "123.456,78"
    payload["results"][2]["rateValue1"] = "123.000,00"
    assert dates_from_payload(payload, 2025, date(2025, 1, 2)) == {date(2025, 1, 2)}

@pytest.mark.parametrize("bad", ["0,00", "NaN", "1.23", "-2,00", 123])
def test_invalid_levels(bad):
    payload = matrix()
    payload["results"][1]["rateValue1"] = bad
    with pytest.raises(ValueError):
        dates_from_payload(payload, 2025, date(2025, 12, 31))

def test_duplicate_and_future_rejected():
    payload = matrix()
    payload["results"][1]["rateValue1"] = "123,45"
    payload["results"][2]["day"] = 2
    with pytest.raises(ValueError):
        dates_from_payload(payload, 2025, date(2025, 12, 31))
    payload = matrix()
    payload["results"][5]["rateValue1"] = "123,45"
    with pytest.raises(ValueError):
        dates_from_payload(payload, 2025, date(2025, 1, 2))
