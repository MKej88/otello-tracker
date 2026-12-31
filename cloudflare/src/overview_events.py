from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import brazil_dashboard as brazil_base
from brazil_focus_resilience import apply_cached_event_expectations
from overview_market_expectations import apply_market_expectations
from bemobi_agenda import agenda_events, merge_agenda_events

OSLO_TZ = ZoneInfo("Europe/Oslo")


def _current_oslo_date() -> date:
    return datetime.now(UTC).astimezone(OSLO_TZ).date()


def _decode_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    import json

    try:
        decoded = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _company_name(symbol: Any) -> str | None:
    if symbol == "BMOB3":
        return "Bemobi"
    if symbol == "OTEC":
        return "Otello"
    return None


def _event(
    *,
    event_id: str,
    event_date: str,
    company: str,
    title: str,
    category: str,
    importance: str,
    date_label: str,
    source: Any,
    url: Any,
    confirmed: bool = True,
) -> dict[str, Any]:
    return {
        "id": event_id,
        "date": event_date,
        "company": company,
        "country": "Norge" if company == "Otello" else "Brasil",
        "title": title,
        "category": category,
        "importance": importance,
        "date_label": date_label,
        "confirmed": confirmed,
        "source": source or company,
        "url": str(url)
        if url
        else (
            "https://www.otellocorp.com/ir/ir-home"
            if company == "Otello"
            else "https://ri.bemobi.com.br/"
        ),
    }


