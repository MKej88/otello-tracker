"""Read-only production acceptance of Brazil fiscal, parliamentary and Treasury cards."""
from __future__ import annotations
import json
import math
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"cloudflare"/"src"))
from brazil_fiscal import CODES, CATALOG, CHANNEL, day_in_brazil, summarize as fiscal_summary
from brazil_parliament import validate as parliament_validate
from brazil_treasury_yield import summarize as treasury_summary

PATHS = {"fiscal": "/api/brazil/fiscal", "parliament": "/api/brazil/parliament",
         "treasury": "/api/brazil/treasury-yield"}

def fiscal(payload,now):
    if payload["channel"] != CHANNEL or set(payload["metrics"]) != set(CODES):
        raise ValueError("fiscal metrics incomplete")
    stamp = datetime.fromisoformat(payload["fetched_at"])
    snapshot = {"schema":1,"channel":CHANNEL,"fetched_at":payload["fetched_at"],
                "as_of_date":day_in_brazil(stamp).isoformat(),"series":{}}
    for key,code in CODES.items():
        metric=payload["metrics"][key]
        if metric["sgs"]!=code or metric["source_url"]!=CATALOG[key]:
            raise ValueError("fiscal source mismatch")
        snapshot["series"][key]={"sgs":code,"rows":metric["series"]}
    expected=fiscal_summary(snapshot,now)["metrics"]
    if set(expected)!=set(CODES):
        raise ValueError("fiscal data expired")
    for key,metric in expected.items():
        actual=payload["metrics"][key]
        for field in ("date","value","reference_date_12m","change_12m_pp","source_url"):
            if actual[field]!=metric[field]:
                raise ValueError("fiscal summary mismatch")
    stale=any(metric["stale"] or payload["metrics"][key]["stale"] for key,metric in expected.items())
    return {"status":"PARTIAL" if stale else "OK","metrics":{key:{"date":m["date"],"value":m["value"],"change_12m_pp":m["change_12m_pp"]} for key,m in expected.items()}}

def parliament(payload,now):
    parliament_validate(payload,now)
    stale=payload["stale"] or now-datetime.fromisoformat(payload["fetched_at"])>timedelta(days=2)
    return {"status":"PARTIAL" if stale else "OK","as_of_date":payload["as_of_date"],
            "proposals":len(payload["proposals"]),"related_votes":len(payload["votes"])}

def treasury(payload,now):
    expected=treasury_summary(payload,now)
    if any(payload[field]!=expected[field] for field in ("value","date","comparisons","license","license_url","source_url")):
        raise ValueError("Treasury summary mismatch")
    return {"status":"PARTIAL" if expected["stale"] or payload["stale"] else "OK",
            "date":expected["date"],"value":expected["value"],"observations":len(expected["rows"]),
            "missing_comparisons":[n for n,value in expected["comparisons"].items() if value is None]}

def report(kind,payload,now):
    if not isinstance(payload,dict) or type(payload.get("ready")) is not bool:
        raise ValueError("invalid readiness")
    if not payload["ready"]:
        return {"status":"PENDING"}
    return {"fiscal":fiscal,"parliament":parliament,"treasury":treasury}[kind](payload,now)

def fetch(path):
    result=subprocess.run(["curl","-q","--silent","--show-error","--fail","--max-time","20",
        "--max-filesize","524288","--proto","=https","--header","Accept: application/json",
        "--header","Cache-Control: no-cache","--url","https://otellotracker.com"+path],
        capture_output=True,timeout=25,check=False)
    if result.returncode or len(result.stdout)>524288:
        raise ValueError("public GET failed")
    return json.loads(result.stdout)

def main():
    ok=True
    for kind,path in PATHS.items():
        try:
            result=report(kind,fetch(path),datetime.now(UTC))
        except (OSError,ValueError,KeyError,TypeError,AttributeError,OverflowError,subprocess.SubprocessError):
            result={"status":"ERROR"}
        print(json.dumps({"card":kind,**result},sort_keys=True),flush=True)
        ok=ok and result["status"]=="OK"
    return 0 if ok or "--require-ready" not in sys.argv else 1

if __name__=="__main__":
    raise SystemExit(main())
