from app.history_events import build_history_events, classify_buyback_lifecycle
from src.history_events import build_history_events as worker_history_events


def test_lifecycle_extracts_exact_start_and_completion_not_weekly_status():
    assert classify_buyback_lifecycle("Initiation of Share Buyback Program", "") == {"kind": "START"}
    assert classify_buyback_lifecycle("Otello Corporation", "The board has decided to initiate a buyback program") == {"kind": "START"}
    assert classify_buyback_lifecycle("Initiation of Share Buyback Programme", "") == {"kind": "START"}
    assert not classify_buyback_lifecycle("Share buyback program status", "Reference to notice announcing the initiation of the share buyback program")
    assert not classify_buyback_lifecycle("Update of share buyback program", "maximum number of shares that can be purchased under this buyback program is 3,689,541")
    assert classify_buyback_lifecycle("Share buyback program status", "Reference to notice from 7 April 2025 announcing the initiation of the share buyback program. The maximum number of shares that can be purchased under this buyback program is 3,689,541, all of which have now been purchased.") == {
        "kind": "COMPLETED", "max_shares": 3689541, "program_start": "2025-04-07"
    }


def test_history_events_use_announcements_and_actual_exhaustion_not_deadlines():
    programs = [
        {"id": 1, "start_date": "2025-01-02", "end_date": "2025-06-01", "max_shares": 100, "url": "https://newsweb.oslobors.no/message/1"},
        {"id": 2, "start_date": "2026-01-02", "end_date": "2026-02-02", "max_shares": 200, "url": "https://live.euronext.com/a"},
    ]
    announcements = [
        {"id": 10, "title": "Initiation of Share Buyback Program", "published_at": "2025-01-02T08:00:00Z", "url": "https://newsweb.oslobors.no/message/start"},
        {"id": 11, "title": "Share buyback program status", "published_at": "2025-02-03", "url": "https://newsweb.oslobors.no/message/status"},
    ]
    purchases = [
        {"id": 20, "program_id": 1, "trade_date": "2025-02-07", "published_at": "2025-02-10", "cumulative_program_shares": 100, "url": "https://live.euronext.com/end"},
        {"id": 21, "program_id": 2, "trade_date": "2026-01-30", "published_at": "2026-02-02", "cumulative_program_shares": 190, "url": "https://live.euronext.com/partial"},
    ]
    reports = [
        {"fact_key": "2Q26", "published_date": "2026-08-11", "source_url": "https://ri.bemobi.com.br/results"},
        {"fact_key": "3Q25", "published_date": "2025-10-29", "source_url": "https://broker.example.com/a"},
    ]
    kwargs = dict(as_of_date="2026-12-05", announcements=announcements, purchases=purchases)
    result = build_history_events(programs, reports, **kwargs)
    assert result == worker_history_events(programs, reports, **kwargs)
    assert [e["id"] for e in result["events"]] == [
        "buyback-start-2025-01-02", "buyback-end-1", "buyback-start-2026-01-02", "bemobi-report-2Q26"
    ]
    assert result["events"][0]["url"].endswith("/start")
    assert result["events"][1]["date"] == "2025-02-10"
    assert result["events"][1]["category"] == "Programslutt"
    assert result["missing_program_ends"] == 1


def test_explicit_completion_statement_works_even_without_purchase_ledger():
    result = build_history_events([], [], as_of_date="2026-12-05", announcements=[
        {"id": 30, "title": "Share buyback program status", "published_at": "2026-10-01T10:00:00Z",
         "url": "https://newsweb.oslobors.no/message/end",
         "metadata_json": '{"buyback_lifecycle":{"kind":"COMPLETED","max_shares":3689541}}'}
    ])
    assert len(result["events"]) == 1
    assert result["events"][0]["category"] == "Programslutt"
    assert result["events"][0]["date"] == "2026-10-01"


