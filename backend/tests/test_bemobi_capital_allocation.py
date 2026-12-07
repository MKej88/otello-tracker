from pathlib import Path

from app.bemobi.capital_allocation import capital_allocation

ROOT = Path(__file__).resolve().parents[2]


def row(key, kind, payment, gross="10000000", per="0.1", group=None, source="CVM"):
    return {"external_action_id": key, "action_type": kind, "payment_date": payment,
            "gross_total": gross, "gross_per_share": per, "component_group": group,
            "source_url": "https://example.test/notice", "source_code": source}


def test_capital_uses_payment_window_and_dedupes_components():
    rows = [
        row("old", "DIVIDEND", "2025-12-07"),
        row("a", "JCP", "2025-12-22", group="mixed"),
        row("b", "DIVIDEND", "2025-12-22", group="mixed"),
        row("aggregate", "DISTRIBUTION", "2025-12-22", "20000000", "0.2", "mixed"),
        row("c", "JCP", "2026-05-27"),
        row("c", "JCP", "2026-05-27"),
        row("future", "JCP", "2026-12-22"),
        row("unknown", "DIVIDEND", "2026-06-01", source="UNKNOWN"),
    ]
    result = capital_allocation(rows, "2026-12-07", 20, 100)
    assert result["ytd"]["gross_mbrl"] == 10
    assert result["ttm"]["gross_mbrl"] == 30
    assert result["ttm"]["by_type"]["JCP"]["gross_mbrl"] == 20
    assert result["ttm"]["by_type"]["DIVIDEND"]["gross_mbrl"] == 10
    assert result["ytd"]["by_type"]["DIVIDEND"]["gross_mbrl"] is None
    assert result["ttm"]["observed_yield_pct"] == 1.5
    assert result["observed_distribution_to_reported_ttm_pct"] == 30
    assert result["events"][0]["status"] == "SCHEDULED"
    assert result["buybacks"]["gross_mbrl"] is None


def test_missing_amounts_and_empty_data_never_present_zero_totals():
    result = capital_allocation([row("a", "JCP", "2026-05-27", gross=None)], "2026-12-07", None, 100)
    assert result["ttm"]["gross_mbrl"] is None
    assert result["observed_distribution_to_reported_ttm_pct"] is None
    assert result["ttm"]["observed_yield_pct"] is None
    assert capital_allocation([], "2026-12-07", 20, 100)["ttm"]["gross_mbrl"] is None
    assert not capital_allocation([], None, 20, 100)["ready"]


def test_reference_worker_parity():
    assert (ROOT / "backend/app/bemobi/capital_allocation.py").read_text() == (ROOT / "cloudflare/src/bemobi_capital_allocation.py").read_text()
