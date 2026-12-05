"""Source-backed announcement markers; never equate a planned deadline with completion."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

PROGRAM_QUERY = """
SELECT p.id, p.start_date, p.max_shares, sd.url, sd.metadata_json, s.name AS source_name
FROM buyback_programs p
JOIN source_documents sd ON sd.id=p.source_document_id
JOIN sources s ON s.id=sd.source_id
ORDER BY p.start_date, p.id
"""
ANNOUNCEMENT_QUERY = """
SELECT sd.id, sd.title, sd.published_at, sd.url, sd.metadata_json, s.name AS source_name
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='NEWSWEB' AND sd.external_id LIKE 'newsweb-message:%'
  AND (lower(sd.title) LIKE '%buyback%' OR lower(sd.title) LIKE '%buy-back%'
       OR lower(sd.title) LIKE '%buy back%' OR sd.metadata_json LIKE '%buyback_lifecycle%')
ORDER BY sd.published_at, sd.id
"""
PURCHASE_QUERY = """
SELECT b.id, b.program_id, b.trade_date, b.cumulative_program_shares,
       sd.published_at, sd.url, sd.metadata_json, s.name AS source_name
FROM buybacks b JOIN source_documents sd ON sd.id=b.source_document_id
JOIN sources s ON s.id=sd.source_id
WHERE b.program_id IS NOT NULL AND b.cumulative_program_shares IS NOT NULL
ORDER BY b.trade_date, b.id
"""
REPORT_QUERY = """
SELECT fact_key, published_date, source_name, source_url
FROM bemobi_investor_facts
WHERE fact_type='RESULT' AND published_date IS NOT NULL
ORDER BY published_date, fact_key
"""

_START_TITLE = re.compile(r"\b(?:initiation|launch|commencement|start)\s+of\s+(?:(?:a|the|new|its)\s+)*(?:share\s+)?buy[\s-]?back\s+program(?:me)?\b", re.I)
_START_BODY = re.compile(r"\b(?:has\s+decided|have\s+decided|decided)\s+to\s+initiate\s+(?:(?:a|the|new|its)\s+)*(?:share\s+)?buy[\s-]?back\s+program(?:me)?\b", re.I)
_MAXIMUM = re.compile(r"\bmaximum number of shares that can be purchased(?: under this (?:share )?buy[\s-]?back program(?:me)?)? is\s+([\d, .\u00a0]+?)\s*,?\s+all of which have now been purchased\b", re.I)
_REFERENCE = re.compile(r"\bnotice(?:s)? from (\d{1,2} [A-Za-z]+ \d{4}) announcing the initiation", re.I)
_OFFICIAL_OTELLO = ("oslobors.no", "euronext.com", "otellocorp.com")


def classify_buyback_lifecycle(title: str, body: str) -> dict:
    """Persist only extracted facts, never the full copyrighted message body."""
    title = " ".join(str(title or "").split())
    clean = " ".join(str(body or "").split())
    # A status report often quotes the original initiation; never treat that as a new launch.
    if not re.search(r"\b(?:status|update|amendment|extension|continuation)\b", title, re.I):
        if _START_TITLE.search(title) or _START_BODY.search(clean):
            return {"kind": "START"}
    match = _MAXIMUM.search(clean)
    if match:
        cap = _positive_int(re.sub(r"\D", "", match.group(1)))
        if cap:
            result = {"kind": "COMPLETED", "max_shares": cap}
            reference = _REFERENCE.search(clean)
            if reference:
                try:
                    result["program_start"] = datetime.strptime(reference.group(1), "%d %B %Y").date().isoformat()
                except ValueError:
                    pass
            return result
    return {}


def _date(value: Any) -> str | None:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (ValueError, TypeError):
        return None


def _publication_date(value: Any) -> str | None:
    if not value:
        return None
    if day := _date(value):
        return day
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo:
            stamp = stamp.astimezone(ZoneInfo("Europe/Oslo"))
        return stamp.date().isoformat()
    except (ValueError, TypeError):
        return None


def _positive_int(value: Any) -> int | None:
    try:
        number = int(str(value))
        return number if number > 0 else None
    except (ValueError, TypeError):
        return None


def _metadata(row: dict) -> dict:
    try:
        raw = row.get("metadata_json") or "{}"
        value = raw if isinstance(raw, dict) else json.loads(raw)
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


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


def _otec_source(row: dict) -> tuple[str | None, str]:
    meta = _metadata(row)
    url = _official_url(row.get("url"), _OFFICIAL_OTELLO)
    if url:
        return url, str(row.get("source_name") or "Offisiell kilde")
    # A curated/mirrored record may carry an explicit link to its official original.
    url = _official_url(meta.get("canonical_euronext_url"), _OFFICIAL_OTELLO)
    return url, "Euronext / Oslo Børs"


def build_history_events(programs: list[dict], reports: list[dict], *, as_of_date: str,
                         announcements: list[dict] | None = None, purchases: list[dict] | None = None) -> dict:
    events: list[dict] = []
    starts: dict[str, dict] = {}
    explicit_stops: list[tuple[dict, dict, str, str, str]] = []
    for row in announcements or []:
        meta = _metadata(row)
        if meta.get("corrected_by_message_id"):
            continue
        day = _publication_date(row.get("published_at"))
        url, source = _otec_source(row)
        if not day or day > as_of_date or not url:
            continue
        signal = meta.get("buyback_lifecycle")
        if not isinstance(signal, dict) or not signal:
            signal = classify_buyback_lifecycle(str(row.get("title") or ""), "")
        if signal.get("kind") == "START":
            starts.setdefault(day, dict(id=f"buyback-start-{day}", date=day, company="Otello",
                                        title="Tilbakekjøpsprogram – oppstartsmelding", category="Programstart", source=source, url=url))
        elif signal.get("kind") == "COMPLETED" and _positive_int(signal.get("max_shares")):
            explicit_stops.append((row, signal, day, url, source))

    # Older program records can retain the official weekly statement that identifies
    # the original initiation date, even where the initiation announcement is absent.
    by_program: dict[Any, list[dict]] = {}
    for purchase in purchases or []:
        by_program.setdefault(purchase.get("program_id"), []).append(purchase)
    for row in programs:
        start = _date(row.get("start_date"))
        url, source = _otec_source(row)
        if not start or start > as_of_date:
            continue
        if url and start not in starts:
            starts[start] = dict(id=f"buyback-start-{start}", date=start, company="Otello",
                                 title="Tilbakekjøpsprogram – dokumentert oppstart", category="Programstart", source=source, url=url)

    events.extend(starts.values())
    stop_by_program: dict[str, dict] = {}
    # Explicit completion statement takes precedence; use its actual publication date.
    for row, signal, day, url, source in explicit_stops:
        ref = _date(signal.get("program_start"))
        cap = _positive_int(signal.get("max_shares"))
        matches = [p for p in programs if _date(p.get("start_date")) and str(p["start_date"]) <= day
                   and ((ref and p["start_date"] == ref) or (not ref and _positive_int(p.get("max_shares")) == cap))]
        # Without an explicit program reference, only a unique match is safe.
        key = str(matches[0]["id"]) if len(matches) == 1 else f"announcement-{day}-{cap}"
        stop_by_program.setdefault(key, dict(id=f"buyback-end-{key}", date=day, company="Otello",
                                             title=f"Tilbakekjøpsprogram fullført – {cap:,} aksjer".replace(",", " "),
                                             category="Programslutt", source=source, url=url))

    # Historical messages already parsed into the purchase ledger: only the latest
    # recorded cumulative total reaching the documented maximum proves exhaustion.
    # An explicit per-message cap is stronger than the program's current cap.
    missing_program_ends = 0
    for program in programs:
        key = str(program["id"])
        if key in stop_by_program:
            continue
        start = _date(program.get("start_date"))
        if not start or start > as_of_date:
            continue
        eligible = []
        for purchase in by_program.get(program["id"], []):
            trade = _date(purchase.get("trade_date"))
            publication = _publication_date(purchase.get("published_at"))
            if trade and publication and start <= trade <= publication <= as_of_date:
                eligible.append((trade, publication, purchase))
        eligible.sort(key=lambda item: (item[0], item[1], item[2]["id"]))
        if eligible:
            trade, publication, purchase = eligible[-1]
            cap = _positive_int(_metadata(purchase).get("max_program_shares")) or _positive_int(program.get("max_shares"))
            total = _positive_int(purchase.get("cumulative_program_shares"))
            url, source = _otec_source(purchase)
            if cap and total == cap and url:
                # First official publication of the final cumulative total, not a later repetition.
                matching = [(t, d, p) for t, d, p in eligible if _positive_int(p.get("cumulative_program_shares")) == cap
                            and (_positive_int(_metadata(p).get("max_program_shares")) in (None, cap)) and _otec_source(p)[0]]
                if matching:
                    trade, publication, purchase = min(matching, key=lambda item: (item[1], item[0], item[2]["id"]))
                    url, source = _otec_source(purchase)
                stop_by_program[key] = dict(id=f"buyback-end-{key}", date=publication, company="Otello",
                                            title=f"Tilbakekjøpsprogram fullført – {cap:,} av {cap:,} aksjer kjøpt".replace(",", " "),
                                            category="Programslutt", source=source, url=url)
                continue
        missing_program_ends += 1
    # Deduplicate identical same-day evidence from a directly archived message and the ledger.
    seen_stops = set()
    for event in stop_by_program.values():
        identity = (event["date"], event["url"])
        if identity not in seen_stops:
            seen_stops.add(identity)
            events.append(event)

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
    programs, reports, announcements, purchases = await asyncio.gather(
        repository.all(PROGRAM_QUERY), repository.all(REPORT_QUERY),
        repository.all(ANNOUNCEMENT_QUERY), repository.all(PURCHASE_QUERY),
    )
    today = datetime.now(ZoneInfo("Europe/Oslo")).date().isoformat()
    return build_history_events(programs, reports, as_of_date=today,
                                announcements=announcements, purchases=purchases)
