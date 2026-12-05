"""Conservative retrospective replay of the current model, not archived forecasts."""
from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

try:
    from .buyback_model import METHOD_VERSION, point_estimate
except ImportError:
    from buyback_model import METHOD_VERSION, point_estimate
from src.oslo_calendar import oslo_bors_trading_days

START = date(2024, 6, 20)
OSLO = ZoneInfo("Europe/Oslo")
PROGRAMS = """
SELECT p.id, p.external_program_id, p.start_date, p.max_shares,
       sd.url, sd.published_at, sd.metadata_json
FROM buyback_programs p JOIN source_documents sd ON sd.id=p.source_document_id
WHERE p.start_date >= '2024-06-20' ORDER BY p.start_date, p.id
"""
PURCHASES = """
SELECT b.id,b.program_id,b.period_start,b.trade_date,b.shares,b.cumulative_program_shares,
       sd.url,sd.published_at,sd.metadata_json
FROM buybacks b JOIN source_documents sd ON sd.id=b.source_document_id
JOIN buyback_programs p ON p.id=b.program_id
WHERE p.start_date >= '2024-06-20' AND b.trade_date<=?
ORDER BY b.trade_date,b.id
"""
CAPS = """
SELECT c.program_id,c.effective_at,c.max_price_nok,sd.url,sd.published_at,sd.metadata_json
FROM buyback_program_cap_history c JOIN source_documents sd ON sd.id=c.source_document_id
JOIN buyback_programs p ON p.id=c.program_id
WHERE p.start_date >= '2024-06-20' ORDER BY c.effective_at,c.id
"""
ACTIVITY = """
SELECT m.trading_date,m.volume_shares,m.last_price_nok,m.quality
FROM market_activity m JOIN instruments i ON i.id=m.instrument_id
WHERE i.symbol='OTEC' AND m.trading_date >= '2024-06-20' AND m.trading_date<=?
ORDER BY m.trading_date, CASE WHEN m.quality='HISTORICAL_EXPORT' THEN 1 ELSE 0 END,m.id
"""


def day(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError,ValueError):
        return None


def publication(value):
    try:
        stamp=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return stamp.astimezone(OSLO).date() if stamp.tzinfo else stamp.date()
    except (TypeError,ValueError):
        return None


def meta(row):
    try:
        result=json.loads(row.get("metadata_json") or "{}")
        return result if isinstance(result,dict) else {}
    except (TypeError,ValueError):
        return {}


def official(row):
    from urllib.parse import urlsplit
    metadata=meta(row)
    if metadata.get("corrected_by_message_id"):
        return False
    for url in (row.get("url"),metadata.get("canonical_euronext_url")):
        try:
            p=urlsplit(url or "")
            if p.scheme=="https" and not p.username and not p.password and any((p.hostname or "")==d or (p.hostname or "").endswith("."+d) for d in ("oslobors.no","euronext.com","otellocorp.com")):
                return True
        except ValueError:
            pass
    return False


def number(value):
    try:
        n=float(value)
        return n if math.isfinite(n) and n>0 else None
    except (ValueError,TypeError):
        return None


def integer(value):
    n=number(value)
    return int(n) if n is not None and n.is_integer() else None


def metrics(rows):
    actual=sum(r["actual_shares"] for r in rows)
    errors=[abs(r["prediction_shares"]-r["actual_shares"]) for r in rows]
    apes=[e/r["actual_shares"] for r,e in zip(rows,errors) if r["actual_shares"]>0]
    return dict(weeks=len(rows),actual_shares=actual,predicted_shares=sum(r["prediction_shares"] for r in rows),
                wmape_pct=round(sum(errors)/actual*100,2) if actual else None,
                mae_shares=round(statistics.mean(errors),1) if errors else None,
                median_ape_pct=round(statistics.median(apes)*100,2) if apes else None,
                within_20_pct=round(sum(e<=.20 for e in apes)/len(apes)*100,1) if apes else None,
                bias_pct=round(sum(r["prediction_shares"]-r["actual_shares"] for r in rows)/actual*100,2) if actual else None)


