import asyncio
import json
import sqlite3
from datetime import datetime

import pytest

from market_status import market_status


class Repository:
    def __init__(self, jobs):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """CREATE TABLE job_runs (
               id INTEGER PRIMARY KEY, job_name TEXT, started_at TEXT,
               finished_at TEXT, metadata_json TEXT
               )"""
        )
        self.db.executemany(
            """INSERT INTO job_runs(job_name, started_at, finished_at, metadata_json)
               VALUES ('cloudflare_fast_refresh', ?, ?, ?)""",
            [(at, finished, json.dumps({"steps": steps})) for at, finished, steps in jobs],
        )

    async def all(self, sql, parameters):
        return [dict(row) for row in self.db.execute(sql, parameters)]


def status(at, *jobs):
    return asyncio.run(market_status(Repository(jobs), now=datetime.fromisoformat(at)))


def test_regular_trading_day_and_preopen():
    morning = status("2026-12-30T08:30:00+01:00")
    assert morning["oslo"] == {"state": "before_open", "shortened": False, "next_open_at": "2026-12-30T09:00+01:00"}
    assert morning["b3"]["next_open_at"] == "2026-12-30T14:00+01:00"
    assert morning["fx"]["state"] == "open"
    afternoon = status("2026-12-30T15:00:00+01:00")
    assert [market["state"] for market in afternoon.values()] == ["open", "open", "open"]
    assert afternoon["oslo"]["closes_at"] == "2026-12-30T16:30+01:00"
    assert afternoon["b3"]["closes_at"] == "2026-12-30T22:00+01:00"


@pytest.mark.parametrize("at,fx_state", [
    ("2026-12-31T15:00:00+01:00", "limited"),
    ("2027-01-01T15:00:00+01:00", "limited"),
    ("2027-01-02T15:00:00+01:00", "closed"),
])
def test_year_end_and_weekend_have_independent_status(at, fx_state):
    result = status(at)
    expected = "closed" if "01-02" in at else "closed_today"
    assert result["oslo"]["state"] == result["b3"]["state"] == expected
    assert result["oslo"]["next_open_at"] == "2027-01-04T09:00+01:00"
    assert result["b3"]["next_open_at"] == "2027-01-04T14:00+01:00"
    assert result["fx"]["state"] == fx_state
    if fx_state == "closed":
        assert result["fx"]["next_open_at"] == "2027-01-03T23:00+01:00"


def test_norwegian_holiday_does_not_close_b3_or_fx():
    result = status("2027-05-17T17:00:00+02:00")
    assert result["oslo"]["state"] == "closed_today"
    assert result["b3"]["state"] == result["fx"]["state"] == "open"


def test_brazilian_banking_holiday_restricts_fx_without_closing_it():
    result = status("2027-04-21T17:00:00+02:00")
    assert result["oslo"]["state"] == "closed"
    assert result["b3"]["state"] == "closed_today"
    assert result["fx"]["state"] == "limited"


def test_shortened_oslo_session_closes_after_trading_at_last():
    result = status("2027-03-24T13:09:59+01:00")["oslo"]
    assert result["state"] == "open"
    assert result["shortened"]
    assert result["closes_at"] == "2027-03-24T13:10+01:00"
    after_close = status("2027-03-24T13:10:00+01:00")["oslo"]
    assert after_close["state"] == "closed"
    assert after_close["shortened"]
    assert after_close["next_open_at"] == "2027-03-30T09:00+02:00"


def test_b3_ash_wednesday_opens_late():
    before = status("2027-02-10T16:59:00+01:00")
    assert before["b3"] == {
        "state": "before_open", "shortened": True, "next_open_at": "2027-02-10T17:00+01:00",
    }
    after = status("2027-02-10T17:00:00+01:00")
    assert after["b3"]["state"] == "open"
    assert after["b3"]["shortened"]
    assert after["fx"]["state"] == "open"


@pytest.mark.parametrize("at,fx_next,b3_open,b3_close", [
    ("2027-03-06T12:00+01:00", "2027-03-07T23:00+01:00", "2027-03-08T14:00+01:00", "2027-03-08T22:00+01:00"),
    ("2027-03-13T12:00+01:00", "2027-03-14T22:00+01:00", "2027-03-15T14:00+01:00", "2027-03-15T21:00+01:00"),
    ("2027-04-03T12:00+02:00", "2027-04-04T23:00+02:00", "2027-04-05T15:00+02:00", "2027-04-05T22:00+02:00"),
    ("2027-10-30T12:00+02:00", "2027-10-31T22:00+01:00", "2027-11-01T14:00+01:00", "2027-11-01T21:00+01:00"),
])
def test_us_and_norwegian_daylight_saving_transitions(at, fx_next, b3_open, b3_close):
    result = status(at)
    assert result["fx"]["next_open_at"] == fx_next
    assert result["b3"]["next_open_at"] == b3_open
    assert status(fx_next)["fx"]["state"] == "open"
    assert status(b3_open)["b3"]["closes_at"] == b3_close
    assert status(b3_close)["b3"]["state"] == "closed"


def test_provider_can_confirm_non_weekend_closure_on_new_years_day():
    at = "2027-01-01T14:00:00+01:00"
    result = status(at, ("2027-01-01T12:30:00.000Z", at, {
        "exchangerate_dev_fx": {"market_session": "interbank_closed", "quote_state": "market_closed"},
    }))
    assert result["fx"] == {"state": "closed_today", "quote_state": "market_closed"}


def test_delayed_quotes_and_source_errors_do_not_change_market_hours():
    at = "2026-12-30T15:00:00+01:00"
    result = status(at, ("2026-12-30T13:30:00.000Z", at, {
        "otec_delayed": {"status": "error"},
        "bmob3_delayed": {"status": "skipped", "reason": "before_b3_quote_window"},
        "exchangerate_dev_fx": {"market_session": "open", "quote_state": "delayed"},
    }))
    assert result["oslo"]["state"] == result["b3"]["state"] == result["fx"]["state"] == "open"
    assert result["oslo"]["quote_state"] == "error"
    assert result["b3"]["quote_state"] is None
    assert result["fx"]["quote_state"] == "delayed"


def test_stale_and_unfinished_attempts_do_not_override_the_schedule():
    at = "2026-12-30T15:00:00+01:00"
    bad_steps = {
        "otec_delayed": {"status": "failed"},
        "exchangerate_dev_fx": {"market_session": "interbank_closed"},
    }
    result = status(at, ("2026-12-30T12:30:00.000Z", at, bad_steps),
                    ("2026-12-30T13:59:00.000Z", None, bad_steps))
    assert result["oslo"]["quote_state"] is None
    assert result["fx"] == {"state": "open", "quote_state": None}
