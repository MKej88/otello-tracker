from __future__ import annotations

import asyncio
import json
import runpy
import sqlite3
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

WORKER_SRC = Path(__file__).resolve().parents[2] / "cloudflare/src"
sys.path.append(str(WORKER_SRC))
from traffic_email import (  # noqa: E402
    analytics_query,
    build_email,
    day_bounds,
    parse_analytics,
    send_daily_traffic,
)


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


def analytics_payload():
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
    return {"data": {"viewer": {"accounts": [account]}}}


def analytics_data():
    return parse_analytics(analytics_payload())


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

    def prepare(self, sql):
        def bind(*params):
            async def all_rows():
                row = await self.first(sql, params)
                return SimpleNamespace(results=[row] if row else [])

            async def run():
                await self.run(sql, params)

            return SimpleNamespace(all=all_rows, run=run)

        return SimpleNamespace(bind=bind)


def traffic_env(binding):
    return SimpleNamespace(
        TRAFFIC_ANALYTICS_ACCOUNT="a" * 32,
        TRAFFIC_ANALYTICS_SITE_TAG="b" * 32,
        TRAFFIC_ANALYTICS_TOKEN="fake",
        STATUS_EMAIL=binding,
        STATUS_EMAIL_FROM="status@example.com",
        STATUS_EMAIL_TO="owner@example.com",
    )


@pytest.mark.parametrize("month, utc_hour", [(1, 5), (7, 4)])
def test_send_at_six_oslo_only_once_even_on_uncertain_delivery(month, utc_hour):
    now = datetime(2027, month, 2, utc_hour, tzinfo=UTC)
    env = traffic_env(object())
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


@pytest.mark.parametrize(
    "case, code, http_status, report_line",
    [
        ("timeout", "timeout", None, "utilgjengelige"),
        ("transport", "request_error", None, "utilgjengelige"),
        ("unauthorized", "http_error", 401, "utilgjengelige"),
        ("forbidden", "http_error", 403, "utilgjengelige"),
        ("redirect", "http_error", 302, "utilgjengelige"),
        ("upstream_error", "http_error", 502, "utilgjengelige"),
        ("graphql_error", "graphql_error", None, "utilgjengelige"),
        ("no_account", "missing_data", None, "utilgjengelige"),
        ("missing_day", "missing_data", None, "utilgjengelige"),
        ("invalid_json", "invalid_response", None, "utilgjengelige"),
        ("oversized", "invalid_response", None, "utilgjengelige"),
        ("invalid_shape", "invalid_response", None, "utilgjengelige"),
        ("invalid_metric", "invalid_response", None, "utilgjengelige"),
        ("partial", "graphql_error", None, "ufullstendig"),
        ("missing_dimension", "missing_data", None, "ufullstendig"),
        ("zero", None, None, "ingen registrerte sidevisninger"),
        ("complete", None, None, "Sidevisninger: 240"),
    ],
)
def test_scheduled_traffic_saves_safe_diagnostics(
    monkeypatch, capsys, case, code, http_status, report_line
):
    payload = analytics_payload()
    account = payload["data"]["viewer"]["accounts"][0]
    sensitive = "https://example.invalid/?credential=private-fixture"
    headers = {}
    if case == "graphql_error":
        payload = {"data": None, "errors": [{"message": sensitive}]}
    elif case == "no_account":
        payload["data"]["viewer"]["accounts"] = []
    elif case == "missing_day":
        del account["d0"]
    elif case == "invalid_shape":
        payload["data"]["viewer"] = sensitive
    elif case == "invalid_metric":
        account["d0"][0]["count"] = sensitive
    elif case == "partial":
        account["countries"] = None
        payload["errors"] = [{"message": sensitive, "path": ["viewer", "countries"]}]
    elif case == "missing_dimension":
        del account["countries"]
    elif case == "zero":
        for alias in account:
            account[alias] = []
    elif case == "oversized":
        headers["content-length"] = str(256 * 1024 + 1)
    body = AsyncMock(
        return_value=sensitive if case == "invalid_json" else json.dumps(payload)
    )

    async def cloudflare_fetch(url, *, method, redirect, **kwargs):
        # Workerd rejects the error mode on our compatibility date before sending.
        if redirect != "manual":
            raise TypeError("Unsupported redirect mode")
        if case == "timeout":
            await asyncio.sleep(60)
        if case == "transport":
            raise RuntimeError(sensitive)
        return SimpleNamespace(
            ok=http_status is None,
            status=http_status or 200,
            text=body,
            headers=headers,
        )

    fetch = AsyncMock(side_effect=cloudflare_fetch)
    if case == "timeout":
        wait_for = asyncio.wait_for

        async def short_wait(request, *, timeout):
            assert timeout == 20
            return await wait_for(request, timeout=0.01)

        monkeypatch.setattr(asyncio, "wait_for", short_wait)

    repo = Repo()
    send = AsyncMock()
    env = traffic_env(SimpleNamespace(send=send))
    env.DB = repo
    monkeypatch.setitem(
        sys.modules,
        "workers",
        SimpleNamespace(
            WorkerEntrypoint=object, WorkflowEntrypoint=object, fetch=fetch
        ),
    )
    monkeypatch.setitem(sys.modules, "app", SimpleNamespace(app=None))
    monkeypatch.setitem(
        sys.modules, "js", SimpleNamespace(Object=SimpleNamespace(fromEntries=dict))
    )
    monkeypatch.setitem(
        sys.modules, "pyodide.ffi", SimpleNamespace(to_js=lambda value, **_: value)
    )
    worker = runpy.run_path(str(WORKER_SRC / "entry.py"))["Default"]()

    def controller(hour):
        now = datetime(2027, 1, 1, hour, tzinfo=UTC)
        return SimpleNamespace(cron="0 4,5 * * *", scheduledTime=now.timestamp() * 1000)

    async def run():
        assert await worker.scheduled(controller(4), env, None) == {
            "status": "outside_schedule"
        }
        assert fetch.await_count == send.await_count == 0
        assert await worker.scheduled(controller(5), env, None) == {"status": status}
        assert await worker.scheduled(controller(5), env, None) == {
            "status": "already_claimed"
        }

    status = "sent_data_unavailable" if report_line == "utilgjengelige" else "sent"
    asyncio.run(run())
    fetch.assert_awaited_once()
    assert fetch.await_args.kwargs["redirect"] == "manual"
    send.assert_awaited_once()
    message = send.await_args.args[0]
    assert report_line in message["text"]
    assert message["to"] == "owner@example.com"
    if http_status is not None or case == "oversized":
        body.assert_not_awaited()
    [(key, raw)] = repo.db.execute("SELECT key, value FROM runtime_state")
    assert key == "traffic_email_v1:2026-12-31"
    state = json.loads(raw)
    expected = {"status": status}
    if code:
        duration = state["analytics_diagnostic"]["duration_ms"]
        assert type(duration) is int and duration >= 0
        expected["analytics_diagnostic"] = {"code": code, "duration_ms": duration}
        if http_status is not None:
            expected["analytics_diagnostic"]["http_status"] = http_status
    assert state == expected
    assert sensitive not in raw + message["text"] + capsys.readouterr().out
