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


def test_reported_buybacks_aligned_to_quarter_end():
    def q(period, end, ytd, quarter):
        return {"period": period, "reported_share_buybacks_as_of_date": end,
                "reported_share_buybacks_ytd_mbrl": ytd, "reported_share_buybacks_mbrl": quarter,
                "reported_share_buybacks_quality": "CVM_OFFICIAL_DFC_CON",
                "reported_share_buybacks_source_url": "https://dados.cvm.gov.br/archive"}
    rows = [row("may", "JCP", "2026-05-27", "16000000"),
            row("aug", "JCP", "2026-08-28", "16000000"),
            row("nov", "JCP", "2026-11-30", "16000000"),
            row("dec", "DIVIDEND", "2025-12-22", "10000000")]
    quarters = [q("3Q25", "2025-09-30", 22.579, 0),
                q("4Q25", "2025-12-31", 30, 7.421),
                q("2Q26", "2026-06-30", 44.259, 44.259),
                q("3Q26", "2026-09-30", 44.259, 0)]
    result = capital_allocation(rows, "2026-12-07", 20, 100, quarters)
    assert result["ytd"]["gross_mbrl"] == 48
    b = result["buybacks"]
    assert b["as_of_date"] == "2026-09-30"
    assert b["gross_mbrl"] == 44.259
    assert b["ytd_total_mbrl"] == 76.259
    assert abs(b["ttm_gross_mbrl"] - 51.68) < 1e-9
    assert b["ttm_distributions_mbrl"] == 42
    assert b["quarters"][0]["gross_mbrl"] == 0
    missing = capital_allocation(rows, "2026-12-07", 20, 100, quarters[1:])
    assert missing["buybacks"]["ttm_total_mbrl"] is None
