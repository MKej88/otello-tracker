"""Open, derived Treasury Direct nominal 10Y retail yield estimate."""
from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

STATE_KEY = "brazil_treasury_yield_v1"
SOURCE = "Tesouro Nacional / Tesouro Direto"
SOURCE_URL = "https://www.tesourotransparente.gov.br/ckan/dataset/taxas-dos-titulos-ofertados-pelo-tesouro-direto"
LICENSE_URL = "https://opendatacommons.org/licenses/odbl/1-0/"
METHOD = "nominal_coupon_morning_bid_ask_mid_linear_calendar_maturity_v1"
FAMILY = "tesouro prefixado com juros semestrais"
MAX_BYTES = 256 * 1024
WINDOW = 760
MAX_GAP = 731


def local_day(now):
    return now.astimezone(ZoneInfo("America/Sao_Paulo")).date()


def strict_day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Invalid date")
    return parsed


def ten_year_date(observed):
    try:
        return observed.replace(year=observed.year+10)
    except ValueError:
        return observed.replace(year=observed.year+10, day=28)


def estimate(observed, lower, upper):
    target = ten_year_date(observed)
    a, b = (strict_day(q["maturity"]) for q in (lower, upper))
    if not observed < a <= target <= b or (target-a).days > MAX_GAP or (b-target).days > MAX_GAP:
        raise ValueError("Maturities do not bracket ten years")
    mids = []
    for quote in (lower, upper):
        values = (quote["buy"], quote["sell"])
        if any(type(v) not in (int,float) or not math.isfinite(v) or not 0<v<100 for v in values):
            raise ValueError("Invalid quoted yield")
        mids.append(sum(values)/2)
    if a == b:
        if lower != upper:
            raise ValueError("Conflicting exact maturity")
        return round(mids[0],6)
    return round(mids[0]+(mids[1]-mids[0])*(target-a).days/(b-a).days,6)


def validate(payload, now):
    if not isinstance(payload,dict) or payload.get("schema")!=1 or payload.get("method")!=METHOD:
        raise ValueError("Invalid estimate schema")
    stamp=datetime.fromisoformat(payload["fetched_at"])
    target=strict_day(payload["as_of_date"])
    if stamp.tzinfo is None or not timedelta(0)<=now-stamp<=timedelta(days=14) or target!=local_day(stamp):
        raise ValueError("Invalid estimate snapshot timestamp")
    rows=payload["rows"]
    if not isinstance(rows,list) or not 1<=len(rows)<=WINDOW+1:
        raise ValueError("Invalid estimate coverage")
    previous=None
    for row in rows:
        observed=strict_day(row["date"])
        if not target-timedelta(days=WINDOW)<=observed<=target or observed.weekday()>=5 or (previous and observed<=previous):
            raise ValueError("Invalid observation sequence")
        expected=estimate(observed,row["lower"],row["upper"])
        value=row["value"]
        if type(value) not in (float,int) or not math.isfinite(value) or not math.isclose(value,expected,abs_tol=1e-8):
            raise ValueError("Invalid derived yield")
        previous=observed
    if (target-previous).days>7:
        raise ValueError("Stale estimate at collection")
    return payload


def summarize(payload, now):
    validate(payload,now)
    rows=payload["rows"]
    current=rows[-1]
    end=strict_day(current["date"])
    comparisons={}
    for n in (7,30,90):
        target=end-timedelta(days=n)
        prior=next((row for row in reversed(rows) if strict_day(row["date"])<=target),None)
        if prior and (target-strict_day(prior["date"])).days<=7:
            comparisons[str(n)]={"date":prior["date"],"change_bp":round((current["value"]-prior["value"])*100,4)}
        else:
            comparisons[str(n)]=None
    # Complete derivative dataset, including the quoted inputs, is publicly
    # available in this standalone JSON endpoint under ODbL, not mixed with NAV.
    return {**payload,"ready":True,"date":current["date"],"value":current["value"],
            "comparisons":comparisons,"source":SOURCE,"source_url":SOURCE_URL,
            "license":"ODbL-1.0","license_url":LICENSE_URL,
            "stale":(local_day(now)-end).days>7 or now-datetime.fromisoformat(payload["fetched_at"])>timedelta(days=3)}


async def yield_summary(repository, *, now=None):
    now=now or datetime.now(UTC)
    try:
        row=await repository.first("SELECT value FROM runtime_state WHERE key=? AND length(CAST(value AS BLOB))<=?",(STATE_KEY,MAX_BYTES))
        if row:
            return summarize(json.loads(row["value"]),now)
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError):
        pass
    return {"ready":False,"reason":"treasury_yield_snapshot_unavailable"}
