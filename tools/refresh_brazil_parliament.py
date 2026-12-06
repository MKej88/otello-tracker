"""Fetch a disclosed sample of official proposals and votes; never infer final enactment."""
from __future__ import annotations
import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, date, timedelta
from pathlib import Path
from urllib.parse import urlencode
from probe_brazil_political_sources import get
from brazil_parliament import (STATE_KEY,BASE,THEMES,TYPES,MAX_BYTES,DAYS,LIMIT,MAX_VOTES,
                               local_day,day,clean,validate)

def request(path,params=None):
    return json.loads(get(BASE+path+("?" + urlencode(params) if params else "")))

def rows(data,limit):
    if not isinstance(data,dict) or not isinstance(data.get("dados"),list) or len(data["dados"])>limit:
        raise ValueError("Invalid list")
    return data["dados"]

def identifier(row):
    pid=row["id"]
    if type(pid) is not int or pid<=0 or row["uri"]!=BASE+"proposicoes/"+str(pid) or row["siglaTipo"] not in TYPES:
        raise ValueError("Invalid proposal list row")
    return pid

def collect(now, fetch=request):
    target=local_day(now)
    floor=target-timedelta(days=DAYS)
    def list_theme(theme):
        params={"codTema":theme,"siglaTipo":",".join(sorted(TYPES)),"dataInicio":floor.isoformat(),
                "dataFim":target.isoformat(),"itens":LIMIT,"pagina":1,"ordem":"DESC","ordenarPor":"id"}
        items=rows(fetch("proposicoes",params),LIMIT)
        ids=[identifier(item) for item in items]
        if len(ids)!=len(set(ids)):
            raise ValueError("Duplicate proposal")
        return theme,ids
    with ThreadPoolExecutor(max_workers=4) as pool:
        listings=list(pool.map(list_theme,THEMES))
        membership={}
        for theme,ids in listings:
            for pid in ids:
                membership.setdefault(pid,[]).append(theme)
        def detail(pid):
            item=fetch("proposicoes/"+str(pid))["dados"]
            if identifier(item)!=pid:
                raise ValueError("Proposal identity mismatch")
            presentation=day(item["dataApresentacao"][:10])
            status=item.get("statusProposicao") or {}
            raw=status.get("dataHora")
            changed=day(raw[:10]) if isinstance(raw,str) and len(raw)>=10 else None
            if presentation>target or (changed and changed>target):
                raise ValueError("Future proposal activity")
            if changed and floor<=changed<=target and status.get("descricaoTramitacao"):
                stamp,kind,description=changed,"procedure",clean(status["descricaoTramitacao"],300)
            elif floor<=presentation<=target:
                stamp,kind,description=presentation,"presented","Apresentação"
            else:
                return None
            return {"id":pid,"type":item["siglaTipo"],"number":item["numero"],"year":item["ano"],
                    "themes":membership[pid],"date":stamp.isoformat(),"kind":kind,
                    "summary_pt":clean(item["ementa"],500),"description_pt":description,"url":item["uri"]}
        proposals=[row for row in pool.map(detail,membership) if row is not None]
    votes={}
    if proposals:
        ids=",".join(str(row["id"]) for row in proposals)
        # Câmara vote date range must be within a single calendar year.
        for year in range(floor.year,target.year+1):
            start=max(floor,date(year,1,1))
            end=min(target,date(year,12,31))
            params={"idProposicao":ids,"dataInicio":start.isoformat(),"dataFim":end.isoformat(),
                    "itens":MAX_VOTES,"pagina":1,"ordem":"DESC","ordenarPor":"data"}
            for row in rows(fetch("votacoes",params),MAX_VOTES):
                vid=row["id"]
                observed=day(row["data"])
                if not isinstance(vid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",vid) or row["uri"]!=BASE+"votacoes/"+vid or not start<=observed<=end:
                    raise ValueError("Invalid vote")
                # Association means object OR affected proposal; never approval of the bill.
                vote={"id":vid,"date":observed.isoformat(),"description_pt":clean(row.get("descricao") or "Votação registrada",300),"url":row["uri"]}
                if vid in votes and votes[vid]!=vote:
                    raise ValueError("Conflicting vote")
                votes[vid]=vote
    payload={"schema":1,"source":"CAMARA_GITHUB","fetched_at":now.isoformat(),"as_of_date":target.isoformat(),
             "theme_codes":list(THEMES),"sample_limit":LIMIT,
             "proposals":sorted(proposals,key=lambda r:(r["date"],r["id"]),reverse=True),
             "votes":sorted(votes.values(),key=lambda r:(r["date"],r["id"]),reverse=True)[:MAX_VOTES]}
    return validate(payload,now)

def publish(query,payload,now):
    validate(payload,now)
    if payload["as_of_date"]!=local_day(now).isoformat():
        raise ValueError("Not today's collection")
    raw=json.dumps(payload,separators=(",",":"),ensure_ascii=False)
    if len(raw.encode())>MAX_BYTES:
        raise ValueError("Snapshot too large")
    result=query("""INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
                    WHERE julianday(excluded.updated_at)>julianday(runtime_state.updated_at)""",
                 (STATE_KEY,raw,payload["fetched_at"]))
    if result["meta"]["changes"] not in (0,1):
        raise ValueError("Unexpected write count")
    print("Parliament cache: "+str(result["meta"]["changes"])+" row updated")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=("collect","publish"))
    parser.add_argument("file",type=Path)
    args=parser.parse_args()
    now=datetime.now(UTC)
    if args.mode=="collect":
        payload=collect(now)
        args.file.write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
        print(f"Validated Câmara sample: {len(payload['proposals'])} proposals, {len(payload['votes'])} related votes")
    else:
        from reactivate_bemobi_translation_documents import d1_client
        publish(d1_client("CLOUDFLARE_API_TOKEN"),json.loads(args.file.read_text(encoding="utf-8")),now)

if __name__=="__main__":
    main()
