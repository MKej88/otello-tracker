from datetime import date
from pathlib import Path
import io
import json
import sqlite3
import sys
import urllib.error
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import diagnose_brazil_sources as diagnostic


def test_bounded_official_urls():
    requests = dict(diagnostic.requests_for(date(2026,12,2)))
    assert len(requests) == 12
    assert requests["ibc_services:last18"].endswith("29606/dados/ultimos/18?formato=json")
    window = urllib.parse.parse_qs(urllib.parse.urlsplit(requests["selic:window"]).query)
    assert window["dataFinal"] == ["02/12/2026"]
    focus = requests["focus:Selic"]
    assert "+" not in focus and "%20" in focus


def test_stored_query_only_extracts_bounded_fields():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE runtime_state(key TEXT,value TEXT,updated_at TEXT)")
    db.execute("INSERT INTO runtime_state VALUES(?,?,?)", (
        "brazil_sgs_http_diagnostics_v1",
        json.dumps({"sources":{"selic":{"live_ready":False,"http_status":503,
                                      "error_kind":"upstream_http_error","error":"private body"}}}),
        "2026-12-02T15:30:00Z"))
    db.execute("INSERT INTO runtime_state VALUES(?,?,?)", (
        "brazil_dashboard_snapshot_v1",json.dumps({"source_status":{"focus":{"fallback":True}}}),
        "2026-12-02T15:30:00Z"))
    rows = [diagnostic.safe_row(dict(row)) for row in db.execute(diagnostic.SQL)]
    assert len(rows) == 2
    assert rows[0]["http_status"] == 503 and rows[0]["live_ready"] == 0
    assert rows[1]["fallback"] == 1
    assert "private body" not in json.dumps(rows)
    db.execute("UPDATE runtime_state SET value='invalid'")
    assert not db.execute(diagnostic.SQL).fetchall()


def test_probe_reports_only_shape_and_status():
    class Response(io.BytesIO):
        status = 200

    url = "https://api.bcb.gov.br/example"
    def run(body):
        return diagnostic.probe("selic:window",url,lambda request, timeout:Response(body))
    assert run(b"[]")["outcome"] == "empty_rows"
    assert run(b'[{"data":"01/12/2026","valor":"13.75"}]')["rows"] == 1
    assert run(b"private response")["outcome"] == "invalid_json"
    assert "private response" not in json.dumps(run(b"private response"))
    def denied(*args, **kwargs):
        raise urllib.error.HTTPError(url,403,"private body",{},None)
    assert diagnostic.probe("selic:window",url,denied) == {
        "source":"selic:window","http_status":403,"outcome":"http_error"}


def test_distinguish_snapshot_provenance_from_reserve_availability():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE runtime_state(key TEXT,value TEXT,updated_at TEXT)")
    stamp = "2026-12-03T17:30:00Z"
    source = "BCB_GITHUB_MIRROR"
    snapshot = {
        "generated_at": stamp, "as_of_date": "2026-12-03",
        "source_status": {
            "selic": {"ready": True, "live_ready": False, "fallback": True,
                      "fallback_source": source, "date": "2026-12-02"},
            "focus": {"fallback": True, "fallback_source": source,
                      "survey_date": "2026-11-27"},
            "focus_trend": {"fallback": True, "fallback_source": source},
            "ipca_12m": {"fallback_source": "private-token"},
        },
        "focus": {"data_source": source},
        "focus_trend": {"comparisons": {
            "7d": {"ref_date": "2026-11-20"}, "30d": {"ref_date": "2026-10-28"},
        }},
    }
    reserve = {"fetched_at": "2026-12-03T16:00:00Z",
               "as_of_date": "2026-12-03", "metrics": {
                   "selic": {"date": "2026-12-02", "private": "secret"}},
               "focus": {"focus_meta": {"ref_date": "2026-11-27"}}}
    db.executemany("INSERT INTO runtime_state VALUES(?,?,?)", [
        ("brazil_dashboard_snapshot_v1", json.dumps(snapshot), stamp),
        ("brazil_official_bcb_mirror_v1", json.dumps(reserve), stamp),
    ])
    rows = {r["source"]: r for r in
            (diagnostic.safe_row(dict(row)) for row in db.execute(diagnostic.SQL))}
    assert rows["selic"]["fallback_source"] == source
    assert rows["selic"]["observation_date"] == "2026-12-02"
    assert rows["selic"]["generated_at"] == stamp
    assert rows["focus"]["focus_data_source"] == source
    assert rows["focus"]["survey_date"] == "2026-11-27"
    assert rows["focus_trend"]["focus_7d_ref"] == "2026-11-20"
    assert rows["focus_trend"]["focus_30d_ref"] == "2026-10-28"
    assert "fallback_source" not in rows["ipca_12m"]
    mirror = diagnostic.safe_row(dict(db.execute(diagnostic.MIRROR_SQL).fetchone()))
    assert mirror["selic_date"] == rows["selic"]["observation_date"]
    assert mirror["survey_date"] == rows["focus"]["survey_date"]
    assert mirror["fetched_at"] == "2026-12-03T16:00:00Z"
    assert "secret" not in json.dumps(mirror)
    db.execute("UPDATE runtime_state SET value='invalid'")
    assert not db.execute(diagnostic.MIRROR_SQL).fetchall()
    assert not db.execute(diagnostic.SQL).fetchall()
