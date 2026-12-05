from app.history_events import build_history_events
from src.history_events import build_history_events as worker_history_events


def test_history_events_use_only_official_program_dates_and_bemobi_results():
    programs = [
        {"id": 1, "start_date": "2025-01-02", "end_date": "2025-06-01", "status": "COMPLETED", "url": "https://newsweb.oslobors.no/message/1"},
        {"id": 2, "start_date": "2026-01-02", "end_date": None, "url": "https://live.euronext.com/a"},
        {"id": 3, "start_date": "2026-02-02", "end_date": "2027-01-01", "url": "https://live.euronext.com/b"},
        {"id": 4, "start_date": "2026-03-01", "url": "https://example.com/unsupported"},
    ]
    reports = [
        {"fact_key": "2Q26", "published_date": "2026-08-11", "source_url": "https://ri.bemobi.com.br/results"},
        {"fact_key": "3Q25", "published_date": "2025-10-29", "source_url": "https://broker.example.com/a"},
        {"fact_key": "FY25", "published_date": "2026-02-01", "source_url": "https://www.gov.br/cvm"},
        {"fact_key": "4Q26", "published_date": "2027-02-01", "source_url": "https://ri.bemobi.com.br/results"},
    ]
    result = build_history_events(programs, reports, as_of_date="2026-12-05")
    assert result == worker_history_events(programs, reports, as_of_date="2026-12-05")
    assert [e["id"] for e in result["events"]] == [
        "buyback-start-1", "buyback-end-1", "buyback-start-2", "buyback-start-3", "bemobi-report-2Q26"
    ]
    assert result["missing_program_ends"] == 1
    assert result["events"][1]["category"] == "Oppgitt programslutt"
