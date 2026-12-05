from __future__ import annotations

import hashlib
from collections import Counter
from datetime import date, timedelta
import re
from typing import Any

from app.db.connection import get_connection
from app.db.repository import create_source_document, instrument_id
from app.newsweb.client import NewsWebMessage, discover_otec_messages, fetch_message

DEFAULT_HISTORY_START = "2020-01-01"
INCREMENTAL_OVERLAP_DAYS = 14
RETRY_FROM_STATE_KEY = "newsweb_history_retry_from"
_SPACE_RE = re.compile(r"\s+")


def _title(value: str) -> str:
    return _SPACE_RE.sub(" ", value.lower()).strip()


def classify_newsweb_message(message: NewsWebMessage) -> tuple[str, bool, str]:
    """Conservative archive classification only; never creates financial model effects."""
    title = _title(message.title)
    if any(term in title for term in (
        "annual report", "quarterly report", "quarter report", "interim report",
        "half-year report", "half year report", "financial report", "financial results",
        "1q", "2q", "3q", "4q", "q1", "q2", "q3", "q4",
    )):
        return "RESULTS", False, "result/report title"
    if any(term in title for term in (
        "buyback", "buy-back", "buy back", "purchase of own shares", "repurchase of shares"
    )):
        return "BUYBACK", False, "buyback title"
    if "jcp" in title or "interest on own capital" in title:
        return "JCP", False, "JCP title"
    if any(term in title for term in (
        "cash dividend", "ex-dividend", "ex dividend", "dividend to be paid",
        "distribution to shareholders", "return of capital"
    )):
        return "DIVIDEND", False, "distribution/dividend title"
    if any(term in title for term in (
        "share capital", "capital reduction", "share cancellation", "cancellation of shares",
        "cancellation of own shares", "treasury shares", "new share capital"
    )):
        return "CAPITAL", False, "capital/share-count title"
    # Generic "transaction" is intentionally not enough for M&A; insider notifications
    # frequently use that word as well.
    if any(term in title for term in (
        "definitive agreement to sell", "agreement to sell adcolony", "sale of adcolony",
        "completion of adcolony", "adcolony acquisition", "adcolony payment",
        "adcolony earnout", "settlement of adcolony", "bemobi ipo",
        "bemobi - result of the greenshoe", "bemobi trading commences", "filing for ipo",
        "acquisition of", "divestment of", "merger with"
    )):
        return "M_AND_A", False, "explicit business transaction title"
    if any(term in title for term in (
        "financial outlook", "outlook update", "guidance", "profit warning"
    )):
        return "GUIDANCE", False, "guidance/outlook title"
    if any(term in title for term in (
        "general meeting", "annual general meeting", "extraordinary general meeting",
        "agm", "egm", "financial calendar", "mandatory notification", "primary insider",
        "major shareholding", "large shareholder", "disclosure of shareholding",
        "notification of trade", "board of directors", "new ceo", "new cfo",
        "litigation", "lawsuit", "vewd"
    )):
        return "CORPORATE", False, "corporate/governance title"
    return "OTHER", True, "no high-confidence title rule"


def _nav_impact(category: str) -> str:
    return "POTENTIAL" if category in {
        "DIVIDEND", "JCP", "BUYBACK", "M_AND_A", "CAPITAL", "GUIDANCE"
    } else "NONE"


def _metadata(message: NewsWebMessage, category: str, reason: str, review: bool) -> dict[str, Any]:
    from app.history_events import classify_buyback_lifecycle

    lifecycle = classify_buyback_lifecycle(message.title, message.body)
    return {
        **({"buyback_lifecycle": lifecycle} if lifecycle else {}),
        "source_quality": "OFFICIAL_ORIGINAL",
        "newsweb_message_id": message.message_id,
        "news_id": message.news_id,
        "issuer_id": message.issuer_id,
        "issuer_sign": message.issuer_sign,
        "issuer_name": message.issuer_name,
        "markets": list(message.markets),
        "category_ids": list(message.category_ids),
        "attachments": [
            {"id": item.attachment_id, "name": item.name} for item in message.attachments
        ],
        "attachment_count": len(message.attachments),
        "client_announcement_id": message.client_announcement_id,
        "correction_for_message_id": message.correction_for_message_id,
        "corrected_by_message_id": message.corrected_by_message_id,
        "body_length": len(message.body),
        "archive_category": category,
        "classification_reason": reason,
        "requires_review": review,
        "body_persisted": False,
    }


def _upsert(message: NewsWebMessage, database_path: str | None) -> dict[str, Any]:
    category, review, reason = classify_newsweb_message(message)
    digest = hashlib.sha256(message.body.encode("utf-8")).hexdigest()
    processing_status = "REVIEW_REQUIRED" if review else "PARSED"
    with get_connection(database_path) as connection:
        otec_id = instrument_id(connection, "OTEC")
        document_id = create_source_document(
            connection,
            source_code="NEWSWEB",
            external_id=f"newsweb-message:{message.message_id}",
            document_type="REGULATORY_NEWS",
            title=message.title,
            url=message.public_url,
            published_at=message.published_at,
            content_sha256=digest,
            metadata=_metadata(message, category, reason, review),
        )
        connection.execute(
            """
            INSERT INTO company_news(
                issuer_instrument_id, source_document_id, headline, published_at,
                category, nav_impact, processing_status, summary, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
            ON CONFLICT(source_document_id) DO UPDATE SET
                issuer_instrument_id=excluded.issuer_instrument_id,
                headline=excluded.headline,
                published_at=excluded.published_at,
                category=excluded.category,
                nav_impact=excluded.nav_impact,
                processing_status=CASE
                    WHEN company_news.processing_status IN
                         ('APPLIED','IGNORED','REVIEW_REQUIRED')
                    THEN company_news.processing_status
                    ELSE excluded.processing_status
                END,
                summary=CASE
                    WHEN company_news.processing_status IN
                         ('APPLIED','IGNORED','REVIEW_REQUIRED')
                    THEN company_news.summary
                    ELSE NULL
                END,
                notes=CASE
                    WHEN company_news.processing_status IN
                         ('APPLIED','IGNORED','REVIEW_REQUIRED')
                    THEN company_news.notes
                    ELSE excluded.notes
                END,
                updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
            """,
            (
                otec_id, document_id, message.title, message.published_at, category,
                _nav_impact(category), processing_status,
                f"NewsWeb archive classification: {reason}. Full message body is not persisted.",
            ),
        )
        row = connection.execute(
            "SELECT id FROM company_news WHERE source_document_id=?", (document_id,)
        ).fetchone()
        connection.commit()
    return {
        "message_id": message.message_id,
        "source_document_id": document_id,
        "company_news_id": int(row["id"]),
        "category": category,
        "requires_review": review,
    }


