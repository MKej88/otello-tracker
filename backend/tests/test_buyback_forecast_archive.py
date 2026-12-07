import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.buybacks.forecast_archive import archive_window, prepare_archive, archive_comparison, INSERT_FORECAST, add_reconstructed_history
from src.buyback_forecast_archive import archive_comparison as worker_comparison, prepare_archive as worker_prepare, add_reconstructed_history as worker_add_history

UTC=timezone.utc
def stamp(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)

def forecast():
    return {"ready":True,"status":"OK","forecast_basis":"FRIDAY_CLOSE_WEEKLY","forecast_as_of_date":"2026-12-04",
            "methodology_version":"test","program":{"external_id":"program-a","remaining_shares":1000},
            "forecast_week":{"from":"2026-12-07","to":"2026-12-11","expected_trading_days":5,
                             "trading_dates":["2026-12-07","2026-12-08","2026-12-09","2026-12-10","2026-12-11"]},
            "price_model":{"state":"OPEN"},"estimate":{"low_shares":50,"base_case_shares":100,"high_shares":150}}

def test_capture_window_and_validity():
    now=stamp("2026-12-05T12:00:00")
    p=forecast()
    assert prepare_archive(p,now)==worker_prepare(p,now)
    assert prepare_archive(p,now) is not None
    assert archive_window(stamp("2026-12-07T07:44:00"))
    assert archive_window(stamp("2026-12-07T07:45:00")) is None
    assert prepare_archive(p,stamp("2026-12-08T12:00:00")) is None
    assert prepare_archive({**p,"awaiting_program_update":True},now) is None
    assert prepare_archive({**p,"ready":False},now) is None

def test_sql_insert_does_not_overwrite_or_insert_after_cutoff():
    root=Path(__file__).resolve().parents[2]
    connection=sqlite3.connect(":memory:")
    connection.executescript((root/"cloudflare/migrations/0046_buyback_forecast_archive.sql").read_text())
    values=("2099-01-05","2099-01-09","a","2099-01-02","v","2099-01-05T07:45:00+00:00","first","2099-01-05T07:45:00+00:00")
    connection.execute(INSERT_FORECAST,values)
    connection.execute(INSERT_FORECAST,(*values[:6],"replacement",values[7]))
    assert connection.execute("SELECT payload_json FROM buyback_forecast_archive").fetchall()==[("first",)]
    connection.execute(INSERT_FORECAST,("2000-01-03","2000-01-07","b","1999-12-31","v","2000-01-03T07:45:00+00:00","late","2000-01-03T07:45:00+00:00"))
    assert connection.execute("SELECT COUNT(*) FROM buyback_forecast_archive").fetchone()[0]==1

def test_only_full_official_report_scores_archived_forecast():
    p=forecast()
    saved={"week_start":"2026-12-07","week_end":"2026-12-11","program_external_id":"program-a","forecast_as_of_date":"2026-12-04","methodology_version":"test","captured_at":"2026-12-05T12:00:00Z","cutoff_at":"2026-12-07T07:45:00Z","payload_json":json.dumps(p)}
    actual={"week_start":"2026-12-07","period_start":"2026-12-07","trade_date":"2026-12-11","shares":80,"published_at":"2026-12-12T12:00:00Z","url":"https://newsweb.oslobors.no/message/1"}
    now=stamp("2026-12-13T12:00:00")
    result=archive_comparison([saved],[actual],now=now)
    assert result==worker_comparison([saved],[actual],now=now)
    assert result["metrics"]["wmape_pct"]==25
    assert result["weeks"][0]["within_range"] is True
    assert archive_comparison([saved],[{**actual,"trade_date":"2026-12-10"}],now=now)["weeks"][0]["actual_shares"] is None
    assert archive_comparison([saved],[],now=now)["metrics"]["matched_weeks"]==0
    assert archive_comparison([saved],[actual,{**actual,"shares":90}],now=now)["weeks"][0]["state"]=="AMBIGUOUS"

def test_reconstructed_history_is_frozen_separate_and_unscored():
    p=forecast()
    p["recent_program_weeks"]=[
        {"period_start":"2026-10-21","period_end":"2026-10-23","actual_shares":61100,"walk_forward_prediction_shares":46720.2},
        {"period_start":"2026-11-23","period_end":"2026-11-27","actual_shares":149400,"walk_forward_prediction_shares":168958.1},
        {"period_start":"2026-12-07","period_end":"2026-12-11","actual_shares":20,"walk_forward_prediction_shares":30},
        {"period_start":"2026-11-16","period_end":"2026-11-20","actual_shares":180000,"walk_forward_prediction_shares":"invalid"},
    ]
    saved={"week_start":"2026-12-07","week_end":"2026-12-11","program_external_id":"program-a","forecast_as_of_date":"2026-12-04","methodology_version":"test","captured_at":"2026-12-05T12:00:00Z","cutoff_at":"2026-12-07T07:45:00Z","payload_json":json.dumps(p)}
    now=stamp("2026-12-13T12:00:00")
    actual={"week_start":"2026-12-07","period_start":"2026-12-07","trade_date":"2026-12-11","shares":80,"published_at":"2026-12-12T12:00:00Z","url":"https://newsweb.oslobors.no/message/1"}
    baseline=archive_comparison([saved],[actual],now=now)
    result=add_reconstructed_history(dict(baseline),saved,now=now)
    assert result==worker_add_history(dict(baseline),saved,now=now)
    assert result["metrics"]==baseline["metrics"]
    assert result["weeks"]==baseline["weeks"]
    rows=result["reconstructed_weeks"]
    assert [r["week_start"] for r in rows]==["2026-11-23","2026-10-21"]
    assert rows[0]["base_shares"]==168958
    assert rows[0]["error_shares"]==19558
    assert rows[1]["week_end"]=="2026-10-23"
    assert all(r["state"]=="RECONSTRUCTED" and r["captured_at"] is None and r["low_shares"] is None and r["high_shares"] is None and r["within_range"] is None for r in rows)
    assert add_reconstructed_history(dict(baseline),None,now=now)["reconstructed_weeks"]==[]
    assert add_reconstructed_history(dict(baseline),{**saved,"captured_at":saved["cutoff_at"]},now=now)["reconstructed_weeks"]==[]
