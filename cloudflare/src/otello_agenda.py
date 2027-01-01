"""Otello's financial calendar as published in its NewsWeb filings."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from newsweb_client import NewsWebMessage, WEB_BASE

_YEAR = re.compile(r"FINANCIAL YEAR (\d{4})", re.I)
_ENTRY = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})\s+-\s+(.+)")
_QUARTER = re.compile(r"Quarterly Report\s*-\s*(Q[1-4])", re.I)
_TITLES = {
    "annual report": "Årsrapport",
    "half-yearly report": "Halvårsrapport",
    "annual general meeting": "Ordinær generalforsamling",
}

# Verified against the NewsWeb filing of 2026-12-17. Older archived filings may lack
# parsed dates until the regular NewsWeb reconciliation fetches them again.
_BOOTSTRAP_DATE = "2026-12-17"
_BOOTSTRAP_URL = f"{WEB_BASE}/message/689351"
_BOOTSTRAP_ROWS = (
    ("2027-02-19", "Quarterly Report - Q4", 2026),
    ("2027-04-28", "Annual Report", 2027),
    ("2027-06-03", "Annual General Meeting", 2027),
    ("2027-08-27", "Half-yearly Report", 2027),
)


def calendar_metadata(message: NewsWebMessage) -> dict[str, Any]:
    if message.title.casefold() != "financial calendar" or message.corrected_by_message_id:
        return {}

    year = None
    rows = []
    for line in message.body.splitlines():
        line = line.strip()
        if match := _YEAR.fullmatch(line):
            year = int(match[1])
        elif year is not None and (match := _ENTRY.fullmatch(line)):
            day, month, calendar_year, title = match.groups()
            try:
                event_date = date(int(calendar_year), int(month), int(day)).isoformat()
            except ValueError:
                return {}
            rows.append((event_date, title, year))
    return {"otello_financial_calendar": rows} if rows else {}


async def otello_agenda_events(repository, *, as_of_date: str) -> list[dict[str, Any]]:
    last_hour = datetime.combine(date.fromisoformat(as_of_date), time(23), ZoneInfo("Europe/Oslo"))
    cutoff = (last_hour.astimezone(UTC) + timedelta(hours=1)).replace(tzinfo=None).isoformat()
    snapshot = await repository.first(
        """
        SELECT sd.published_at, sd.url, sd.metadata_json
        FROM source_documents sd
        JOIN sources s ON s.id=sd.source_id
        WHERE s.code='NEWSWEB' AND sd.document_type='REGULATORY_NEWS'
          AND sd.external_id LIKE 'newsweb-message:%'
          AND sd.published_at < ? AND sd.title='Financial calendar' COLLATE NOCASE
          AND CASE WHEN json_valid(sd.metadata_json)
                THEN json_type(sd.metadata_json, '$.otello_financial_calendar')='array'
                     AND COALESCE(json_extract(sd.metadata_json, '$.corrected_by_message_id'), 0)=0
                ELSE 0 END
        ORDER BY sd.published_at DESC, sd.id DESC
        LIMIT 1
        """,
        (cutoff,),
    )
    if snapshot and (as_of_date < _BOOTSTRAP_DATE or snapshot["published_at"] >= _BOOTSTRAP_DATE):
        rows = json.loads(snapshot["metadata_json"])["otello_financial_calendar"]
        url = snapshot["url"]
    elif as_of_date >= _BOOTSTRAP_DATE:
        rows, url = _BOOTSTRAP_ROWS, _BOOTSTRAP_URL
    else:
        return []

    events = []
    for index, (event_date, label, year) in enumerate(rows):
        if event_date < as_of_date:
            continue
        title = _TITLES.get(label.casefold(), label)
        if quarter := _QUARTER.fullmatch(label):
            title = f"Resultatrapport {quarter[1].upper()} {year}"
        is_report = "report" in label.casefold()
        events.append({
            "id": f"otello-agenda-{url.rsplit('/', 1)[-1]}-{index}",
            "date": event_date,
            "starts_at_utc": None,
            "time_status": "NOT_PUBLISHED",
            "company": "Otello",
            "title": title,
            "category": "RESULTS" if is_report else "CORPORATE",
            "importance": "HIGH",
            "date_label": "Rapportdato" if is_report else "Hendelse",
            "confirmed": True,
            "source": "NewsWeb – Otellos finansielle kalender",
            "url": url,
        })
    return events
