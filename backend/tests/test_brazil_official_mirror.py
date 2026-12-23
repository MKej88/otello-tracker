from datetime import UTC, datetime, timedelta
from pathlib import Path
import copy
import json
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cloudflare/src"))
sys.path.insert(0, str(ROOT / "tools"))
import brazil_official_mirror as mirror
import refresh_brazil_official_mirror as collector

NOW = datetime(2026,12,2,16,tzinfo=UTC)


def focus(ref):
    return {"ready":True, "focus_meta":{"ref_date":ref,"current_year":2026},
            "values":{k:{str(y):{"median":5.0,"survey_date":ref} for y in (2026,2027)}
                      for k in mirror.FOCUS_KEYS}}


def payload():
    return {"schema":1, "fetched_at":NOW.isoformat(),"as_of_date":"2026-12-02",
            "metrics":{k:{"key":k,"source":"Banco Central do Brasil / SGS",
                          "source_url":f"https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados?formato=json",
                          "date":"2026-12-01","value":5.0,
                          "series":[{"date":"2026-11-30","value":5.0},{"date":"2026-12-01","value":5.0}]}
                       for k,code in mirror.SERIES.items()},
            "focus":focus("2026-11-27"),"history":{"2026-11-20":focus("2026-11-20"),
                                                 "2026-10-28":focus("2026-10-28")}}


def test_fresh_complete_mirror_only():
    data = payload()
    assert mirror.validate(data,now=NOW,as_of_date="2026-12-02") is data
    assert not mirror.validate(data,now=NOW+timedelta(hours=37),as_of_date="2026-12-03")
    assert not mirror.validate(data,now=NOW-timedelta(seconds=1),as_of_date="2026-12-02")
    assert not mirror.validate(data,now=NOW,as_of_date="2026-12-01")
    for change in ("wrong_series","missing_history","future_focus","nan"):
        invalid = copy.deepcopy(data)
        if change == "wrong_series":
            invalid["metrics"]["ibc_services"]["source_url"] = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.29605/dados?formato=json"
        elif change == "missing_history":
            invalid["history"].pop("2026-10-28")
        elif change == "future_focus":
            invalid["focus"]["focus_meta"]["ref_date"] = "2026-12-03"
        else:
            invalid["metrics"]["selic"]["value"] = float("nan")
        assert mirror.validate(invalid,now=NOW,as_of_date="2026-12-02") is None


def test_direct_source_wins_and_cache_does_not_regress():
    data = payload()
    metrics = {"selic":{"date":"2026-12-02","value":7},
               "ibc_br":{"date":"2026-12-02","value":8}}
    statuses = {"selic":{"ready":True}, "ibc_br":{"ready":True,"live_ready":False,"fallback":True},
                "ipca_12m":{"ready":False,"http_status":403}}
    mirror.apply_metrics(metrics,statuses,data)
    assert metrics["selic"]["value"] == 7
    assert metrics["ibc_br"]["value"] == 8
    assert metrics["ipca_12m"]["value"] == 5
    assert statuses["ipca_12m"]["live_ready"] is False
    assert statuses["ipca_12m"]["http_status"] == 403
    assert statuses["ipca_12m"]["fallback_source"] == mirror.SOURCE
    assert statuses["ipca_12m"]["last_success_at"] == data["fetched_at"]


def test_conditional_gate_and_single_state_write():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT)")
    def query(sql, params):
        cur = db.execute(sql,params)
        if sql.strip().startswith("SELECT"):
            return {"results":[dict(row) for row in cur.fetchall()]}
        return {"meta":{"changes":cur.rowcount}}
    db.execute("INSERT INTO runtime_state VALUES(?,?,?)",(
        "brazil_sgs_http_diagnostics_v1",
        json.dumps({"generated_at":NOW.isoformat(),"sources":{"selic":{"http_status":403,"live_ready":False}}}),
        NOW.isoformat()))
    assert collector.needed(query,NOW)
    assert not collector.needed(query,NOW+timedelta(hours=7))
    collector.publish(query,payload(),NOW)
    collector.publish(query,payload(),NOW)
    rows = db.execute("SELECT key FROM runtime_state ORDER BY key").fetchall()
    assert [row["key"] for row in rows] == [mirror.STATE_KEY,"brazil_sgs_http_diagnostics_v1"]


def test_reserve_gate_skips_valid_same_day_and_renews_on_next_day():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT)")

    def query(sql, params):
        cur = db.execute(sql, params)
        if sql.strip().startswith("SELECT"):
            return {"results": [dict(row) for row in cur.fetchall()]}
        return {"meta": {"changes": cur.rowcount}}

    def denial(now):
        db.execute("INSERT OR REPLACE INTO runtime_state VALUES(?,?,?)", (
            "brazil_sgs_http_diagnostics_v1",
            json.dumps({"generated_at": now.isoformat(),
                        "sources": {"selic": {"http_status": 403, "live_ready": False}}}),
            now.isoformat()))

    denial(NOW)
    assert collector.needed(query, NOW)
    collector.publish(query, payload(), NOW)
    assert collector.reserve_current_today(query, NOW)
    assert not collector.needed(query, NOW + timedelta(hours=3))
    tomorrow = NOW + timedelta(days=1)
    denial(tomorrow)
    assert not collector.reserve_current_today(query, tomorrow)
    assert collector.needed(query, tomorrow)
    # Same-day reserve must be complete, not merely present.
    malformed = payload()
    malformed["metrics"].pop("selic")
    db.execute("UPDATE runtime_state SET value=? WHERE key=?",
               (json.dumps(malformed), mirror.STATE_KEY))
    denial(NOW)
    assert collector.needed(query, NOW)
    db.execute("UPDATE runtime_state SET value='invalid' WHERE key=?", (mirror.STATE_KEY,))
    assert collector.needed(query, NOW)
    db.execute("DELETE FROM runtime_state WHERE key='brazil_sgs_http_diagnostics_v1'")
    assert not collector.needed(query, NOW)


def test_reserve_only_accepts_the_explicit_current_selic_exception():
    data = payload()
    ref = data["focus"]["focus_meta"]["ref_date"]
    current = data["focus"]["values"]["selic"]["2026"]
    current.update(median=None, unavailable=True)
    assert mirror.validate(data, now=NOW, as_of_date="2026-12-02") is data

    for invalid in (
        {"median": None, "survey_date": ref},
        {"median": 13.75, "survey_date": "2026-11-26"},
        {"median": float("inf"), "survey_date": ref},
    ):
        mixed = copy.deepcopy(data)
        mixed["focus"]["values"]["selic"]["2027"] = invalid
        assert mirror.validate(mixed, now=NOW, as_of_date="2026-12-02") is None

    # A prior calendar year's reserve remains tied to its original forecast years.
    rollover = copy.deepcopy(data)
    rollover.update(as_of_date="2026-12-31", fetched_at="2027-01-01T02:30:00+00:00")
    assert mirror.validate(rollover, now=datetime(2027, 1, 1, 4, tzinfo=UTC), as_of_date="2027-01-01") is None
