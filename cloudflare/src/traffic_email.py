"""Daily traffic email from Cloudflare Web Analytics, using the existing mail binding."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, date, datetime, time, timedelta
from html import escape
from time import perf_counter
from uuid import uuid4
from zoneinfo import ZoneInfo

from bounded_response import read_response_text
from status_email import _env_text

OSLO = ZoneInfo("Europe/Oslo")
GRAPHQL = "https://api.cloudflare.com/client/v4/graphql"
NODE = "rumPageloadEventsAdaptiveGroups"
MONTHS = "januar februar mars april mai juni juli august september oktober november desember".split()
DIMENSIONS = {
    "pages": ("requestPath", "count"),
    "entries": ("requestPath", "visits"),
    "sources": ("refererHost", "visits"),
    "countries": ("countryName", "count"),
    "devices": ("deviceType", "count"),
}


class AnalyticsError(ValueError):
    def __init__(self, code: str, http_status: int | None = None):
        super().__init__(code)
        self.code = code
        self.http_status = http_status


def day_bounds(day: date) -> tuple[str, str]:
    def midnight(value: date) -> str:
        return (
            datetime.combine(value, time(), OSLO)
            .astimezone(UTC)
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        )

    return midnight(day), midnight(day + timedelta(days=1))


def analytics_query(account: str, site: str, day: date) -> str:
    if not all(re.fullmatch(r"[0-9a-fA-F]{32}", key) for key in (account, site)):
        raise ValueError("Invalid Cloudflare account or site tag")

    def group(
        name: str, target: date, dimension: str = "", metric: str = "count"
    ) -> str:
        start, end = day_bounds(target)
        criteria = f'siteTag:"{site}",datetime_geq:"{start}",datetime_lt:"{end}"'
        if dimension:
            order = "sum_visits_DESC" if metric == "visits" else "count_DESC"
            return f"{name}:{NODE}(limit:20,filter:{{{criteria}}},orderBy:[{order}]){{count sum{{visits}} dimensions{{{dimension}}}}}"
        return f"{name}:{NODE}(limit:1,filter:{{{criteria}}}){{count sum{{visits}}}}"

    groups = [group(f"d{offset}", day - timedelta(days=offset)) for offset in range(14)]
    groups.extend(
        group(name, day, field, metric) for name, (field, metric) in DIMENSIONS.items()
    )
    groups.append(group("previousPages", day - timedelta(days=7), "requestPath"))
    return (
        f'query{{viewer{{accounts(filter:{{accountTag:"{account}"}}){{'
        + " ".join(groups)
        + "}}}"
    )


def parse_analytics(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise AnalyticsError("invalid_response")
    missing = "graphql_error" if payload.get("errors") else "missing_data"
    node: object = payload
    for key in ("data", "viewer", "accounts"):
        if not isinstance(node, dict):
            raise AnalyticsError("invalid_response")
        node = node.get(key)
        if node is None:
            raise AnalyticsError(missing)
    accounts = node
    if accounts == []:
        raise AnalyticsError(missing)
    if (
        not isinstance(accounts, list)
        or len(accounts) != 1
        or not isinstance(accounts[0], dict)
    ):
        raise AnalyticsError("invalid_response")
    account = accounts[0]

    def quantity(value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError("Invalid Cloudflare metric")
        return round(value)

    def series_row(row: dict, metric: str) -> int:
        return quantity(row["count"] if metric == "count" else row["sum"]["visits"])

    views, visits = [], []
    for index in range(14):
        rows = account.get(f"d{index}")
        views.append(
            series_row(rows[0], "count") if rows else 0 if rows == [] else None
        )
        visits.append(
            series_row(rows[0], "visits") if rows else 0 if rows == [] else None
        )
    result = {"views": views, "visits": visits, "partial": bool(payload.get("errors"))}
    for name, (field, metric) in {
        **DIMENSIONS,
        "previousPages": DIMENSIONS["pages"],
    }.items():
        rows = account.get(name)
        result[name] = (
            [
                (str(row["dimensions"].get(field) or ""), series_row(row, metric))
                for row in rows
            ]
            if isinstance(rows, list)
            else None
        )
    return result


async def fetch_analytics(account: str, site: str, token: str, day: date) -> dict:
    from workers import fetch

    async def request() -> dict:
        # Block redirect following on the configured Workers compatibility date.
        response = await fetch(
            GRAPHQL,
            method="POST",
            redirect="manual",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            body=json.dumps({"query": analytics_query(account, site, day)}),
        )
        if not response.ok:
            status = response.status
            if (
                type(status) in (int, float)
                and 100 <= status <= 599
                and int(status) == status
            ):
                raise AnalyticsError("http_error", int(status))
            raise AnalyticsError("http_error")
        try:
            body = await read_response_text(
                response, max_bytes=256 * 1024, label="Traffic analytics"
            )
            return parse_analytics(json.loads(body))
        except AnalyticsError:
            raise
        except (
            AttributeError,
            KeyError,
            OverflowError,
            RecursionError,
            TypeError,
            ValueError,
        ):
            raise AnalyticsError("invalid_response") from None

    return await asyncio.wait_for(request(), timeout=20)


def number(value: int | None) -> str:
    return "–" if value is None else f"{value:,}".replace(",", " ")


def comparison(value: int | None, prior: int | None) -> str:
    if value is None or not prior:
        return "Sammenligning ikke tilgjengelig"
    return f"{(value - prior) / prior:+.0%}".replace("-", "−").replace("%", " %")


def delta_note(data: dict) -> str:
    current, previous = data.get("pages"), data.get("previousPages")
    if not current or not previous:
        return ""
    old = dict(previous)
    changes = [(path, count - old[path]) for path, count in current if old.get(path)]
    if not changes:
        return ""
    path, change = max(changes, key=lambda item: abs(item[1]))
    if abs(change) < 20 or abs(change) / old[path] < 0.2:
        return ""
    direction = "flere" if change > 0 else "færre"
    return f"{path} fikk {number(abs(change))} {direction} sidevisninger enn samme dag forrige uke."


def build_email(day: date, data: dict | None) -> dict[str, str]:
    date_label = f"{day.day}. {MONTHS[day.month - 1]} {day.year}"
    sections = []
    text = ["OtelloTracker · Daglig trafikkrapport", f"{date_label} · Norsk tid"]
    status = "Data fra Cloudflare Web Analytics"
    if data is None or data["views"][0] is None:
        status = "Trafikkdata for rapportdøgnet er utilgjengelige."
    elif data["partial"] or any(data.get(key) is None for key in DIMENSIONS):
        status = "Rapporten er ufullstendig. Enkelte trafikkdata mangler."
    elif data["views"][0] == 0:
        status = "Cloudflare har ingen registrerte sidevisninger for rapportdøgnet."
    text.append(status)

    if data is not None and data["views"][0] is not None:
        cards = []
        for label, values in (
            ("Besøk", data["visits"]),
            ("Sidevisninger", data["views"]),
        ):
            change = comparison(values[0], values[7])
            cards.append(
                '<td width="50%" valign="top" style="padding:14px;background:#1c2531;border:1px solid #303a47">'
                f'<div style="color:#c7d3df;font-size:13px">{label}</div>'
                f'<strong style="font-size:32px">{number(values[0])}</strong>'
                f'<div style="color:#b5d9fc;font-size:13px">{change}</div></td>'
            )
            text.append(f"{label}: {number(values[0])} ({change})")
        sections.append(
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
            + "".join(cards)
            + "</tr></table>"
            '<p style="color:#b2c0cf;font-size:13px">Sammenlignet med samme ukedag forrige uke.</p>'
        )
        if note := delta_note(data):
            sections.append(
                f'<div style="padding:12px;background:#1c2531;border-left:3px solid #75b2f2"><strong>Største endring</strong><br>{escape(note)}</div>'
            )
            text.append(f"Største endring: {note}")

        views = data["views"]
        recent, earlier = views[:7], views[7:]
        sections.append('<h2 style="font-size:18px;margin:22px 0 8px">Ukestrend</h2>')
        text.append("Ukestrend · Sidevisninger")
        if None not in recent:
            week_change = comparison(
                sum(recent), sum(earlier) if None not in earlier else None
            )
            caption = f"{number(sum(recent))} sidevisninger siste sju dager · {week_change} mot foregående sju dager"
            sections.append(f'<p style="color:#b2c0cf;font-size:13px">{caption}</p>')
            text.append(caption)
        bars = []
        for offset in range(6, -1, -1):
            target = day - timedelta(days=offset)
            value = recent[offset]
            height = round(60 * (value or 0) / max(1, *(v or 0 for v in recent)))
            bars.append(
                f'<td align="center" valign="bottom" style="font-size:11px;padding:0 2px">{number(value)}'
                f'<table role="presentation" width="55%" align="center" cellpadding="0" cellspacing="0"><tr>'
                f'<td height="{height}" style="height:{height}px;background:#75b2f2;font-size:0;line-height:0"></td>'
                f'</tr></table><div style="padding-top:4px;border-top:1px solid #303a47">{target.day}.{target.month:02}</div></td>'
            )
            text.append(f"{target.day}.{target.month:02}: {number(value)}")
        sections.append(
            '<table role="presentation" cellpadding="0" cellspacing="0" width="100%"><tr>'
            + "".join(bars)
            + "</tr></table>"
        )

        labels = (
            ("pages", "Mest besøkte sider"),
            ("sources", "Trafikkilder"),
            ("entries", "Inngangssider"),
            ("countries", "Trafikk etter land"),
            ("devices", "Sidevisninger etter enhet"),
        )
        for key, title in labels:
            by_visit = key in {"sources", "entries"}
            total = data["visits" if by_visit else "views"][0]
            text.append(title)
            sections.append(
                f'<h2 style="font-size:18px;margin:22px 0 8px">{title}</h2>'
            )
            rows = [(name, value) for name, value in data.get(key) or [] if value > 0][
                :5
            ]
            if not rows:
                sections.append(
                    '<p style="color:#b2c0cf;font-size:13px">Ingen tilgjengelig fordeling.</p>'
                )
                text.append("Ingen tilgjengelig fordeling.")
                continue
            heading = "Besøk" if by_visit else "Visninger"
            table = [
                f'<table width="100%" style="border-collapse:collapse;font-size:14px"><tr><th align="left" scope="col">Kategori</th><th align="right" scope="col">{heading}</th><th align="right" scope="col">Andel</th></tr>'
            ]
            if total is not None and total > sum(value for _, value in rows):
                rows.append(("Øvrige", total - sum(value for _, value in rows)))
            for name, value in rows:
                if key == "sources" and not name:
                    name = "Direkte / ukjent"
                name = (
                    {"desktop": "PC", "mobile": "Mobil", "tablet": "Nettbrett"}.get(
                        name, name
                    )
                    if key == "devices"
                    else name
                )
                name = name[:140] or "Ukjent"
                share = (
                    f"{value / total:.0%}".replace("%", " %")
                    if total and value <= total
                    else "–"
                )
                table.append(
                    '<tr style="border-top:1px solid #303a47">'
                    f'<th scope="row" align="left" style="padding:8px 0;font-weight:normal;overflow-wrap:anywhere">{escape(name)}</th>'
                    f'<td align="right">{number(value)}</td><td align="right">{share}</td></tr>'
                )
                text.append(f"{name} · {number(value)} · {share}")
            sections.append("".join(table) + "</table>")
    footer = (
        "Besøk er Cloudflares mål på ankomster. Trafikktall kan være basert på utvalg."
    )
    text.append(footer)
    subject = f"OtelloTracker · Daglig trafikkrapport for {date_label}"
    html = (
        '<!doctype html><html lang="nb"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<body style="margin:0;background:#0c1015;color:#f1f5f9;font:15px/1.5 Arial,sans-serif">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:18px 10px">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:620px;background:#151b23;border:1px solid #303a47;border-top:3px solid #75b2f2;border-radius:12px;text-align:left">'
        '<tr><td style="padding:20px 18px"><strong>OtelloTracker</strong>'
        '<h1 style="margin:10px 0 4px;font-size:26px">Daglig trafikkrapport</h1>'
        f'<p style="margin:0;color:#b2c0cf">{date_label} · Norsk tid</p>'
        f'<p style="color:#b2c0cf;font-size:13px">{escape(status)}</p>'
        + "".join(sections)
        + f'<p style="margin:18px 0 0;padding-top:12px;border-top:1px solid #303a47;color:#b2c0cf;font-size:12px">{footer}</p>'
        "</td></tr></table></td></tr></table></body></html>"
    )
    return {"subject": subject, "text": "\n".join(text), "html": html}


async def send_email(binding, sender: str, recipient: str, message: dict) -> None:
    from js import Object
    from pyodide.ffi import to_js

    await binding.send(
        to_js(
            {
                "to": recipient,
                "from": {"email": sender, "name": "Otello Tracker"},
                **message,
            },
            dict_converter=Object.fromEntries,
        )
    )


async def send_daily_traffic(
    env, now: datetime, *, repository=None, reader=fetch_analytics, notifier=send_email
) -> str:
    local = now.astimezone(OSLO)
    if (local.hour, local.minute) != (6, 0):
        return "outside_schedule"
    account = _env_text(env, "TRAFFIC_ANALYTICS_ACCOUNT")
    site = _env_text(env, "TRAFFIC_ANALYTICS_SITE_TAG")
    token = _env_text(env, "TRAFFIC_ANALYTICS_TOKEN")
    sender = _env_text(env, "STATUS_EMAIL_FROM")
    recipient = _env_text(env, "STATUS_EMAIL_TO")
    binding = getattr(env, "STATUS_EMAIL", None)
    if not all((account, site, token, sender, recipient)) or binding is None:
        return "not_configured"
    if repository is None:
        from repository import D1WriteRepository

        repository = D1WriteRepository(env.DB)
    day = local.date() - timedelta(days=1)
    key = f"traffic_email_v1:{day}"
    owner = uuid4().hex
    claim = json.dumps({"claim": owner, "status": "sending"})

    # The email API has no idempotency key. Claim atomically before sending,
    # then retain the claim if transport fails after a possible acceptance.
    await repository.run(
        "INSERT OR IGNORE INTO runtime_state(key,value) VALUES (?,?)", (key, claim)
    )
    row = await repository.first("SELECT value FROM runtime_state WHERE key=?", (key,))
    if not row or row["value"] != claim:
        return "already_claimed"
    started = perf_counter()
    diagnostic: dict[str, str | int] = {}
    data = None
    try:
        data = await reader(account, site, token, day)
    except TimeoutError:
        diagnostic["code"] = "timeout"
    except AnalyticsError as exc:
        diagnostic["code"] = exc.code
        if exc.http_status is not None:
            diagnostic["http_status"] = exc.http_status
    except Exception:  # noqa: BLE001 - send data-status email without leaking credentials
        diagnostic["code"] = "request_error"
    else:
        if data is not None and data["partial"]:
            diagnostic["code"] = "graphql_error"
        elif (
            data is None
            or None in data["views"]
            or any(data.get(key) is None for key in (*DIMENSIONS, "previousPages"))
        ):
            diagnostic["code"] = "missing_data"
    if diagnostic:
        diagnostic["duration_ms"] = round((perf_counter() - started) * 1000)
        if data is None or data["views"][0] is None:
            print(f"Traffic analytics unavailable: {diagnostic['code']}")
    try:
        await notifier(binding, sender, recipient, build_email(day, data))
    except Exception as exc:  # noqa: BLE001 - delivery may already have been accepted
        print(f"Traffic email delivery uncertain: {type(exc).__name__}")
        outcome = "delivery_uncertain"
    else:
        outcome = (
            "sent"
            if data is not None and data["views"][0] is not None
            else "sent_data_unavailable"
        )
    state: dict[str, str | dict[str, str | int]] = {"status": outcome}
    if diagnostic:
        state["analytics_diagnostic"] = diagnostic
    await repository.run(
        "UPDATE runtime_state SET value=?,updated_at=? WHERE key=? AND value=?",
        (json.dumps(state), datetime.now(UTC).isoformat(), key, claim),
    )
    return outcome