async def _company_events(repository: Any, *, today: date) -> list[dict[str, Any]]:
    today_iso = today.isoformat()
    events: list[dict[str, Any]] = []

    programs = await repository.all(
        """
        SELECT p.id, p.start_date, p.end_date, p.status, sd.url,
               s.name AS source_name
        FROM buyback_programs p
        LEFT JOIN source_documents sd ON sd.id=p.source_document_id
        LEFT JOIN sources s ON s.id=sd.source_id
        WHERE (p.end_date >= ? OR p.start_date >= ?) AND p.status='ACTIVE'
        ORDER BY p.start_date, p.id
        """,
        (today_iso, today_iso),
    )
    for row in programs:
        start_date = row.get("start_date")
        if start_date and str(start_date) >= today_iso:
            events.append(
                _event(
                    event_id=f"buyback-start-{row['id']}",
                    event_date=str(row["start_date"]),
                    company="Otello",
                    title="Tilbakekjøpsprogram starter",
                    category="BUYBACK",
                    importance="HIGH",
                    date_label="Startdato",
                    source=row.get("source_name"),
                    url=row.get("url"),
                )
            )
        if not row.get("end_date") or str(row["end_date"]) < today_iso:
            continue
        events.append(
            _event(
                event_id=f"buyback-end-{row['id']}",
                event_date=str(row["end_date"]),
                company="Otello",
                title="Siste planlagte dag i tilbakekjøpsprogrammet",
                category="BUYBACK",
                importance="HIGH",
                date_label="Sluttdato",
                source=row.get("source_name"),
                url=row.get("url"),
            )
        )

    actions = await repository.all(
        """
        SELECT ca.id, ca.action_type, ca.ex_date, ca.payment_date, i.symbol,
               sd.url, s.name AS source_name
        FROM corporate_actions ca
        JOIN instruments i ON i.id=ca.issuer_instrument_id
        JOIN source_documents sd ON sd.id=ca.source_document_id
        JOIN sources s ON s.id=sd.source_id
        WHERE i.symbol IN ('OTEC', 'BMOB3')
          AND (ca.ex_date >= ? OR ca.payment_date >= ?)
          AND ca.action_type IN ('DIVIDEND', 'JCP', 'DISTRIBUTION')
        ORDER BY COALESCE(ca.ex_date, ca.payment_date), ca.id
        """,
        (today_iso, today_iso),
    )
    for row in actions:
        company = _company_name(row.get("symbol"))
        if company is None:
            continue
        is_jcp = row.get("action_type") == "JCP"
        label = "renter på egenkapital" if is_jcp else "utbytte/distribusjon"
        for field, date_label in (
            ("ex_date", "Ex-dato"),
            ("payment_date", "Betalingsdato"),
        ):
            event_date = row.get(field)
            if event_date and str(event_date) >= today_iso:
                events.append(
                    _event(
                        event_id=f"action-{row['id']}-{field}",
                        event_date=str(event_date),
                        company=company,
                        title=(
                            "Utbetaling av renter på egenkapital"
                            if is_jcp and field == "payment_date"
                            else f"{date_label} for {label}"
                        ),
                        category="DISTRIBUTION",
                        importance="HIGH",
                        date_label=date_label,
                        source=row.get("source_name"),
                        url=row.get("url"),
                    )
                )

    next_quarter = await repository.first(
        """
        SELECT fact_key, payload_json, source_name, source_url
        FROM bemobi_investor_facts
        WHERE fact_type='NEXT_QUARTER'
        ORDER BY COALESCE(as_of_date, published_date, '') DESC, id DESC
        LIMIT 1
        """
    )
    if next_quarter:
        payload = _decode_payload(next_quarter.get("payload_json"))
        report_date = payload.get("report_date")
        if report_date and str(report_date) >= today_iso:
            events.append(
                _event(
                    event_id=f"bemobi-report-{next_quarter['fact_key']}",
                    event_date=str(report_date),
                    company="Bemobi",
                    title=f"Bemobi rapporterer {next_quarter['fact_key']}",
                    category="RESULTS",
                    importance="HIGH",
                    date_label="Rapportdato",
                    confirmed=payload.get("date_quality") == "CONFIRMED",
                    source=next_quarter.get("source_name"),
                    url=next_quarter.get("source_url"),
                )
            )
            events[-1]["period"] = next_quarter["fact_key"]

    active_program = next(
        (
            row
            for row in programs
            if row.get("start_date") and str(row["start_date"]) <= today_iso
        ),
        None,
    )
    if active_program and active_program.get("end_date"):
        days_until_monday = (7 - today.weekday()) % 7 or 7
        expected_date = today + timedelta(days=days_until_monday)
        if expected_date <= date.fromisoformat(str(active_program["end_date"])):
            events.append(
                _event(
                    event_id=f"expected-buyback-{expected_date.isoformat()}",
                    event_date=expected_date.isoformat(),
                    company="Otello",
                    title="Neste forventede tilbakekjøpsrapport",
                    category="BUYBACK",
                    importance="MEDIUM",
                    date_label="Forventet dato",
                    confirmed=False,
                    source=active_program.get("source_name"),
                    url=active_program.get("url"),
                )
            )

    events = merge_agenda_events(
        events, await agenda_events(repository, as_of_date=today_iso)
    )
    # Attach estimates after the official agenda has replaced/rescheduled dates.
    # Agenda periods are YYYYQn; estimate periods are nQyy. Never attach another
    # quarter's financial forecasts or make an extra external/API request here.
    if next_quarter:
        period = str(next_quarter.get("fact_key") or "")
        match = re.fullmatch(r"([1-4])Q(\d{2})", period)
        comparable_periods = {period}
        if match:
            comparable_periods.add(f"20{match[2]}Q{match[1]}")
        payload = _decode_payload(next_quarter.get("payload_json"))
        for event in events:
            if (
                event.get("company") == "Bemobi"
                and event.get("category") == "RESULTS"
                and event.get("period") in comparable_periods
            ):
                event["quarter_preview"] = {
                    "period": period,
                    "status": payload.get("status"),
                    "estimates": payload.get("estimates") or [],
                }
    return events


