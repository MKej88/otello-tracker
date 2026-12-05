"""Read-only source-backed event markers for the NAV history chart."""
from __future__ import annotations

import asyncio
import re
from datetime import date
from urllib.parse import urlsplit
from typing import Any
from zoneinfo import ZoneInfo
from datetime import datetime

PROGRAM_QUERY = """
SELECT p.id, p.start_date, p.end_date, p.status, sd.url, s.name AS source_name
FROM buyback_programs p
JOIN source_documents sd ON sd.id=p.source_document_id
JOIN sources s ON s.id=sd.source_id
ORDER BY p.start_date, p.id
"""
REPORT_QUERY = """
SELECT fact_key, published_date, source_name, source_url
FROM bemobi_investor_facts
WHERE fact_type='RESULT' AND published_date IS NOT NULL
ORDER BY published_date, fact_key
"""


def _date(value: Any) -> str | None:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (ValueError, TypeError):
        return None


def _official_url(value: Any, domains: tuple[str, ...]) -> str | None:
    try:
        url = str(value or "")
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.scheme != "https" or parsed.username or parsed.password:
            return None
        if not any(host == domain or host.endswith("." + domain) for domain in domains):
            return None
        return url
    except ValueError:
        return None


def build_history_events(programs: list[dict], reports: list[dict], *, as_of_date: str) -> dict:
    events: list[dict] = []
    missing_program_ends = 0
    for row in programs:
        url = _official_url(row.get("url"), ("oslobors.no", "euronext.com", "otellocorp.com"))
        if not url:
            continue
        start = _date(row.get("start_date"))
        end = _date(row.get("end_date"))
        source = str(row.get("source_name") or "Offisiell kilde")
        if start and start <= as_of_date:
            events.append(dict(id=f"buyback-start-{row['id']}", date=start, company="Otello",
                               title="Tilbakekjøpsprogram starter", category="Programstart", source=source, url=url))
            # Do not infer a stop from the last weekly purchase, next program or a forecast.
            # The program table's end_date is the published end date, not proof of actual cessation.
            if end and start <= end <= as_of_date:
                events.append(dict(id=f"buyback-end-{row['id']}", date=end, company="Otello",
                                   title="Tilbakekjøpsprogram – oppgitt sluttdato",
                                   category="Oppgitt programslutt", source=source, url=url))
            elif not end:
                missing_program_ends += 1

    for row in reports:
        period = str(row.get("fact_key") or "")
        published = _date(row.get("published_date"))
        url = _official_url(row.get("source_url"), ("bemobi.com.br", "cvm.gov.br", "mziq.com"))
        if not re.fullmatch(r"[1-4]Q\d{2}", period) or not published or published > as_of_date or not url:
            continue
        events.append(dict(id=f"bemobi-report-{period}", date=published, company="Bemobi",
                           title=f"Bemobi kvartalsrapport {period}", category="Kvartalsrapport",
                           source=str(row.get("source_name") or "Bemobi/CVM"), url=url))
    events.sort(key=lambda event: (event["date"], event["id"]))
    return {"ready": True, "events": events, "missing_program_ends": missing_program_ends}


async def history_events(repository) -> dict:
    programs, reports = await asyncio.gather(
        repository.all(PROGRAM_QUERY), repository.all(REPORT_QUERY)
    )
    today = datetime.now(ZoneInfo("Europe/Oslo")).date().isoformat()
    return build_history_events(programs, reports, as_of_date=today)
