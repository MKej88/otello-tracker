"""Bounded, evidence-only historical buyback repair. No ledger/NAV writes."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta

from newsweb_client import discover_otec_messages, fetch_message
from newsweb_buybacks import (
    BUYBACK_TITLE, _NO_PURCHASE_RE, _parse_max_program_price,
    normalize_weekly_body, parse_newsweb_weekly_status,
)
from buyback_program_terms import is_program_update_title, _reference_date, parse_amended_price_cap
from history_events import classify_buyback_lifecycle

KEY = "otec_buyback_historical_repair_v1"
FIRST = "2024-06-20"
MAX_MESSAGES = 10
PREFIX = "otec-buyback-history:"
_SHARE_CAP = re.compile(r"maximum number of shares that can be purchased under this buyback program is ([\d, ]+)", re.I)


def relevant(title):
    return bool(re.search(r"\bbuy[\s-]?back\b", title or "", re.I))


def evidence(message):
    clean = normalize_weekly_body(message.body)
    lifecycle = classify_buyback_lifecycle(message.title, message.body)
    result = {"kind":"REVIEW","newsweb_message_id":message.message_id,
              "corrected_by_message_id":message.corrected_by_message_id,
              "buyback_lifecycle":lifecycle,"body_persisted":False}
    if message.corrected_by_message_id:
        return {**result,"kind":"SUPERSEDED"}
    if BUYBACK_TITLE in message.title.lower():
        if _NO_PURCHASE_RE.search(clean):
            return {**result,"kind":"NO_PURCHASES_UNSCORED"}
        try:
            p = parse_newsweb_weekly_status(clean)
            cap = _parse_max_program_price(clean)
            if not (0 < p.period_shares <= p.cumulative_program_shares <= p.max_program_shares
                    and p.program_reference_date <= p.period_start <= p.period_end <= str(message.published_at)[:10]):
                return {**result,"reason":"INCONSISTENT_WEEKLY_TOTALS"}
            return {**result,"kind":"WEEKLY","program_start":p.program_reference_date,
                    "period_start":p.period_start,"period_end":p.period_end,"shares":p.period_shares,
                    "cumulative_program_shares":p.cumulative_program_shares,
                    "max_program_shares":p.max_program_shares,"max_price_nok":str(cap) if cap and cap>0 else None}
        except (ValueError,ArithmeticError,KeyError):
            # Recover independently stated terms, but never guess the reference program.
            try:
                start = _reference_date(clean)
                cap = _parse_max_program_price(clean)
                limit = _SHARE_CAP.search(clean)
                maximum = int(re.sub(r"\D","",limit.group(1))) if limit else None
            except (ValueError,ArithmeticError):
                return {**result,"reason":"WEEKLY_PARSER_INCOMPLETE"}
            return {**result,"kind":"TERMS" if start and (cap or maximum) else "REVIEW",
                    "program_start":start,"max_program_shares":maximum,
                    "max_price_nok":str(cap) if cap and cap>0 else None,"reason":"WEEKLY_PARSER_INCOMPLETE"}
    if lifecycle.get("kind")=="START" or is_program_update_title(message.title):
        try:
            start = str(message.published_at)[:10] if lifecycle.get("kind")=="START" else _reference_date(clean)
            cap = parse_amended_price_cap(clean)
        except (ValueError,ArithmeticError):
            return {**result,"reason":"MANDATE_PARSER_INCOMPLETE"}
        limit = _SHARE_CAP.search(clean)
        maximum = int(re.sub(r"\D","",limit.group(1))) if limit else None
        return {**result,"kind":"TERMS" if start else "REVIEW","program_start":start,
                "max_program_shares":maximum,"max_price_nok":str(cap) if cap else None}
    return {**result,"kind":"LIFECYCLE_ONLY" if lifecycle else "REVIEW"}


def next_window(start,end):
    first=date.fromisoformat(start)
    next_month=(first.replace(day=28)+timedelta(days=4)).replace(day=1)
    return min(next_month-timedelta(days=1),date.fromisoformat(end)).isoformat()


async def save_state(repository,state):
    await repository.run(
        """INSERT INTO runtime_state(key,value) VALUES (?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')""",
        (KEY,json.dumps(state,sort_keys=True)),
    )


async def repair_historical_buyback_data(repository,*,target_date,fetcher=None):
    """Discover one calendar month and fetch at most ten missing messages per invocation."""
    row=await repository.first("SELECT value FROM runtime_state WHERE key=?",(KEY,))
    state=json.loads(row["value"]) if row else {"next_from":FIRST,"through":None,"messages":0,"review":0}
    end=state.get("end") or (date.fromisoformat(target_date)-timedelta(days=21)).isoformat()
    state["end"]=end
    start=max(FIRST,state["next_from"])
    state["next_from"]=start
    if start>end:
        return {"status":"skipped","reason":"historical_scan_complete",**state}
    # The shared refresh lock serializes invocations; the persisted cursor and
    # stored document IDs make repeated same-day batches safe.
    state["attempt_date"]=target_date
    await save_state(repository,state)
    stop=next_window(start,end)
    try:
        discovered=await discover_otec_messages(start,stop,fetcher=fetcher)
    except Exception as exc:
        state["last_error"]=str(exc)[:400]
        await save_state(repository,state)
        return {"status":"partial","reason":"retry_next_refresh",**state}
    items=[item for item in discovered if relevant(item.title)]
    existing=await repository.all(
        """SELECT sd.external_id FROM source_documents sd JOIN sources s ON s.id=sd.source_id
        WHERE s.code='NEWSWEB' AND sd.external_id LIKE 'otec-buyback-history:%'
        AND substr(sd.published_at,1,10) BETWEEN ? AND ?""",(start,stop))
    seen={str(item["external_id"]).split(":")[1] for item in existing}
    pending=[item for item in items if str(item.message_id) not in seen]
    written=0
    errors=[]
    for item in pending[:MAX_MESSAGES]:
        try:
            message=await fetch_message(item.message_id,fetcher=fetcher)
            if message.message_id!=item.message_id or message.issuer_sign!="OTEC":
                raise ValueError("Unexpected issuer or message ID")
            facts=evidence(message)
            await repository.create_source_document(
                source_code="NEWSWEB",external_id=f"{PREFIX}{message.message_id}",
                document_type="REGULATORY_NEWS",title=message.title,url=message.public_url,
                published_at=message.published_at,content_sha256=hashlib.sha256(message.body.encode("utf-8")).hexdigest(),
                metadata={"historical_buyback_evidence":facts,"corrected_by_message_id":message.corrected_by_message_id},
            )
            written+=1
            state["messages"]+=1
            state["review"]+=int(facts["kind"]=="REVIEW" or bool(facts.get("reason")))
        except Exception as exc:
            errors.append({"id":item.message_id,"error":str(exc)[:300]})
    state["last_error"]=errors[0]["error"] if errors else None
    if not errors and len(pending)<=MAX_MESSAGES:
        state["through"]=stop
        state["next_from"]=(date.fromisoformat(stop)+timedelta(days=1)).isoformat()
    await save_state(repository,state)
    return {"status":"partial" if errors else "ok","written":written,"remaining_in_window":max(0,len(pending)-written),"errors":errors,**state}