def _combine_calendars(state, today, companies, brazil):
    """Replace a publication series, including old dates moved earlier or later."""
    day = today.isoformat()
    end = (today + timedelta(days=190)).isoformat()
    official = []
    for snapshot in state.values():
        if not isinstance(snapshot, dict) or str(snapshot.get("observed")) > day:
            continue
        rows = snapshot.get("rows")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict) or not all(
                isinstance(row.get(k), str)
                for k in (
                    "date",
                    "scope",
                    "name",
                    "kind",
                    "source",
                    "source_url",
                    "importance",
                )
            ):
                continue
            if row["scope"] == "Otello":
                if row["date"] >= day:
                    companies.append(
                        _event(
                            event_id=f"otec-{row['date']}-{row['name']}",
                            event_date=row["date"],
                            company="Otello",
                            title=row["name"],
                            category=row["kind"],
                            importance="HIGH",
                            date_label="Finanskalender",
                            source=row["source"],
                            url=row["source_url"],
                        )
                    )
            elif row["date"] <= end:
                official.append(row)

    def series(row):
        return row["kind"], "15" in row["name"] if row["kind"] == "inflation" else False

    # Retain exact reference labels for the existing D1 consensus lookup.
    fallback = []
    covered_until = {}
    seeded = {(x["date"], series(x)): x for x in brazil}
    for row in official:
        if row["scope"] != "Brasil":
            continue
        key = series(row)
        covered_until[key] = max(covered_until.get(key, ""), row["date"])
        previous = seeded.get((row["date"], key))
        if previous:
            row["reference"] = previous.get("reference")
    for row in brazil:
        key = series(row)
        if key in covered_until and (
            row["date"] <= covered_until[key]
            or row["date"][:7] == covered_until[key][:7]
        ):
            continue
        fallback.append(
            dict(row, scope="Brasil", date_status=row.get("date_status", "confirmed"))
        )
    return fallback + [row for row in official if row["date"] >= day]


def _upcoming(rows, now):
    unique = {}
    for row in rows:
        if row.get("company") == "Bemobi":
            row["country"] = "Brasil"
        matched_time = (row.get("expectation") or {}).get("release_at_utc")
        start = row.get("starts_at_utc") or matched_time
        if matched_time and row.get("time_status") == "ESTIMATED":
            start = matched_time
            row["time_status"] = "CONFIRMED"
        if start:
            try:
                instant = datetime.fromisoformat(start)
                if instant.tzinfo:
                    if instant <= now and row.get("time_status") != "ESTIMATED":
                        continue
                    row["date"] = instant.astimezone(OSLO_TZ).date().isoformat()
                    row["starts_at_utc"] = instant.astimezone(UTC).isoformat()
                    if row.get("time_status") == "NOT_PUBLISHED":
                        row["time_status"] = "CONFIRMED"
            except (TypeError, ValueError):
                row["starts_at_utc"] = None
        key = (
            row["date"],
            row.get("company") or row.get("scope"),
            row.get("title") or row.get("name"),
        )
        if key not in unique or row.get(
            "confirmed", row.get("date_status") == "confirmed"
        ):
            unique[key] = row
    return sorted(
        unique.values(),
        key=lambda x: (
            x["date"],
            x.get("starts_at_utc") or "",
            x["importance"] not in ("HIGH", "Høy"),
            x.get("title") or x.get("name"),
        ),
    )


async def overview_events(
    repository: Any,
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Read only D1 and the existing Brazil fallback, never external providers."""
    today = date.fromisoformat(as_of_date) if as_of_date else _current_oslo_date()
    today_iso = today.isoformat()

    company_events = await _company_events(repository, today=today)
    macro_calendar = brazil_base.calendar_events(as_of_date=today_iso, focus={})
    try:
        cache = await repository.first(
            "SELECT value FROM runtime_state WHERE key=?", ("overview_calendar_v1",)
        )
    except Exception:  # The independent calendar must not break the existing overview.
        cache = None
    state = _decode_payload((cache or {}).get("value"))
    macro_calendar = _combine_calendars(
        state,
        today,
        company_events,
        macro_calendar,
    )
    try:
        macro_calendar, restored = await apply_cached_event_expectations(
            repository,
            macro_calendar,
            as_of_date=today_iso,
        )
    except Exception:  # noqa: BLE001 - dates remain usable if cache read fails
        restored = 0

    apply_market_expectations(macro_calendar, state, today)

    now = (
        datetime.fromisoformat(today_iso).replace(tzinfo=OSLO_TZ)
        if as_of_date
        else datetime.now(UTC)
    )
    return {
        "ready": True,
        "as_of_date": today_iso,
        "events": _upcoming(company_events, now),
        "calendar": _upcoming(macro_calendar, now),
        "meta": {
            "source": "D1_LAST_GOOD",
            "cached_macro_expectations_restored": restored,
            "live_external_fetches": False,
        },
    }