def _latest_archived_date(database_path: str | None) -> str | None:
    with get_connection(database_path) as connection:
        row = connection.execute(
            """
            SELECT MAX(substr(sd.published_at, 1, 10)) latest_date
            FROM source_documents sd JOIN sources s ON s.id=sd.source_id
            WHERE s.code='NEWSWEB' AND sd.external_id LIKE 'newsweb-message:%'
              AND sd.document_type='REGULATORY_NEWS'
            """
        ).fetchone()
    return row["latest_date"] if row and row["latest_date"] else None


def history_start_for_refresh(
    database_path: str | None, *, default_start: str = DEFAULT_HISTORY_START
) -> str:
    latest = _latest_archived_date(database_path)
    with get_connection(database_path) as connection:
        retry_row = connection.execute(
            "SELECT value FROM runtime_state WHERE key=?",
            (RETRY_FROM_STATE_KEY,),
        ).fetchone()
    retry_from = str(retry_row["value"]) if retry_row is not None else None
    if not latest:
        normal_start = default_start
    else:
        overlap = date.fromisoformat(latest) - timedelta(days=INCREMENTAL_OVERLAP_DAYS)
        normal_start = max(default_start, overlap.isoformat())
    return min(normal_start, retry_from) if retry_from else normal_start


def _update_retry_from(
    database_path: str | None,
    *,
    start: str,
    errors: list[dict[str, Any]],
) -> None:
    with get_connection(database_path) as connection:
        existing = connection.execute(
            "SELECT value FROM runtime_state WHERE key=?",
            (RETRY_FROM_STATE_KEY,),
        ).fetchone()
        retry_from = str(existing["value"]) if existing is not None else None
        if errors:
            failed_from = min(str(item["published_at"])[:10] for item in errors)
            if retry_from is not None and start > retry_from:
                value = min(retry_from, failed_from)
            else:
                value = failed_from
            connection.execute(
                """
                INSERT INTO runtime_state(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                    updated_at=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (RETRY_FROM_STATE_KEY, value),
            )
        elif retry_from is not None and start <= retry_from:
            connection.execute(
                "DELETE FROM runtime_state WHERE key=?",
                (RETRY_FROM_STATE_KEY,),
            )
        connection.commit()


def collect_newsweb_history(
    database_path: str | None = None,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    timeout: int = 30,
    message_cache: dict[int, NewsWebMessage] | None = None,
) -> dict[str, Any]:
    """Archive every current/valid OTEC NewsWeb message from 2020 onward.

    Only structured metadata and a body hash are persisted. First run backfills from
    2020-01-01; later refreshes overlap the most recent archive date by 14 days.
    """
    end = to_date or date.today().isoformat()
    start = from_date or history_start_for_refresh(database_path)
    discovered = discover_otec_messages(start, end, timeout=timeout)
    archived: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for item in discovered:
        try:
            message = (
                message_cache.get(item.message_id)
                if message_cache is not None
                else None
            )
            if message is None:
                message = fetch_message(item.message_id, timeout=timeout)
                if message_cache is not None:
                    message_cache[item.message_id] = message
            archived.append(_upsert(message, database_path))
        except Exception as exc:
            errors.append({
                "message_id": item.message_id,
                "published_at": item.published_at,
                "title": item.title,
                "error": str(exc),
            })
    _update_retry_from(database_path, start=start, errors=errors)
    categories = Counter(item["category"] for item in archived)
    return {
        "from": start,
        "to": end,
        "discovered": len(discovered),
        "archived": len(archived),
        "errors": errors,
        "requires_review": sum(1 for item in archived if item["requires_review"]),
        "categories": dict(sorted(categories.items())),
    }


def newsweb_history_status(database_path: str | None = None) -> dict[str, Any]:
    with get_connection(database_path) as connection:
        rows = connection.execute(
            """
            SELECT cn.published_at, cn.category, cn.processing_status
            FROM company_news cn
            JOIN source_documents sd ON sd.id=cn.source_document_id
            JOIN sources s ON s.id=sd.source_id
            WHERE s.code='NEWSWEB' AND sd.external_id LIKE 'newsweb-message:%'
            ORDER BY cn.published_at
            """
        ).fetchall()
    if not rows:
        return {"status": "empty", "count": 0}
    years = Counter(str(row["published_at"])[:4] for row in rows)
    categories = Counter(str(row["category"]) for row in rows)
    return {
        "status": "ok",
        "count": len(rows),
        "from": str(rows[0]["published_at"])[:10],
        "to": str(rows[-1]["published_at"])[:10],
        "requires_review": sum(row["processing_status"] == "REVIEW_REQUIRED" for row in rows),
        "by_year": dict(sorted(years.items())),
        "by_category": dict(sorted(categories.items())),
    }