def test_program_history_uses_last_cumulative_report_not_sum_and_confirmed_completion():
    programs = [
        {"id": 1, "start_date": "2025-01-02", "end_date": "2025-06-01", "status": "COMPLETED", "max_shares": 100, "url": "https://newsweb.oslobors.no/start"},
        {"id": 2, "start_date": "2026-01-02", "end_date": "2026-06-01", "status": "ACTIVE", "max_shares": 200, "url": "https://newsweb.oslobors.no/start2"},
    ]
    purchases = [
        {"id": 1, "program_id": 1, "trade_date": "2025-02-01", "published_at": "2025-02-02", "cumulative_program_shares": 40, "cumulative_program_amount_nok": "600", "url": "https://newsweb.oslobors.no/week1"},
        {"id": 2, "program_id": 1, "trade_date": "2025-02-08", "published_at": "2025-02-09", "cumulative_program_shares": 100, "cumulative_program_amount_nok": "1600", "url": "https://newsweb.oslobors.no/week2"},
        {"id": 3, "program_id": 2, "trade_date": "2026-02-01", "published_at": "2026-02-02", "cumulative_program_shares": 100, "url": "https://newsweb.oslobors.no/week3"},
    ]
    args = dict(as_of_date="2026-12-05", purchases=purchases)
    result = build_history_events(programs, [], **args)
    assert result == worker_history_events(programs, [], **args)
    newer, older = result["buyback_programs"]
    assert newer["state"] == "CLOSED_UNCONFIRMED"
    assert newer["completion_date"] is None
    assert newer["cash_spent_nok"] is None
    assert older["state"] == "CONFIRMED_COMPLETE"
    assert older["completion_date"] == "2025-02-09"
    assert older["purchased_shares"] == 100
    assert older["cash_spent_nok"] == "1600"
    assert older["average_price_nok"] == "16.0000"


def test_completion_reconciles_partial_ledger_and_never_reuses_partial_cash():
    programs=[{"id":1,"start_date":"2025-01-02","max_shares":200,"status":"ACTIVE","url":"https://newsweb.oslobors.no/start"}]
    purchases=[{"id":2,"program_id":1,"trade_date":"2025-02-07","published_at":"2025-02-08","cumulative_program_shares":90,"cumulative_program_amount_nok":"900","url":"https://newsweb.oslobors.no/partial"}]
    announcements=[{"id":3,"published_at":"2025-02-10","url":"https://newsweb.oslobors.no/end","metadata_json":'{"buyback_lifecycle":{"kind":"COMPLETED","max_shares":100,"program_start":"2025-01-02"}}'}]
    args=dict(as_of_date="2026-12-05",purchases=purchases,announcements=announcements)
    r=build_history_events(programs,[],**args)
    assert r==worker_history_events(programs,[],**args)
    row=r["buyback_programs"][0]
    assert row["state"]=="CONFIRMED_COMPLETE"
    assert row["purchased_shares"]==row["max_shares"]==100
    assert row["progress_pct"]==100
    assert row["cash_spent_nok"] is None and row["average_price_nok"] is None
    assert row["source_url"].endswith("/end")


def test_reviewed_final_statements_distinguish_completed_and_expired():
    programs=[{"id":1,"start_date":"2025-09-22","max_shares":3689541,"status":"ACTIVE"},
              {"id":2,"start_date":"2026-02-09","max_shares":3689541,"status":"ACTIVE"}]
    result=build_history_events(programs,[],as_of_date="2026-12-05")
    assert result==worker_history_events(programs,[],as_of_date="2026-12-05")
    expired, completed=result["buyback_programs"]
    assert completed["state"]=="CONFIRMED_COMPLETE"
    assert completed["progress_pct"]==100
    assert completed["cash_spent_nok"]=="63202901"
    assert expired["state"]=="CONFIRMED_EXPIRED"
    assert expired["purchased_shares"]==1497463
    assert expired["completion_date"] is None
    assert expired["closure_date"]=="2026-06-06"
    assert expired["progress_pct"]<41
    assert build_history_events(programs,[],as_of_date="2026-02-02")["buyback_programs"][0]["state"]!="CONFIRMED_COMPLETE"


def test_nearly_exhausted_program_does_not_round_to_full():
    programs=[{"id":1,"start_date":"2024-07-22","max_shares":4554986,"status":"ACTIVE","url":"https://live.euronext.com/start"},
              {"id":2,"start_date":"2025-02-03","max_shares":866690,"url":"https://live.euronext.com/new"}]
    purchases=[{"id":3,"program_id":1,"trade_date":"2025-01-17","published_at":"2025-01-18","cumulative_program_shares":4554896,"url":"https://live.euronext.com/last"}]
    row=build_history_events(programs,[],as_of_date="2026-12-05",purchases=purchases)["buyback_programs"][-1]
    assert row["state"]=="CLOSED_UNCONFIRMED"
    assert row["progress_pct"]<100
