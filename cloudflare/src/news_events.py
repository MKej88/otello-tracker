from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from time import perf_counter
from zoneinfo import ZoneInfo

from bemobi_news_translation import translate_bemobi_news
from cvm_freshness import CVM_IPE_MAX_AGE_DAYS
from newsweb_fast_check import KEY as NEWSWEB_FAST_CHECK_KEY, latest_newsweb_check
from bemobi_ir_news import STATE_KEY as IR_NEWS_STATE_KEY, official_ir_news, filing_key
from bemobi_agenda import STATE_KEY as AGENDA_STATE_KEY, agenda_events, merge_agenda_events
from otello_agenda import otello_agenda_events

CATEGORY_LABELS = {
    "RESULTS": "Resultatrapport",
    "DIVIDEND": "Utbytte",
    "JCP": "Renter på egenkapital",
    "BUYBACK": "Tilbakekjøp",
    "M_AND_A": "Oppkjøp og transaksjoner",
    "CAPITAL": "Kapital",
    "GUIDANCE": "Utsikter",
    "CORPORATE": "Selskapsmelding",
    "OTHER": "Annet",
}
OSLO_TZ = ZoneInfo("Europe/Oslo")


def _current_oslo_date(now: datetime | None = None) -> date:
    """Return the calendar date users in Norway currently see."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(OSLO_TZ).date()


MATERIAL_CATEGORIES = {"DIVIDEND", "JCP", "BUYBACK", "M_AND_A", "CAPITAL", "GUIDANCE"}
REVIEW_STATUSES = {"NEW", "REVIEW_REQUIRED"}
REASON_LABELS = {
    "DIVIDEND": "Dokumentdata identifiserer et konkret utbytte.",
    "JCP": "Dokumentdata identifiserer en konkret hendelse knyttet til renter på egenkapital.",
    "BUYBACK": "Dokumentdata identifiserer et konkret tilbakekjøp.",
    "M_AND_A": "Dokumentdata identifiserer en konkret selskapstransaksjon.",
    "CAPITAL": "Dokumentdata identifiserer en konkret kapitalhendelse.",
    "GUIDANCE": "Dokumentdata identifiserer en konkret endring i guiding.",
}


def _classification(
    category: str,
    nav_impact: str,
    processing_status: str,
    metadata: dict[str, Any],
) -> tuple[str, str, str | None]:
    """Classify only documented signals, never the filing type by itself."""
    reason = str(metadata.get("classification_reason") or "").strip()
    requires_review = metadata.get("requires_review") is True
    has_concrete_reason = (
        category in MATERIAL_CATEGORIES
        and bool(reason)
        and not requires_review
        and processing_status not in REVIEW_STATUSES
    )
    if has_concrete_reason:
        case_effect = (
            "Direkte effekt på verdi eller kontantstrøm er registrert."
            if nav_impact == "DIRECT"
            else "Den identifiserte hendelsen kan påvirke verdi, kontantstrøm eller risiko."
        )
        return "CONFIRMED_IMPORTANT", REASON_LABELS[category], case_effect
    governance_filing = str(metadata.get("cvm_category") or "").lower() in {
        "reunião da administração",
        "assembleia",
    }
    if (
        processing_status in REVIEW_STATUSES
        or category in MATERIAL_CATEGORIES
        or governance_filing
    ):
        return (
            "REVIEW",
            "Dokumentet er ikke ferdig analysert, eller mangler en konkret begrunnelse.",
            None,
        )
    return "INFORMATION", "Ingen materiell endring er identifisert.", None


def _importance(classification: str) -> str:
    return {
        "CONFIRMED_IMPORTANT": "HIGH",
        "POSSIBLY_IMPORTANT": "MEDIUM",
        "REVIEW": "LOW",
        "INFORMATION": "LOW",
    }[classification]


def _safe_url(value: Any) -> str | None:
    url = str(value or "").strip()
    return url if url.startswith(("https://", "http://")) else None


def _company_name(symbol: Any) -> str | None:
    """Return a display name only for companies covered by this dashboard."""
    return {"OTEC": "Otello", "BMOB3": "Bemobi"}.get(str(symbol or ""))


def _decode_payload(value: Any) -> dict[str, Any]:
    try:
        payload = json.loads(str(value or "{}"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _news_item(row: dict[str, Any]) -> dict[str, Any]:
    category = str(row.get("category") or "OTHER")
    nav_impact = str(row.get("nav_impact") or "NONE")
    metadata = _decode_payload(row.get("metadata_json"))
    processing_status = str(row.get("processing_status") or "NEW")
    classification, reason, case_effect = _classification(
        category, nav_impact, processing_status, metadata
    )
    headline = row.get("headline")
    summary = row.get("summary")
    if row.get("symbol") == "BMOB3":
        if row.get("summary_status") == "READY":
            headline = row.get("norwegian_title") or headline
            summary = row.get("norwegian_summary") or summary
        else:
            headline, summary = translate_bemobi_news(
                headline=headline, summary=summary, metadata=metadata
            )
    translation_status = row.get("translation_status")
    if row.get("symbol") == "BMOB3":
        if category == "JCP" and row.get("summary_status") != "READY":
            headline = "Melding til aksjonærene – renter på egenkapital"
        if row.get("summary_status") != "READY":
            summary = None
        if not translation_status:
            translation_status = "UNQUEUED"
    translated_url = (
        f"/api/bemobi-translations/{int(row['id'])}.pdf"
        if translation_status == "READY" and row.get("translated_pdf_key")
        else None
    )
    return {
        "id": int(row["id"]),
        "company": "Bemobi" if row.get("symbol") == "BMOB3" else "Otello",
        "headline": headline,
        "published_at": row.get("published_at"),
        "category": category,
        "category_label": CATEGORY_LABELS.get(category, "Annet"),
        "importance": _importance(classification),
        "classification": classification,
        "reason": reason,
        "case_effect": case_effect,
        "nav_impact": nav_impact,
        "summary": summary,
        "source": row.get("source_name") or row.get("source_code"),
        "url": _safe_url(row.get("url")),
        "original_url": _safe_url(row.get("url")),
        "translation_status": translation_status,
        "translated_pdf_url": translated_url,
        "content_type": "OFFICIAL",
        "deduplication_key": _deduplication_key(row, metadata),
    }


def _deduplication_key(row: dict[str, Any], metadata: dict[str, Any]) -> str:
    """Group exact/logical duplicates while preserving distinct material events."""
    logical_key = str(metadata.get("logical_key") or "").strip()
    if logical_key and row.get("category") not in MATERIAL_CATEGORIES:
        return f"logical:{logical_key}"
    content_hash = str(row.get("content_sha256") or "").strip()
    if content_hash:
        return f"content:{content_hash}"
    url = _safe_url(row.get("url"))
    if url:
        return f"url:{url}"
    headline = re.sub(r"\s+", " ", str(row.get("headline") or "").lower()).strip()
    published_date = str(row.get("published_at") or "")[:10]
    return f"fallback:{row.get('symbol')}:{published_date}:{headline}"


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
        "title": title,
        "category": category,
        "importance": importance,
        "date_label": date_label,
        "confirmed": confirmed,
        "source": source,
        "url": _safe_url(url),
    }


async def news_source_freshness(repository, *, now: datetime | None = None, runtime_rows=None) -> dict:
    """Measure source checks, not the age of the most recent company announcement."""
    rows, state_rows = await asyncio.gather(
        repository.all(
        """SELECT s.code, sh.checked_at, sh.status
        FROM sources s
        LEFT JOIN source_health sh ON sh.id = (
            SELECT id FROM source_health WHERE source_id = s.id
            ORDER BY checked_at DESC, id DESC LIMIT 1
        )
        WHERE s.code IN ('NEWSWEB', 'CVM', 'BEMOBI_IR')""", ()),
        # Read both independent indexed keys with one D1 binding call.
        runtime_rows if runtime_rows is not None else repository.all(
            "SELECT key,value,updated_at FROM runtime_state WHERE key IN (?,?)",
            ("cvm_ipe_archive_freshness", NEWSWEB_FAST_CHECK_KEY),
        ),
    )
    by_key = {row["key"]: row for row in state_rows}
    archive = by_key.get("cvm_ipe_archive_freshness")
    fast_newsweb = by_key.get(NEWSWEB_FAST_CHECK_KEY)
    by_code = {row["code"]: row for row in rows}
    current = now or datetime.now(UTC)
    nightly_newsweb = by_code.get("NEWSWEB", {})
    by_code["NEWSWEB"] = latest_newsweb_check(nightly_newsweb, fast_newsweb, current)
    timestamps = []
    problems = []
    # A healthy fast poll must not conceal an unresolved nightly archive/group failure.
    if (nightly_newsweb.get("status") in {"DOWN", "DEGRADED"}
            and by_code["NEWSWEB"] is not nightly_newsweb):
        problems.append("NewsWeb: avvik ved siste fullkontroll")
    for code, label, max_hours in (
        ("NEWSWEB", "NewsWeb", 2),
        ("CVM", "CVM", 36),
        ("BEMOBI_IR", "Bemobis IR-side", 36),
    ):
        row = by_code.get(code, {})
        try:
            checked = datetime.fromisoformat(str(row.get("checked_at")).replace("Z", "+00:00"))
            if checked.tzinfo is None or checked > current:
                raise ValueError("Invalid check timestamp")
        except ValueError:
            problems.append(f"{label}: kontrolltidspunkt mangler")
            continue
        timestamps.append(checked)
        if row.get("status") != "OK":
            problems.append(f"{label}: avvik ved siste kontroll")
        elif current - checked > timedelta(hours=max_hours):
            problems.append(f"{label}: kontrollen er forsinket")
    if archive:
        try:
            observed = json.loads(archive["value"])
            modified = date.fromisoformat(observed["data_date"])
            if (current.date() - modified).days > CVM_IPE_MAX_AGE_DAYS:
                problems.append(f"CVM: kildefilen er sist oppdatert {modified.isoformat()}")
        except (KeyError, ValueError, TypeError):
            problems.append("CVM: kildefilens alder kunne ikke bekreftes")
    elif current.date().isoformat() >= "2026-10-17":
        problems.append("CVM: kildefilens alder er ikke kontrollert ennå")
    return {
        # All sources have been checked at least this recently. A fast NewsWeb check
        # must not make a stopped nightly CVM/IR ingestion look current.
        "checked_at": min(timestamps).isoformat() if timestamps else None,
        "warning": "; ".join(problems) if problems else None,
    }


# The original cross-table COALESCE sort remains the exact reference and
# the fallback for later pages (deep offsets need not repeat three top-N scans).
NEWS_PAGE_QUERY = """
SELECT cn.id, cn.headline,
       COALESCE(cn.published_at, sd.published_at) AS published_at,
       cn.category, cn.nav_impact, cn.processing_status,
       cn.summary, i.symbol, sd.url, s.code AS source_code,
       s.name AS source_name, sd.metadata_json, sd.content_sha256,
       sd.translation_status, sd.summary_status, sd.norwegian_title,
       sd.norwegian_summary, sd.translated_pdf_key
