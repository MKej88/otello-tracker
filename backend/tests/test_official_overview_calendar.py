"""Small excerpts from official calendars observed 2026-12-31."""

import asyncio
import json
import sqlite3
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "cloudflare/src")]
from refresh_overview_calendar import parse, publish
from bemobi_agenda import parse_agenda, merge_agenda_events
from overview_events import overview_events, _upcoming

TODAY = date(2026, 12, 31)


def ics(*rows):
    return (
        "BEGIN:VCALENDAR\n"
        + "".join(
            f"BEGIN:VEVENT\nSUMMARY:{title}\nDTSTART{stamp}\nEND:VEVENT\n"
            for title, stamp in rows
        )
        + "END:VCALENDAR"
    )


def test_primary_sources_and_oslo_dst():
    annual = parse(
        "nb",
        '"initialResponse":'
        + json.dumps(
            {
                "hits": [
                    {
                        "date": "2027-02-11T18:00:00+01:00",
                        "title": "Sentralbanksjef Ida Wolden Bache holder årstalen",
                        "eventTime": "torsdag kl. 18:00",
                    },
                    {
                        "date": "2027-03-18T10:00:00+01:00",
                        "title": "Rentebeslutning og Pengepolitisk rapport",
                        "eventTime": "torsdag kl. 10:00",
                    },
                ]
            }
        ),
        TODAY,
    )
    assert annual[0]["starts_at_utc"] == "2027-02-11T17:00:00+00:00"
    assert annual[1]["kind"] == "rate"
    reports = parse(
        "bls",
        ics(
            ("Employment Situation", ";TZID=US-Eastern:20270108T083000"),
            ("Consumer Price Index", ";TZID=US-Eastern:20270610T083000"),
            ("Other", ":20270401T090000Z"),
        ),
        TODAY,
    )
    assert [r["starts_at_utc"][11:16] for r in reports] == ["13:30", "12:30"]
    assert (
        parse(
            "beaics",
            ics(("Personal Income and Outlays\\, December 2026", ":20270128T133000Z")),
            TODAY,
        )[0]["kind"]
        == "pce"
    )
    ssb = "publiserer mandag-fredag kl. 08.00." + "".join(
        f'<div class="calendar-day "><time dateTime="{d}T00:00:00.000Z"><h2 class="link-text">Konsumprisindeksen</h2>'
        for d in ("2027-01-11", "2027-02-10", "2027-06-10")
    )
    assert [row["starts_at_utc"][11:16] for row in parse("ssb", ssb, TODAY)] == [
        "07:00",
        "07:00",
        "06:00",
    ]


def test_copom_only_final_session_and_no_midnight_placeholder():
    feed = ics(
        *[
            ("Reunião do Copom", f";TZID=America/Sao_Paulo:{day}T000000")
            for day in ("20270126", "20270127", "20270317", "20270316")
        ]
    )
    rows = parse("meet", feed, TODAY)
    assert [x["date"] for x in rows] == ["2027-01-27", "2027-03-17"]
    assert [x["starts_at_utc"] for x in rows] == [
        "2027-01-27T21:30:00+00:00",
        "2027-03-17T21:30:00+00:00",
    ]
    assert all(x["time_status"] == "ESTIMATED" for x in rows)
    # An approximate time must not hide the decision while it may still be pending.
    assert _upcoming(rows[:1], datetime(2027, 1, 27, 21, 35, tzinfo=UTC))
    cmn = parse(
        "cmn",
        ics(("Reunião do CMN", ";TZID=America/Sao_Paulo:20270121T000000")),
        TODAY,
    )
    assert cmn[0]["starts_at_utc"] is None
    assert cmn[0]["time_status"] == "NOT_PUBLISHED"
    minutes = parse(
        "copom",
        ics(("Ata da Reunião do Copom", ";TZID=America/Sao_Paulo:20270202T080000")),
        TODAY,
    )
    assert minutes[0]["starts_at_utc"] == "2027-02-02T11:00:00+00:00"
    with pytest.raises(ValueError):
        parse("meet", feed[:-10], TODAY)


def test_annual_statements_supersede_estimate_but_keep_presentation():
    rows = parse_agenda(
        [
            {
                "event_name": "Complete Annual Financial Statements and Standardized Financial Statements",
                "event_id": "a",
                "event_date": "2027-03-16",
            },
            {
                "event_name": "Earnings Conference Call 4Q26",
                "event_id": "b",
                "event_date": "2027-03-17",
            },
        ]
    )
    assert rows[0]["period"] == "2026Q4"
    assert rows[1]["category"] == "CONFERENCE_CALL"
    assert (
        merge_agenda_events([{"id": "bemobi-report-4Q26", "date": "2027-03-15"}], rows)
        == rows
    )


def test_partial_refresh_reschedule_d1_and_no_duplicate_estimates():
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE runtime_state(key TEXT PRIMARY KEY,value TEXT,updated_at TEXT)"
    )

    def snapshot(key, body):
        return {"observed": TODAY.isoformat(), "rows": parse(key, body, TODAY)}

    def ipca(day):
        return snapshot(
            "ibge",
            json.dumps(
                {
                    "totalPages": 1,
                    "count": 1,
                    "items": [
                        {
                            "produto_id": 9256,
                            "data_divulgacao": f"{day}/01/2027 12:00:00",
                        }
                    ],
                }
            ),
        )

    publish(
        db.execute,
        {
            "ibge": ipca("12"),
            "ot": snapshot(
                "ot",
                '"date":{"type":"Date","value":"2027-02-17"},"name":{"type":"Text","value":"Quarterly Report - Q4"}',
            ),
        },
    )
    with pytest.raises(ValueError):
        parse("ot", "Error page", TODAY)
    publish(db.execute, {"ibge": ipca("13")})

    class Repo:
        async def first(self, sql, params=()):
            if "runtime_state" in sql:
                row = db.execute(sql, params).fetchone()
                if row:
                    return {"value": row[0]}

        async def all(self, *args):
            return []

    result = asyncio.run(overview_events(Repo(), as_of_date=TODAY.isoformat()))
    assert result["events"][0]["date"] == "2027-02-17"
    assert [
        r["date"]
        for r in result["calendar"]
        if r["name"] == "IPCA" and r["date"].startswith("2027-01")
    ] == ["2027-01-13"]
    assert result["meta"]["live_external_fetches"] is False