EVIDENCE = """
SELECT sd.id,sd.url,sd.published_at,sd.metadata_json
FROM source_documents sd JOIN sources s ON s.id=sd.source_id
WHERE s.code='NEWSWEB' AND sd.external_id LIKE 'otec-buyback-history:%'
AND substr(sd.published_at,1,10)>='2024-06-20'
ORDER BY sd.published_at,sd.id
"""
REPAIR_STATE = "SELECT value FROM runtime_state WHERE key='otec_buyback_historical_repair_v1'"


def merge_repair_evidence(programs,purchases,caps,documents):
    """Repair reconstruction inputs only; preserve existing verified financial facts."""
    programs=[dict(p) for p in programs]
    purchases=[dict(p) for p in purchases]
    caps=[dict(c) for c in caps]
    by_start=defaultdict(list)
    for p in programs:
        by_start[p["start_date"]].append(p)
    terms=defaultdict(list)
    report_index=defaultdict(list)
    for r in purchases:
        report_index[(r["program_id"],r["trade_date"])].append(r)
    recovered=conflicts=review=0
    # First identify otherwise missing programs from parsed weekly reports.
    for doc in documents:
        f=meta(doc).get("historical_buyback_evidence")
        if not isinstance(f,dict) or not official(doc) or f.get("corrected_by_message_id") or f.get("kind")!="WEEKLY":
            continue
        start=day(f.get("program_start"))
        published=publication(doc.get("published_at"))
        if start and published and START<=start<=published and not by_start[start.isoformat()]:
            p={"id":f"historical-{start.isoformat()}","start_date":start.isoformat(),"external_program_id":f"otec-buyback-{start.isoformat()}",
               "url":doc["url"],"published_at":doc["published_at"],"metadata_json":"{}"}
            programs.append(p)
            by_start[start.isoformat()].append(p)
    for doc in documents:
        f=meta(doc).get("historical_buyback_evidence")
        if not isinstance(f,dict) or not official(doc) or f.get("corrected_by_message_id"):
            continue
        if f.get("kind")=="REVIEW" or f.get("reason"):
            review+=1
        start=day(f.get("program_start"))
        published=publication(doc.get("published_at"))
        if not start or not published or start>published or start<START:
            continue
        matches=by_start[start.isoformat()]
        if len(matches)!=1:
            conflicts+=1
            continue
        pid=matches[0]["id"]
        maximum=integer(f.get("max_program_shares"))
        price=number(f.get("max_price_nok"))
        row={**doc,"program_id":pid,"metadata_json":json.dumps({"max_program_shares":maximum})}
        if f.get("kind")=="WEEKLY":
            begin,end=day(f.get("period_start")),day(f.get("period_end"))
            shares,cumulative=integer(f.get("shares")),integer(f.get("cumulative_program_shares"))
            if not (begin and end and start<=begin<=end<=published and shares and cumulative and maximum and shares<=cumulative<=maximum):
                review+=1
                continue
            existing=report_index[(pid,end.isoformat())]
            if existing:
                if any(integer(r.get("shares"))!=shares or integer(r.get("cumulative_program_shares"))!=cumulative or
                       (r.get("period_start") and r["period_start"]!=begin.isoformat()) for r in existing):
                    conflicts+=1
                    continue
                for r in existing:
                    if not r.get("period_start"):
                        r["period_start"]=begin.isoformat()
                        recovered+=1
                if not any(official(r) and publication(r.get("published_at")) for r in existing):
                    for r in existing:
                        r.update(url=doc["url"],published_at=doc["published_at"],metadata_json=row["metadata_json"])
                    recovered+=1
            else:
                r={**row,"id":doc["id"],"period_start":begin.isoformat(),"trade_date":end.isoformat(),
                   "shares":shares,"cumulative_program_shares":cumulative}
                purchases.append(r)
                existing.append(r)
                recovered+=1
        if f.get("kind") in ("WEEKLY","TERMS"):
            if maximum:
                terms[pid].append(row)
            if price:
                caps.append({**row,"effective_at":doc["published_at"],"max_price_nok":price})
    caps.sort(key=lambda c:(str(c.get("effective_at") or ""),str(c.get("published_at") or "")))
    return programs,purchases,caps,terms,{"recovered_reports":recovered,"conflicting_reports":conflicts,"review_messages":review,"evidence_messages":len(documents)}


def merge_market_seed(activity,seed):
    existing={a["trading_date"] for a in activity}
    added=[a for a in seed if a["trading_date"] not in existing]
    return added+activity,len(added)