FROM company_news cn
LEFT JOIN instruments i ON i.id=cn.issuer_instrument_id
JOIN source_documents sd ON sd.id=cn.source_document_id
JOIN sources s ON s.id=sd.source_id
WHERE i.symbol IN ('OTEC', 'BMOB3')
  AND s.code IN ('NEWSWEB', 'CVM', 'BEMOBI_IR')
ORDER BY COALESCE(cn.published_at, sd.published_at) DESC, cn.id DESC
LIMIT ? OFFSET ?
"""

# Each non-null issuer branch can stop after N eligible rows using the existing
# issuer/time index. Null publication dates still use the source document date,
# including NULL/NULL rows. A global top-N must be in its branch's own top-N.
# Source filtering occurs before limits; version/deduplication stays in Python.
NEWS_FIRST_PAGE_QUERY = """
WITH page_bounds AS (SELECT ? AS batch_size, ? AS page_offset),
otec AS (
    SELECT cn.id, cn.published_at
    FROM company_news cn
    CROSS JOIN source_documents sd ON sd.id=cn.source_document_id
    CROSS JOIN sources s ON s.id=sd.source_id
    WHERE cn.issuer_instrument_id=(SELECT id FROM instruments WHERE symbol='OTEC')
      AND cn.published_at IS NOT NULL
      AND s.code IN ('NEWSWEB', 'CVM', 'BEMOBI_IR')
    ORDER BY cn.published_at DESC, cn.id DESC
    LIMIT (SELECT batch_size + page_offset FROM page_bounds)
),
bemobi AS (
    SELECT cn.id, cn.published_at
    FROM company_news cn
    CROSS JOIN source_documents sd ON sd.id=cn.source_document_id
    CROSS JOIN sources s ON s.id=sd.source_id
    WHERE cn.issuer_instrument_id=(SELECT id FROM instruments WHERE symbol='BMOB3')
      AND cn.published_at IS NOT NULL
      AND s.code IN ('NEWSWEB', 'CVM', 'BEMOBI_IR')
    ORDER BY cn.published_at DESC, cn.id DESC
    LIMIT (SELECT batch_size + page_offset FROM page_bounds)
),
fallback AS (
    SELECT cn.id, sd.published_at
    FROM company_news cn
    CROSS JOIN source_documents sd ON sd.id=cn.source_document_id
    CROSS JOIN sources s ON s.id=sd.source_id
    WHERE cn.issuer_instrument_id IN (SELECT id FROM instruments WHERE symbol IN ('OTEC','BMOB3'))
      AND cn.published_at IS NULL
      AND s.code IN ('NEWSWEB', 'CVM', 'BEMOBI_IR')
    ORDER BY sd.published_at DESC, cn.id DESC
    LIMIT (SELECT batch_size + page_offset FROM page_bounds)
),
page AS (
    SELECT id, published_at
    FROM (
        SELECT * FROM otec
        UNION ALL SELECT * FROM bemobi
        UNION ALL SELECT * FROM fallback
    )
    ORDER BY published_at DESC, id DESC
    LIMIT (SELECT batch_size FROM page_bounds)
    OFFSET (SELECT page_offset FROM page_bounds)
)
SELECT cn.id, cn.headline,
       COALESCE(cn.published_at, sd.published_at) AS published_at,
       cn.category, cn.nav_impact, cn.processing_status,
       cn.summary, i.symbol, sd.url, s.code AS source_code,
       s.name AS source_name, sd.metadata_json, sd.content_sha256,
       sd.translation_status, sd.summary_status, sd.norwegian_title,
       sd.norwegian_summary, sd.translated_pdf_key
