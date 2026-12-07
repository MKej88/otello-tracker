from pathlib import Path

from app.bemobi.result_surprise import build_result_surprise

ROOT = Path(__file__).resolve().parents[2]
REPORT = {"period": "3Q26", "published_date": "2026-11-12",
          "source_url": "https://example.test/report", "adjusted_net_revenue_mbrl": 240,
          "adjusted_ebitda_mbrl": 86, "adjusted_ebitda_margin_pct": 36,
          "adjusted_net_income_mbrl": 50}


def estimate(broker, metric, value, published, field="value_mbrl"):
    return {"broker": broker, "metric": metric, field: value, "published_date": published,
            "source_url": "https://example.test/preview"}


def test_latest_pre_report_broker_publication_and_metric_counts():
    old = estimate("XP", "adjusted_ebitda_mbrl", 75, "2026-10-20")
    new = estimate("XP", "adjusted_ebitda_mbrl", 80, "2026-11-01")
    btg = estimate("BTG", "adjusted_ebitda_mbrl", 84, "2026-11-05")
    margin = estimate("BTG", "ebitda_margin_pct", 34, "2026-11-05", "value_pct")
    result = build_result_surprise(REPORT, [{"period": "3Q26",
        "estimate_history": [{"date": "2026-10-25", "estimates": [old]},
                             {"date": "2026-11-06", "estimates": [new, btg, margin]}],
        "_as_of_date": "2026-11-15", "estimates": [
            estimate("XP", "adjusted_ebitda_mbrl", 90, "2026-11-12"),
            estimate("XP", "adjusted_net_income_mbrl", 51, "2026-11-13"),
        ]}], [])
    rows = {r["metric"]: r for r in result["rows"]}
    assert result["status"] == "READY"
    assert rows["adjusted_ebitda_mbrl"]["estimate"] == 82
    assert rows["adjusted_ebitda_mbrl"]["broker_count"] == 2
    assert rows["ebitda_margin_pct"]["deviation"] == 2
    assert rows["ebitda_margin_pct"]["deviation_unit"] == "pp"
    assert rows["adjusted_net_income_mbrl"]["estimate"] is None


def test_undated_observation_only_before_report_and_no_older_period_fallback():
    undated = estimate("XP", "revenue_mbrl", 230, None)
    result = build_result_surprise(REPORT, [
        {"period": "2Q26", "_as_of_date": "2026-08-01", "estimates": [undated]},
        {"period": "3Q26", "_as_of_date": "2026-11-12", "estimates": [undated]}
    ], [])
    assert result["status"] == "NO_VERIFIED_PREVIEW"
    assert result["rows"][0]["estimate"] is None
    result = build_result_surprise(REPORT, [{"period": "3Q26", "_as_of_date": "2026-11-11",
                                            "estimates": [undated]}], [])
    assert result["rows"][0]["estimate"] == 230
    assert result["rows"][0]["brokers"][0]["published_date"] is None


def test_beat_miss_requires_individual_preview_date_for_auto_rows():
    row = {"metric": "adjusted_ebitda_mbrl", "label": "Justert EBITDA", "estimate": 80, "actual": 86,
           "broker": "XP", "source_url": "https://example.test/preview"}
    fact = {"period": "3Q26", "published_date": "2026-11-12", "_quality": "AUTO_PREVIEW_VS_RESULT",
            "metrics": [row]}
    assert build_result_surprise(REPORT, [], [fact])["status"] == "NO_VERIFIED_PREVIEW"
    row["estimate_published_date"] = "2026-11-01"
    assert build_result_surprise(REPORT, [], [fact])["status"] == "READY"


def test_reference_and_worker_models_match():
    assert (ROOT / "backend/app/bemobi/result_surprise.py").read_text() == (ROOT / "cloudflare/src/bemobi_result_surprise.py").read_text()
