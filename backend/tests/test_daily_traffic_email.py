from __future__ import annotations

import asyncio
import sqlite3
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

sys.path.append(str(Path(__file__).resolve().parents[2] / "cloudflare/src"))
from traffic_email import (
    analytics_query,
    build_email,
    day_bounds,
    parse_analytics,
    send_daily_traffic,
)  # noqa: E402


def test_oslo_report_days_follow_dst_and_filter_by_site():
    assert day_bounds(date(2027, 3, 28)) == (
        "2027-03-27T23:00:00Z",
        "2027-03-28T22:00:00Z",
    )
    assert day_bounds(date(2027, 10, 31)) == (
        "2027-10-30T22:00:00Z",
        "2027-10-31T23:00:00Z",
    )
    query = analytics_query("a" * 32, "b" * 32, date(2027, 3, 28))
    assert 'siteTag:"' + "b" * 32 + '"' in query
    assert 'datetime_lt:"2027-03-28T22:00:00Z"' in query
    assert query.count("{") == query.count("}")
    with pytest.raises(ValueError):
        analytics_query("invalid account", "b" * 32, date(2027, 3, 28))


def analytics_data():
    def group(count, visits, **dimensions):
        return {"count": count, "sum": {"visits": visits}, "dimensions": dimensions}

    account = {f"d{n}": [group(240 - n * 5, 100 - n)] for n in range(14)}
    account.update(
        pages=[group(110, 60, requestPath="<unsafe>")],
        previousPages=[group(78, 40, requestPath="<unsafe>")],
        entries=[group(110, 60, requestPath="<unsafe>")],
        countries=[group(120, 70, countryName="Norway")],
        devices=[group(80, 40, deviceType="mobile")],
        sources=[group(130, 75, refererHost="")],
    )
    return parse_analytics({"data": {"viewer": {"accounts": [account]}}})


def test_report_displays_visit_definition_and_expected_sections():
    report = build_email(date(2027, 1, 1), analytics_data())
    for text in (
        "Ukestrend",
        "Trafikk etter land",
        "Inngangssider",
        "Trafikkilder",
        "Største endring",
        "32 flere",
    ):
        assert text in report["html"] and text in report["text"]
    assert "&lt;unsafe&gt;" in report["html"]
    assert "<unsafe>" not in report["html"]
    assert (
        "Trafikkdata for rapportdøgnet er utilgjengelige"
        in build_email(date(2027, 1, 1), None)["text"]
    )
    with pytest.raises(ValueError):
        parse_analytics({"errors": [{"message": "authorization"}]})


@pytest.mark.parametrize("month, utc_hour", [(1, 5), (7, 4)])
def test_send_at_six_oslo_only_once_even_on_uncertain_delivery(month, utc_hour):
    class Repo:
        def __init__(self):
            self.db = sqlite3.connect(":memory:")
            self.db.execute(
                "CREATE TABLE runtime_state(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)"
            )

        async def run(self, sql, params):
            self.db.execute(sql, params)

        async def first(self, sql, params):
            row = self.db.execute(sql, params).fetchone()
            return {"value": row[0]} if row else None

    now = datetime(2027, month, 2, utc_hour, tzinfo=UTC)
    env = SimpleNamespace(
        TRAFFIC_ANALYTICS_ACCOUNT="a" * 32,
        TRAFFIC_ANALYTICS_SITE_TAG="b" * 32,
        TRAFFIC_ANALYTICS_TOKEN="fake",
        STATUS_EMAIL=object(),
        STATUS_EMAIL_FROM="status@example.com",
        STATUS_EMAIL_TO="owner@example.com",
    )
    reader = AsyncMock(return_value=analytics_data())
    notifier = AsyncMock(side_effect=TimeoutError)
    repo = Repo()

    async def run():
        assert (
            await send_daily_traffic(
                env,
                now.replace(hour=9),
                repository=repo,
                reader=reader,
                notifier=notifier,
            )
            == "outside_schedule"
        )
        assert (
            await send_daily_traffic(
                env, now, repository=repo, reader=reader, notifier=notifier
            )
            == "delivery_uncertain"
        )
        assert (
            await send_daily_traffic(
                env, now, repository=repo, reader=reader, notifier=notifier
            )
            == "already_claimed"
        )

    asyncio.run(run())
    reader.assert_awaited_once_with("a" * 32, "b" * 32, "fake", date(2027, month, 1))
    notifier.assert_awaited_once()


def test_partial_analytics_is_not_reported_as_zero_traffic():
    data = parse_analytics(
        {
            "data": {"viewer": {"accounts": [{"d0": None}]}},
            "errors": [{"message": "daily field temporarily unavailable"}],
        }
    )
    assert data["views"][0] is None
    assert (
        "Trafikkdata for rapportdøgnet er utilgjengelige"
        in build_email(date(2027, 1, 1), data)["text"]
    )
    empty = parse_analytics({"data": {"viewer": {"accounts": [{"d0": []}]}}})
    assert empty["views"][0] == 0