FROM page
CROSS JOIN company_news cn ON cn.id=page.id
JOIN instruments i ON i.id=cn.issuer_instrument_id
JOIN source_documents sd ON sd.id=cn.source_document_id
JOIN sources s ON s.id=sd.source_id
ORDER BY page.published_at DESC, cn.id DESC
"""


# Only fixed aggregate labels and durations leave the Worker; never SQL,
# parameters, document contents or per-document identifiers.
NEWS_TIMING_PHASES = (
    "runtime", "programs", "actions", "quarter", "agenda", "freshness",
    "otello_agenda", "ir", "pages", "merge", "handler",
)


def news_timing_header(timings: dict[str, float]) -> str:
    return ", ".join(
        f"news_{key};dur={max(0.0, min(timings[key], 120_000.0)):.2f}"
        for key in NEWS_TIMING_PHASES if key in timings
    )


async def news_and_events(
    repository,
    *,
    as_of_date: str | None = None,
    news_limit: int = 60,
    timings: dict[str, float] | None = None,
) -> dict[str, Any]:
    started = perf_counter()

    async def timed(key, awaitable):
        phase_started = perf_counter()
        try:
            return await awaitable
        finally:
            if timings is not None:
                timings[key] = timings.get(key, 0.0) + (perf_counter() - phase_started) * 1000

    today = date.fromisoformat(as_of_date) if as_of_date else _current_oslo_date()
    safe_limit = max(1, min(news_limit, 100))
    news = []
    seen_documents: set[str] = set()
    ir_equivalents: dict[str, int] = {}
    cvm_equivalent_ids: dict[str, list[int]] = {}
    batch_size = safe_limit * 3
    offset = 0

    programs_query = """
        SELECT p.id, p.start_date, p.end_date, p.status, sd.url,
               s.name AS source_name
        FROM buyback_programs p
        LEFT JOIN source_documents sd ON sd.id=p.source_document_id
        LEFT JOIN sources s ON s.id=sd.source_id
        WHERE p.end_date >= ? AND p.status='ACTIVE'
        ORDER BY p.start_date, p.id
        """
    actions_query = """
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
        """
    next_quarter_query = """
        SELECT fact_key, payload_json, source_name, source_url
        FROM bemobi_investor_facts
        WHERE fact_type='NEXT_QUARTER'
        ORDER BY COALESCE(as_of_date, published_date, '') DESC, id DESC
        LIMIT 1
        """

    # Calendar data does not depend on the news result. Start all event reads
    # before the (occasionally paginated) news read so first content only waits
    # for the slower branch, rather than paying both D1 round trips in series.
    # The four indexed runtime keys share one request-local D1 read. A Task
    # can be awaited by all three consumers without repeating the query.
    runtime_rows = asyncio.create_task(timed("runtime", repository.all(
        "SELECT key,value,updated_at FROM runtime_state WHERE key IN (?,?,?,?)",
        ("cvm_ipe_archive_freshness", NEWSWEB_FAST_CHECK_KEY, AGENDA_STATE_KEY, IR_NEWS_STATE_KEY),
    )))
    event_reads = asyncio.gather(
        timed("programs", repository.all(programs_query, (today.isoformat(),))),
        timed("actions", repository.all(actions_query, (today.isoformat(), today.isoformat()))),
        timed("quarter", repository.first(next_quarter_query)),
        timed("agenda", agenda_events(repository, as_of_date=today.isoformat(), runtime_rows=runtime_rows)),
        timed("otello_agenda", otello_agenda_events(repository, as_of_date=today.isoformat())),
        timed("freshness", news_source_freshness(repository, runtime_rows=runtime_rows)),
        timed("ir", official_ir_news(repository, target_date=today.isoformat(), runtime_rows=runtime_rows)),
    )

    # IR/CVM matching can reorder the last day. Finish that day even across SQL pages.
    cutoff_day = None
    past_cutoff = False
    while not past_cutoff:
        news_rows = await timed("pages", repository.all(
            NEWS_FIRST_PAGE_QUERY if offset == 0 else NEWS_PAGE_QUERY,
            (batch_size, offset),
        ))
        for row in news_rows:
            published_day = str(row.get("published_at") or "")[:10]
            if cutoff_day is not None and published_day != cutoff_day:
                past_cutoff = True
                break
            metadata = _decode_payload(row.get("metadata_json"))
            if metadata.get("is_latest_version") is False:
                continue
            item = _news_item(row)
            deduplication_key = str(item.pop("deduplication_key"))
            if deduplication_key in seen_documents:
                continue
            seen_documents.add(deduplication_key)
            if row.get("symbol") == "BMOB3" and metadata.get("cvm_subject"):
                equivalent = filing_key(str(metadata["cvm_subject"]), str(row.get("published_at") or ""))
                ir_equivalents[equivalent] = ir_equivalents.get(equivalent, 0) + 1
                cvm_equivalent_ids.setdefault(equivalent, []).append(item["id"])
            news.append(item)
            if len(news) == safe_limit:
                cutoff_day = published_day
        if len(news_rows) < batch_size:
            break
        offset += batch_size

    programs, actions, next_quarter, agenda, otello_agenda, freshness, (ir_items, ir_warning) = await event_reads
    merge_started = perf_counter()

    events: list[dict[str, Any]] = []
    for row in programs:
        start_date = row.get("start_date")
        if start_date and str(start_date) >= today.isoformat():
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
            if event_date and str(event_date) >= today.isoformat():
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

    if next_quarter:
        payload = _decode_payload(next_quarter.get("payload_json"))
        report_date = payload.get("report_date")
        if report_date and str(report_date) >= today.isoformat():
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

    active_program = next(
        (
            row
            for row in programs
            if row.get("start_date") and str(row["start_date"]) <= today.isoformat()
        ),
        None,
    )
    if active_program:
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

    # Bemobi IR is authoritative for its own announcements and reports. CVM
    # remains a fallback; suppress only an exact, one-to-one date/title match.
    # Do not merge separate shareholder notifications on the same day.
    ir_counts: dict[str, int] = {}
    for item in ir_items:
        key = item["deduplication_key"]
        ir_counts[key] = ir_counts.get(key, 0) + 1
    matched_cvm_ids = {
        ids[0]
        for key, ids in cvm_equivalent_ids.items()
        if len(ids) == 1 and ir_counts.get(key) == 1
    }
    # Keep the complete CVM card and its own original source rather than
    # transferring a translation between merely similar titles.
    complete_cvm_ids = {item["id"] for item in news if item["id"] in matched_cvm_ids
                        and item.get("translated_pdf_url") and item.get("summary")}
    keep_cvm_keys = {key for key, ids in cvm_equivalent_ids.items()
                     if len(ids) == 1 and ids[0] in complete_cvm_ids}
    translated_ir_keys = {item["deduplication_key"] for item in ir_items
                          if item.get("translated_pdf_url") and item.get("summary")}
    keep_cvm_keys -= translated_ir_keys
    keep_cvm_ids = {cvm_equivalent_ids[key][0] for key in keep_cvm_keys}
    news = [item for item in news if item["id"] not in matched_cvm_ids or item["id"] in keep_cvm_ids]
    for item in ir_items:
        if item.pop("deduplication_key") in keep_cvm_keys:
            continue
        if item["id"] not in seen_documents:
            seen_documents.add(item["id"])
            news.append(item)
    news.sort(
        key=lambda item: (
            str(item.get("published_at") or "")[:10],
            item.get("source") == "Bemobi IR",
            str(item.get("published_at") or ""),
        ), reverse=True,
    )
    news = news[:safe_limit]
    if ir_warning:
        freshness["warning"] = "; ".join(filter(None, (freshness.get("warning"), ir_warning)))
    events = merge_agenda_events(events + otello_agenda, agenda)
    if timings is not None:
        timings["merge"] = (perf_counter() - merge_started) * 1000
        timings["handler"] = (perf_counter() - started) * 1000
    return {
        "ready": True,
        "as_of_date": today.isoformat(),
        "freshness": freshness,
        "news": news,
        "events": events[:40],
        "counts": {"news": len(news), "events": min(len(events), 40)},
    }
