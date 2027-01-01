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


def test_cross_week_report_and_exhausted_program():
    from app.buybacks.forecast_archive import ACTUAL_QUERY
    from src.buyback_forecast_archive import ACTUAL_QUERY as worker_query
    assert ACTUAL_QUERY == worker_query
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE buyback_forecast_archive(week_start,week_end,program_external_id);
        INSERT INTO buyback_forecast_archive VALUES ('2026-12-07','2026-12-11','a'),('2026-12-14','2026-12-18','a');
        CREATE TABLE buyback_programs(id,external_program_id,max_shares);
        INSERT INTO buyback_programs VALUES(1,'a',2192046);
        CREATE TABLE buybacks(id,program_id,period_start,trade_date,shares,cumulative_program_shares,source_document_id);
        INSERT INTO buybacks VALUES(1,1,'2026-12-07','2026-12-14',156934,2192046,1);
        CREATE TABLE sources(id,code);
        INSERT INTO sources VALUES(1,'NEWSWEB');
        CREATE TABLE source_documents(id,source_id,external_id,published_at,url,metadata_json);
        INSERT INTO source_documents VALUES(1,1,'newsweb-message:688954','2026-12-14T20:02:35Z',
            'https://newsweb.oslobors.no/message/688954','{}');
        CREATE TABLE buyback_daily_transactions(weekly_buyback_id,trade_date,shares,quality);
    """)
    archives = []
    for start, base in [(7,145293),(14,141566)]:
        payload = forecast()
        payload["forecast_week"]["trading_dates"] = [f"2026-12-{n:02}" for n in range(start,start+5)]
        payload["estimate"]["base_case_shares"] = base
        archives.append(dict(week_start=f"2026-12-{start:02}",week_end=f"2026-12-{start+4}",
            captured_at=f"2026-12-{start-2:02}T12:00:00Z",cutoff_at=f"2026-12-{start:02}T07:45:00Z",
            program_external_id="a",forecast_as_of_date="2026-12-04",methodology_version="test",
            payload_json=json.dumps(payload)))

    def compare():
        reports = [dict(r) for r in db.execute(ACTUAL_QUERY)]
        now = stamp("2026-12-20T12:00:00")
        result = archive_comparison(archives,reports,now=now)
        assert result == worker_comparison(archives,reports,now=now)
        return result["weeks"]

    first, last = compare()
    assert (first["actual_shares"],last["actual_shares"]) == (148700,8234)
    assert (first["error_shares"],last["error_shares"]) == (-3407,133332)
    assert last["completion_date"] == "2026-12-14" and "completion_date" not in first
    db.execute("UPDATE source_documents SET external_id='other',url='https://newsweb.oslobors.no/message/2'")
    assert all(r["combined_report"]["shares"] == 156934 and r["actual_shares"] is None for r in compare())
    db.execute("INSERT INTO buyback_daily_transactions VALUES(1,'2026-12-14',8234,'CONFIRMED')")
    assert all(r["actual_shares"] is None for r in compare())
    db.execute("INSERT INTO buyback_daily_transactions VALUES(1,'2026-12-08',148700,'CONFIRMED')")
    assert [r["actual_shares"] for r in compare()] == [148700,8234]
    db.execute("UPDATE buyback_programs SET max_shares=3000000")
    assert compare()[1]["actual_shares"] is None
    db.execute("UPDATE buyback_daily_transactions SET quality='REQUIRES_REVIEW'")
    assert compare()[0]["actual_shares"] is None
    db.close()
