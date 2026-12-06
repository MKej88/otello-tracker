"""Collect a bounded ODbL-derived Treasury Direct dataset; no proprietary sources."""
from __future__ import annotations
import argparse
import json
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from probe_brazil_sovereign_yield import URL, MAX_BYTES as CSV_LIMIT, NoRedirect, parse_points
from brazil_treasury_yield import (STATE_KEY,MAX_BYTES,METHOD,FAMILY,MAX_GAP,local_day,
                                   ten_year_date,estimate,validate)

def derive(points):
    grouped={}
    for (observed,family,maturity),rates in points.items():
        if family==FAMILY:
            grouped.setdefault(observed,{})[maturity]=rates
    result=[]
    for observed,maturities in sorted(grouped.items()):
        target=ten_year_date(observed)
        left=[m for m in maturities if 0<=(target-m).days<=MAX_GAP]
        right=[m for m in maturities if 0<=(m-target).days<=MAX_GAP]
        if not left or not right:
            continue
        def quote(m):
            buy,sell=maturities[m]
            return {"maturity":m.isoformat(),"buy":buy,"sell":sell}
        lower,upper=quote(max(left)),quote(min(right))
        result.append({"date":observed.isoformat(),"value":estimate(observed,lower,upper),
                       "lower":lower,"upper":upper})
    return result

def download():
    req=urllib.request.Request(URL,headers={"Accept":"text/csv,application/octet-stream,*/*;q=0.1","User-Agent":"otello-tracker/1.0"})
    with urllib.request.build_opener(NoRedirect()).open(req,timeout=60) as response:
        if response.status!=200:
            raise ValueError("Unexpected Treasury HTTP response")
        raw=response.read(CSV_LIMIT+1)
    if len(raw)>CSV_LIMIT:
        raise ValueError("Treasury CSV exceeds size limit")
    return raw

def collect(now,fetch=download):
    target=local_day(now)
    rows=derive(parse_points(fetch(),target))
    payload={"schema":1,"method":METHOD,"fetched_at":now.isoformat(),
             "as_of_date":target.isoformat(),"rows":rows}
    return validate(payload,now)

def publish(query,payload,now):
    validate(payload,now)
    if payload["as_of_date"]!=local_day(now).isoformat():
        raise ValueError("Not today's collection")
    raw=json.dumps(payload,separators=(",",":"),allow_nan=False)
    if len(raw.encode())>MAX_BYTES:
        raise ValueError("Derived dataset too large")
    result=query("""INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
                    WHERE julianday(excluded.updated_at)>julianday(runtime_state.updated_at)
                      AND json_extract(excluded.value,'$.rows[#-1].date') >=
                          COALESCE(json_extract(runtime_state.value,'$.rows[#-1].date'),'')""",
                 (STATE_KEY,raw,payload["fetched_at"]))
    if result["meta"]["changes"] not in (0,1):
        raise ValueError("Unexpected write count")
    print("Treasury estimate cache: "+str(result["meta"]["changes"])+" row updated")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=("collect","publish"))
    parser.add_argument("file",type=Path)
    args=parser.parse_args()
    now=datetime.now(UTC)
    if args.mode=="collect":
        payload=collect(now)
        args.file.write_text(json.dumps(payload,allow_nan=False),encoding="utf-8")
        print(f"Validated Treasury estimate: {len(payload['rows'])} observations through {payload['rows'][-1]['date']}")
    else:
        from reactivate_bemobi_translation_documents import d1_client
        publish(d1_client("CLOUDFLARE_API_TOKEN"),json.loads(args.file.read_text(encoding="utf-8")),now)

if __name__=="__main__":
    main()