def repair_summary(details,filled,state):
    progress=json.loads(state["value"]) if state else {}
    return {**details,"market_dates_filled":filled,"through":progress.get("through"),"end":progress.get("end"),
            "next_from":progress.get("next_from"),"last_error":progress.get("last_error"),
            "scan_complete":bool(progress.get("end") and progress.get("next_from","")>progress["end"])}


def replay(programs,purchases,caps,activity,*,as_of,extra_terms=None):
    as_of=day(as_of)
    if as_of is None:
        raise ValueError("Invalid as_of")
    market={}
    for a in activity:
        d=day(a.get("trading_date"))
        if d and START<=d<=as_of and number(a.get("volume_shares")):
            market[d]=a
    by_program=defaultdict(list)
    caps_by_program=defaultdict(list)
    for r in purchases:
        by_program[r["program_id"]].append(r)
    for c in caps:
        caps_by_program[c["program_id"]].append(c)
    all_rows=[]
    skipped=Counter()
    annual_skips=defaultdict(Counter)
    program_stats=[]
    for p in programs:
        start=day(p.get("start_date"))
        if not start or start<START or start>as_of:
            continue
        history=[]
        result=[]
        reasons=Counter()
        grouped=defaultdict(list)
        def skip(reason,year):
            skipped[reason]+=1
            annual_skips[str(year)][reason]+=1
            reasons[reason]+=1
        for r in by_program[p["id"]]:
            end=day(r.get("trade_date"))
            if not end or end>as_of:
                continue
            begin=day(r.get("period_start"))
            if not begin:
                skip("MISSING_PERIOD",end.year)
                continue
            monday=begin-timedelta(days=begin.weekday())
            grouped[monday].append(r)
        for monday, reports in sorted(grouped.items()):
            friday=monday+timedelta(days=4)
            frozen=monday-timedelta(days=3)
            trading=oslo_bors_trading_days(monday,friday)
            if friday>as_of or not trading:
                continue
            # The first supported forecast requires twenty sessions within the source coverage.
            # Pre-coverage weeks are outside scope, not missing observations.
            expected=oslo_bors_trading_days(frozen-timedelta(days=60),frozen)[-20:]
            if len(expected)!=20 or expected[0]<START:
                continue
            valid=[r for r in reports if official(r) and publication(r.get("published_at")) and trading[-1]<=publication(r["published_at"])<=as_of
                   and day(r["period_start"])<=trading[0] and trading[-1]<=day(r["trade_date"])<=friday
                   and monday<=day(r["period_start"]) and integer(r.get("shares")) and integer(r.get("cumulative_program_shares"))]
            identities={(r["shares"],r["cumulative_program_shares"]) for r in valid}
            if len(identities)!=1:
                skip("NO_UNAMBIGUOUS_FULL_WEEK",monday.year)
                continue
            actual=valid[-1]
            if start>trading[0]:
                skip("PARTIAL_PROGRAM_WEEK",monday.year)
                continue
            # Only information published by the previous Friday is available to the replay.
            known=[r for r in by_program[p["id"]] if official(r) and publication(r.get("published_at")) and publication(r["published_at"])<=frozen
                   and day(r.get("trade_date")) and day(r["trade_date"])<=frozen and integer(r.get("cumulative_program_shares"))]
            known.sort(key=lambda r:(r["trade_date"],r["id"]))
            prior=known[-1] if known else None
            # Prefer a maximum explicitly retained in a then-published source. Never use today's maximum as fallback.
            max_evidence=[]
            for r in [p,*known,*(extra_terms or {}).get(p["id"],[])]:
                pub=publication(r.get("published_at"))
                m=meta(r)
                maximum=integer(m.get("max_program_shares")) or integer(m.get("max_shares"))
                if official(r) and pub and pub<=frozen and maximum:
                    max_evidence.append((pub,maximum))
            if not max_evidence:
                skip("MISSING_HISTORICAL_SHARE_LIMIT",monday.year)
                continue
            max_evidence.sort()
            if len({m for pub,m in max_evidence if pub==max_evidence[-1][0]})>1:
                skip("CONFLICTING_HISTORICAL_SHARE_LIMIT",monday.year)
                continue
            maximum=max_evidence[-1][1]
            # No assumption of zero prior purchases after the first program week.
            if prior is None and start<monday:
                skip("MISSING_PRIOR_CUMULATIVE",monday.year)
                continue
            cumulative=integer(prior.get("cumulative_program_shares")) if prior else 0
            remaining=maximum-cumulative
            if remaining<=0:
                skip("NO_KNOWN_REMAINING_CAPACITY",monday.year)
                continue
            cap_rows=[c for c in caps_by_program[p["id"]] if official(c) and publication(c.get("published_at")) and publication(c["published_at"])<=frozen
                      and publication(c.get("effective_at")) and publication(c["effective_at"])<=frozen and number(c.get("max_price_nok"))]
            if not cap_rows:
                skip("MISSING_HISTORICAL_PRICE_CAP",monday.year)
                continue
            latest_cap_day=publication(cap_rows[-1]["effective_at"])
            if len({number(c["max_price_nok"]) for c in cap_rows if publication(c["effective_at"])==latest_cap_day})>1:
                skip("CONFLICTING_HISTORICAL_PRICE_CAP",monday.year)
                continue
            cap=number(cap_rows[-1]["max_price_nok"])
            # All twenty expected sessions, not just any twenty older observations.
            if any(d not in market for d in expected):
                skip("MISSING_ADV20",monday.year)
                continue
            lookback=[market[d] for d in expected]
            close=number(lookback[-1].get("last_price_nok"))
            if close is None:
                skip("MISSING_PRIOR_CLOSE",monday.year)
                continue
            available=[h for h in history if h["published_date"]<=frozen.isoformat()]
            point=point_estimate(lookback,len(trading),remaining,available)
            raw=point["walk_forward_prediction_shares"]
            prediction=round(raw if close<=cap else 0)
            a=int(actual["shares"])
            cap_proxy=point["forecast_capacity_estimate_shares"]
            # Training uses the unblocked point-estimate utilization, just as today's production model does.
            history.append(dict(point,published_date=publication(actual["published_at"]).isoformat(),
                                actual_shares=a,forecast_utilization=a/cap_proxy if cap_proxy else 0,
                                utilization=a/point["week_start_capacity_estimate_shares"] if point["week_start_capacity_estimate_shares"] else 0,
                                absolute_error_shares=abs(raw-a)))
            result.append(dict(program_id=str(p["id"]),program_start=start.isoformat(),week_start=monday.isoformat(),
                               week_end=friday.isoformat(),actual_shares=a,prediction_shares=prediction,
                               price_cap_nok=cap,prior_close_nok=close,remaining_shares=remaining))
        all_rows.extend(result)
        program_stats.append(dict(program_id=str(p["id"]),program_start=start.isoformat(),**metrics(result),excluded=sum(reasons.values()),reasons=dict(reasons)))
    all_rows.sort(key=lambda r:(r["week_start"],r["program_id"]))
    years=[dict(year=y,**metrics([r for r in all_rows if r["week_start"].startswith(str(y))]),excluded=sum(annual_skips[str(y)].values()),reasons=dict(annual_skips[str(y)])) for y in range(START.year,as_of.year+1)]
    return dict(ready=True,kind="RECONSTRUCTED",methodology_version=METHOD_VERSION,requested_from=START.isoformat(),
                first_scored_week=all_rows[0]["week_start"] if all_rows else None,last_scored_week=all_rows[-1]["week_end"] if all_rows else None,
                market_from=min(market).isoformat() if market else None,market_to=max(market).isoformat() if market else None,
                total=metrics(all_rows),excluded=sum(skipped.values()),reasons=dict(skipped),years=years,programs=program_stats)

async def historical_validation(repository):
    import asyncio
    today=datetime.now(OSLO).date().isoformat()
    try:
        from .buyback_historical_market_seed import historical_activity_seed
    except ImportError:
        from buyback_historical_market_seed import historical_activity_seed
    programs,purchases,caps,activity,docs,state=await asyncio.gather(repository.all(PROGRAMS),repository.all(PURCHASES,(today,)),repository.all(CAPS),repository.all(ACTIVITY,(today,)),repository.all(EVIDENCE),repository.first(REPAIR_STATE))
    programs,purchases,caps,terms,details=merge_repair_evidence(programs,purchases,caps,docs)
    activity,filled=merge_market_seed(activity,historical_activity_seed())
    result=replay(programs,purchases,caps,activity,as_of=today,extra_terms=terms)
    result["historical_repair"]=repair_summary(details,filled,state)
    return result
