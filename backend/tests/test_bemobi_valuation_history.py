from pathlib import Path

from app.bemobi.valuation_history import valuation_history


ROOT = Path(__file__).resolve().parents[2]


def test_reference_and_worker_use_same_history_model():
    reference = ROOT / 'backend/app/bemobi/valuation_history.py'
    worker = ROOT / 'cloudflare/src/bemobi_valuation_history.py'
    assert reference.read_text(encoding='utf-8') == worker.read_text(encoding='utf-8')



def test_history_requires_known_dates_and_does_not_bridge_missing_quarters():
    quarters = [
        {"period": period, "_as_of_date": end, "_published_date": published, "_source_url": "source",
         "adjusted_net_income_mbrl": 10, "adjusted_ebitda_mbrl": 20, "adjusted_cash_generation_mbrl": 15}
        for period, end, published in [
            ("3Q25", "2025-09-30", "2025-11-01"), ("4Q25", "2025-12-31", "2026-02-01"),
            ("1Q26", "2026-03-31", "2026-05-01"), ("2Q26", "2026-06-30", "2026-08-11"),
        ]
    ]
    ownership = [{"_as_of_date": "2026-08-10", "_source_url": "source", "bemobi_total_shares": 100_000_000}]
    anchors = [{"period": "2Q26", "_as_of_date": "2026-06-30", "_published_date": "2026-08-11", "_source_url": "source", "net_debt_mbrl": -50}]
    prices = [{"trading_date": d, "price": 10} for d in ["2026-08-10", "2026-08-11", "2026-08-12", "2026-08-13"]]
    result = valuation_history(prices, quarters, ownership, anchors, "2026-08-13")
    assert [p["pe"] for p in result["points"]] == [None, None, 25, 25]
    assert result["points"][-1]["ev_ebitda"] == 950 / 80
    assert result["points"][-1]["fcf_yield"] == 6
    assert result["stats"]["pe"]["count"] == 2
    assert result["stats"]["pe"]["first_date"] == "2026-08-12"
    assert result["stats"]["pe"]["median"] == 25
    missing = valuation_history(prices, quarters[1:], ownership, anchors, "2026-08-13")
    assert all(p["pe"] is None for p in missing["points"])
    assert missing["stats"]["pe"]["median"] is None


def test_history_uses_no_future_or_undated_balance_anchor():
    prices = [{"trading_date": "2026-08-12", "price": 10}]
    result = valuation_history(prices, [], [], [], "2026-08-12")
    assert result["points"][0]["ev_ebitda"] is None
    assert result["stats"]["ev_ebitda"]["count"] == 0

def test_history_does_not_backfill_ownership_or_use_stale_share_count():
    quarters = [
        {"period": p, "_as_of_date": e, "_published_date": d, "_source_url": "source",
         "adjusted_net_income_mbrl": 10, "adjusted_ebitda_mbrl": 20, "adjusted_cash_generation_mbrl": 15}
        for p, e, d in [
            ("3Q25", "2025-09-30", "2025-11-01"), ("4Q25", "2025-12-31", "2026-02-01"),
            ("1Q26", "2026-03-31", "2026-05-01"), ("2Q26", "2026-06-30", "2026-08-11"),
        ]
    ]
    prices = [{"trading_date": d, "price": 10} for d in ["2026-08-12", "2026-08-13", "2027-03-01"]]
    ownership = [{"_as_of_date": "2026-08-12", "_source_url": "source", "bemobi_total_shares": 100_000_000}]
    result = valuation_history(prices, quarters, ownership, [], "2027-03-01")
    assert [p["pe"] for p in result["points"]] == [None, 25, None]
    assert all(p["ev_ebitda"] is None for p in result["points"])
