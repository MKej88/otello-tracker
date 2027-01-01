"""Source-backed announcement markers; never equate a planned deadline with completion."""
from __future__ import annotations

import asyncio
import json
import re
from decimal import Decimal, InvalidOperation
from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

PROGRAM_QUERY = """
SELECT p.id, p.start_date, p.end_date, p.status, p.max_shares, sd.url, sd.metadata_json, s.name AS source_name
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
       b.cumulative_program_amount_nok, b.cumulative_program_avg_price_nok,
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
_LIMIT_REACHED = re.compile(r"\bmaximum number of shares that can be purchased under this (?:share )?buy[\s-]?back program(?:me)? has now been reached\b", re.I)
_STATED_CAP = re.compile(r"\bmaximum number of shares that can be purchased under this (?:share )?buy[\s-]?back program(?:me)? is\s+(\d+(?:[,\u00a0 ]\d{3})*)(?=\s*[.;]|\s*,?\s*all of which|$)", re.I)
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
    if not match and _LIMIT_REACHED.search(clean):
        match = _STATED_CAP.search(clean)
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


def _positive_decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result > 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


# Source-backed final statements (presentation reconciliation only). These do not
# insert trades, rewrite the ledger, or change NAV. Publication dates are Oslo dates.
_FINAL_STATEMENTS = (
    ("2025-02-03", "2025-02-19", "2025-02-19", 866690, 866690, "6576548",
     "https://live.euronext.com/en/products/equities/company-news/2025-02-19-otello-corporation-share-buyback-program-status", "COMPLETED"),
    ("2025-06-16", "2025-08-23", "2025-08-19", 5047130, 5047130, "65114879",
     "https://live.euronext.com/en/products/equities/company-news/2025-08-23-otello-corporation-share-buyback-program-status", "COMPLETED"),
    ("2025-09-22", "2026-02-03", "2026-02-03", 3689541, 3689541, "63202901",
     "https://newsweb.oslobors.no/message/664780", "COMPLETED"),
    ("2026-02-09", "2026-06-06", "2026-06-02", 3689541, 1497463, "27519982",
     "https://live.euronext.com/en/products/equities/company-news/2026-06-06-otello-corporation-share-buyback-program-status", "EXPIRED"),
    ("2026-06-08", "2026-12-14", "2026-12-14", 2192046, 2192046, "39010195",
     "https://newsweb.oslobors.no/message/688954", "COMPLETED"),
)


def _final_statement(start, as_of):
    for program_start, published, trade, cap, bought, amount, url, state in _FINAL_STATEMENTS:
        if start == program_start and published <= as_of:
            return dict(date=published, trade_date=trade, max_shares=cap, purchased_shares=bought,
                        cash_spent_nok=amount, url=url, source="Oslo Børs / Euronext", kind=state)
    return None


def _program_history(programs, purchases, starts, stops, as_of_date):
    """One row per registered program, never sum overlapping cumulative reports."""
    result = []
    by_program = {}
    for purchase in purchases:
        by_program.setdefault(purchase.get("program_id"), []).append(purchase)
    for program in programs:
        start = _date(program.get("start_date"))
        if not start or start > as_of_date:
            continue
        key = str(program["id"])
        rows = [p for p in by_program.get(program["id"], [])
                if _date(p.get("trade_date")) and start <= p["trade_date"] <= as_of_date
                and (_publication_date(p.get("published_at")) or p["trade_date"]) <= as_of_date
                and _positive_int(p.get("cumulative_program_shares")) and not _metadata(p).get("corrected_by_message_id") and _otec_source(p)[0]]
        latest = max(rows, key=lambda p: (p["trade_date"], _publication_date(p.get("published_at")) or "", p["id"]), default=None)
        bought = _positive_int(latest.get("cumulative_program_shares")) if latest else None
        cap = (_positive_int(_metadata(latest).get("max_program_shares")) if latest else None) or _positive_int(program.get("max_shares"))
        amount = _positive_decimal(latest.get("cumulative_program_amount_nok")) if latest else None
        avg = amount / bought if amount and bought else (_positive_decimal(latest.get("cumulative_program_avg_price_nok")) if latest else None)
        stop = stops.get(key)
        start_event = starts.get(start)
        source_url, source = _otec_source(latest or program)
        last_trade = latest["trade_date"] if latest else None
        final = _final_statement(start, as_of_date)
        # A confirmed exhaustion statement must reconcile BOTH numerator and denominator.
        # Never attach a partial cumulative cash amount to a confirmed final share count.
        if final:
            cap, bought = final["max_shares"], final["purchased_shares"]
            amount = _positive_decimal(final["cash_spent_nok"])
            avg = amount / bought if amount and bought else None
            last_trade = final["trade_date"]
            source_url, source = final["url"], final["source"]
        elif stop and _positive_int(stop.get("max_shares")):
            final_cap = stop["max_shares"]
            final_rows = [p for p in rows if _positive_int(p.get("cumulative_program_shares")) == final_cap
                          and (_publication_date(p.get("published_at")) or p["trade_date"]) <= stop["date"]]
            final_row = max(final_rows, key=lambda p: (p["trade_date"], p["id"]), default=None)
            cap = bought = final_cap
            amount = _positive_decimal(final_row.get("cumulative_program_amount_nok")) if final_row else None
            avg = amount / bought if amount else (_positive_decimal(final_row.get("cumulative_program_avg_price_nok")) if final_row else None)
            last_trade = final_row["trade_date"] if final_row else None
            source_url, source = stop["url"], stop["source"]
        deadline = _date(program.get("end_date"))
        newer = any(start < (_date(p.get("start_date")) or "") <= as_of_date and _otec_source(p)[0] for p in programs)
        state = ("CONFIRMED_COMPLETE" if stop else
                 "CONFIRMED_EXPIRED" if final and final["kind"] == "EXPIRED" else
                 "LIMIT_REACHED_UNCONFIRMED" if cap and bought == cap else
                 "CLOSED_UNCONFIRMED" if program.get("status") in ("COMPLETED", "CANCELLED", "SUPERSEDED") or (deadline and deadline < as_of_date) or newer else
                 "REGISTERED_ACTIVE" if program.get("status") == "ACTIVE" else "UNKNOWN")
        # Do not round 99.998% up to an apparent full 100%.
        progress = round(bought/cap*100, 4) if bought is not None and cap else None
        if progress is not None and bought < cap and progress >= 100:
            progress = 99.9999
        result.append(dict(
            id=key, start_date=start, completion_date=stop["date"] if stop else None,
            last_trade_date=last_trade,
            max_shares=cap, purchased_shares=bought,
            progress_pct=progress,
            cash_spent_nok=str(amount) if amount else None,
            average_price_nok=str(round(avg, 4)) if avg else None,
            state=state, start_url=start_event["url"] if start_event else None,
            completion_url=stop["url"] if stop else None, source_url=source_url, source=source,
            closure_date=final["date"] if final and final["kind"] == "EXPIRED" else stop["date"] if stop else None,
        ))
    return sorted(result, key=lambda p: (p["start_date"], p["id"]), reverse=True)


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
                                             category="Programslutt", source=source, url=url, max_shares=cap))

    # Historical messages already parsed into the purchase ledger: only the latest
    # recorded cumulative total reaching the documented maximum proves exhaustion.
    # An explicit per-message cap is stronger than the program's current cap.
    # Reviewed historical final notices fill missing old archive metadata, without
    # treating the expiration of a mandate as exhaustion.
    for program in programs:
        start = _date(program.get("start_date"))
        final = _final_statement(start, as_of_date)
        if final and final["kind"] == "COMPLETED":
            key = str(program["id"])
            cap = final["max_shares"]
            stop_by_program[key] = dict(id=f"buyback-end-{key}", date=final["date"], company="Otello",
                                        title=f"Tilbakekjøpsprogram fullført – {cap:,} aksjer".replace(",", " "),
                                        category="Programslutt", source=final["source"], url=final["url"], max_shares=cap)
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
            if trade and publication and start <= trade <= publication <= as_of_date and not _metadata(purchase).get("corrected_by_message_id") and _otec_source(purchase)[0]:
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
                                            category="Programslutt", source=source, url=url, max_shares=cap)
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
    return {"ready": True, "events": events, "missing_program_ends": missing_program_ends,
            "buyback_programs": _program_history(programs, purchases or [], starts, stop_by_program, as_of_date)}


async def history_events(repository) -> dict:
    programs, reports, announcements, purchases = await asyncio.gather(
        repository.all(PROGRAM_QUERY), repository.all(REPORT_QUERY),
        repository.all(ANNOUNCEMENT_QUERY), repository.all(PURCHASE_QUERY),
    )
    today = datetime.now(ZoneInfo("Europe/Oslo")).date().isoformat()
    return build_history_events(programs, reports, as_of_date=today,
                                announcements=announcements, purchases=purchases)



CASH_HISTORY_QUERY = """
SELECT c.as_of_date, c.amount_nok,
       (SELECT s.outstanding_shares FROM otello_share_counts s
        WHERE s.effective_from <= c.as_of_date
          AND (s.effective_to IS NULL OR s.effective_to >= c.as_of_date)
        ORDER BY s.effective_from DESC, s.id DESC LIMIT 1) AS shares
FROM cash_anchors c
WHERE c.anchor_type = 'REPORTED'
  AND c.id = (SELECT MAX(a.id) FROM cash_anchors a
              WHERE a.anchor_type = 'REPORTED' AND a.as_of_date = c.as_of_date)
ORDER BY c.as_of_date
"""