def test_expiry_and_duplicate_precedence():
    event = dict(
        date="2027-01-11",
        name="KPI",
        scope="Norge",
        importance="Høy",
        date_status="confirmed",
        starts_at_utc="2027-01-11T07:00:00Z",
    )
    assert not _upcoming([event], datetime(2027, 1, 11, 7, tzinfo=UTC))
    assert _upcoming(
        [event, event, dict(event, date_status="estimated")],
        datetime(2027, 1, 11, 6, tzinfo=UTC),
    ) == [event]


def test_fed_status_and_minutes_across_year_end():
    def meeting(year, month, dates):
        return (
            f"{year} FOMC Meetings</a>"
            f'<div class="fomc-meeting__month"><strong>{month}</strong></div>'
            f'<div class="fomc-meeting__date">{dates}</div>'
        )

    feed = (
        meeting(2026, "December", "8-9*")
        + meeting(2027, "January", "26-27")
        + meeting(2027, "March", "16-17")
    )
    rows = parse("fed", feed, TODAY)
    assert {
        (r["date"], r["date_status"]) for r in rows if r["date"] > TODAY.isoformat()
    } == {
        ("2027-01-27", "confirmed"),
        ("2027-02-17", "estimated"),
        ("2027-03-17", "estimated"),
        ("2027-04-07", "estimated"),
    }
    clocks = {r["date"]: r["starts_at_utc"][11:16] for r in rows}
    assert clocks["2027-01-27"] == "19:00"
    assert clocks["2027-03-17"] == "18:00"
    assert all(r["time_status"] == "ESTIMATED" for r in rows)
    assert all("expectation" not in row for row in rows)


def test_only_convened_political_dates_are_shown():
    event = {
        "situacao": "Convocada",
        "dataHoraInicio": "2027-01-05T09:30",
        "descricao": "Compromisso e posse ao Presidente e ao Vice-Presidente da República",
    }
    rows = parse(
        "cam",
        json.dumps(
            {
                "dados": [
                    event,
                    {
                        **event,
                        "situacao": "Cancelada",
                        "dataHoraInicio": "2027-01-06T09:30",
                    },
                ]
            }
        ),
        TODAY,
    )
    assert [r["starts_at_utc"] for r in rows] == ["2027-01-05T12:30:00+00:00"]


def test_market_consensus_requires_matching_series_and_release_date():
    from overview_market_expectations import (
        SERIES,
        apply_market_expectations,
        parse_expectations,
    )

    series = SERIES["investing-us-jobs"]
    event = {"country_id": 5, "page_link": f"/economic-calendar/{series.slug}"}
    state = {"economicCalendarEventStore": {"event": event}}

    def html():
        metadata = json.dumps({"props": {"pageProps": {"state": state}}})
        return f"""<script id="__NEXT_DATA__" type="application/json">{metadata}</script>
        <tr><td>Jan 08, 2027</td><td>13:30</td><td></td><td>92K</td><td>-6K</td></tr>
        <tr><td>Feb 05, 2027</td><td>13:30</td><td></td><td>—</td><td>10K</td></tr>
        <tr><td>Feb 14, 2027</td><td>13:30</td><td>20K</td><td>19K</td><td>18K</td></tr>"""

    snapshot = parse_expectations(series, html(), TODAY)
    assert len(snapshot["expectations"]) == 2
    first, second = snapshot["expectations"]
    assert (first["value"], first["unit"], first["previous"]) == (92, "K", "-6K")
    assert second["event_consensus"] is False
    assert second["value"] is None
    upcoming = {"scope": "USA", "kind": "jobs", "date": "2027-01-08"}
    different_date = dict(upcoming, date="2027-01-09")
    different_country = dict(upcoming, scope="Norge")
    cache = {"investing-us-jobs": snapshot}
    apply_market_expectations(
        [upcoming, different_date, different_country], cache, TODAY
    )
    assert upcoming["market_expectations"] == [first]
    assert "market_expectations" not in different_date
    assert "market_expectations" not in different_country
    stale = {
        key: value for key, value in upcoming.items() if key != "market_expectations"
    }
    apply_market_expectations([stale], cache, date(2027, 1, 10))
    assert "market_expectations" not in stale

    event["country_id"] = 60
    with pytest.raises(ValueError, match="Unexpected economic series"):
        parse_expectations(series, html(), TODAY)


def test_ibge_noon_and_unverified_clock():
    items = [
        {"produto_id": 9256, "data_divulgacao": "12/01/2027 12:00:00"},
        {"produto_id": 9260, "data_divulgacao": "27/01/2027 12:00:00"},
        {"produto_id": 9171, "data_divulgacao": "29/01/2027 11:00:00"},
    ]
    rows = parse(
        "ibge",
        json.dumps({"totalPages": 1, "count": len(items), "items": items}),
        TODAY,
    )
    assert rows[0]["starts_at_utc"] == "2027-01-12T12:00:00+00:00"
    assert rows[1]["starts_at_utc"] == "2027-01-27T12:00:00+00:00"
    assert rows[2]["starts_at_utc"] is None
