from datetime import UTC, datetime
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from diagnose_brazil_market import summarize, PERIODS

NOW = datetime(2026, 12, 6, 12, tzinfo=UTC)

def sample():
    return {"ready": True, "source": "B3", "stale": False, "end_date": "2026-12-04",
            "as_of_date": "2026-12-05", "fetched_at": "2026-12-06T11:00:00+00:00",
            "periods": {key: {"start_date": "2026-12-03", "BMOB3": 10, "IBOV": 2,
                             "SMLL": 3, "BRL_NOK": -10, "BMOB3_NOK": -1,
                             "BMOB3_minus_IBOV_pp": 8, "BMOB3_minus_SMLL_pp": 7}
                        for key in PERIODS}}

def test_pending_and_ready():
    assert summarize({"ready": False}, NOW)["status"] == "PENDING"
    assert summarize(sample(), NOW)["status"] == "OK"

def test_partial_and_invalid():
    payload = sample()
    payload["periods"]["1d"]["BRL_NOK"] = None
    payload["periods"]["1d"]["BMOB3_NOK"] = None
    assert summarize(payload, NOW)["missing"] == {"1d": ["BRL_NOK", "BMOB3_NOK"]}
    payload = sample()
    payload["periods"]["1d"]["BMOB3_NOK"] = 12
    with pytest.raises(ValueError):
        summarize(payload, NOW)
    payload = sample()
    payload["end_date"] = "2026-12-07"
    with pytest.raises(ValueError):
        summarize(payload, NOW)
