"""Independent, bounded parliamentary activity snapshot (official Câmara API)."""
from __future__ import annotations
import json
import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

STATE_KEY = "brazil_parliament_snapshot_v1"
BASE = "https://dadosabertos.camara.leg.br/api/v2/"
THEMES = {40:"Økonomi",70:"Offentlige finanser og budsjett",66:"Industri, handel og tjenester",
          55:"Internasjonale relasjoner og utenrikshandel",52:"Pensjon og sosiale ytelser"}
TYPES = {"PL","PLP","PEC","MPV"}
MAX_BYTES = 96 * 1024
DAYS = 30
LIMIT = 3
MAX_VOTES = 20

def local_day(now):
    return now.astimezone(ZoneInfo("America/Sao_Paulo")).date()

def day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("Invalid day")
    return parsed

def clean(value, limit):
    if not isinstance(value, str):
        raise ValueError("Invalid text")
    value = " ".join(value.split())
    if not value:
        raise ValueError("Empty text")
    return value[:limit]

def validate(payload, now):
    if not isinstance(payload, dict) or payload.get("schema") != 1 or payload.get("source") != "CAMARA_GITHUB":
        raise ValueError("Invalid parliamentary snapshot")
    stamp = datetime.fromisoformat(payload["fetched_at"])
    target = day(payload["as_of_date"])
    if stamp.tzinfo is None or not timedelta(0) <= now-stamp <= timedelta(days=7) or target != local_day(stamp):
        raise ValueError("Invalid snapshot age")
    floor = target-timedelta(days=DAYS)
    if payload.get("theme_codes") != list(THEMES) or payload.get("sample_limit") != LIMIT:
        raise ValueError("Invalid scope")
    rows = payload["proposals"]
    votes = payload["votes"]
    if not isinstance(rows,list) or len(rows)>len(THEMES)*LIMIT or not isinstance(votes,list) or len(votes)>MAX_VOTES:
        raise ValueError("Invalid size")
    seen = set()
    for row in rows:
        pid = row["id"]
        if type(pid) is not int or pid <= 0 or pid in seen or row["type"] not in TYPES:
            raise ValueError("Invalid proposal")
        seen.add(pid)
        themes = row["themes"]
        if not isinstance(themes,list) or not themes or len(themes)!=len(set(themes)) or not all(type(t) is int and t in THEMES for t in themes):
            raise ValueError("Invalid themes")
        if type(row["number"]) is not int or row["number"]<=0 or type(row["year"]) is not int or not 1900<=row["year"]<=target.year:
            raise ValueError("Invalid reference")
        if not floor<=day(row["date"])<=target or row["url"]!=BASE+"proposicoes/"+str(pid):
            raise ValueError("Invalid proposal date or link")
        if row["kind"] not in ("presented","procedure"):
            raise ValueError("Invalid event type")
        for key,size in (("summary_pt",500),("description_pt",300)):
            if row[key]!=clean(row[key],size):
                raise ValueError("Invalid text length")
    seen_votes = set()
    for row in votes:
        vid = row["id"]
        if not isinstance(vid,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",vid) or vid in seen_votes:
            raise ValueError("Invalid vote identifier")
        seen_votes.add(vid)
        if row["url"]!=BASE+"votacoes/"+vid or not floor<=day(row["date"])<=target:
            raise ValueError("Invalid vote date or link")
        if row["description_pt"]!=clean(row["description_pt"],300):
            raise ValueError("Invalid vote text")
    if votes and not rows:
        raise ValueError("Unlinked sample")
    return payload

async def parliament_summary(repository, *, now=None):
    now = now or datetime.now(UTC)
    try:
        row = await repository.first("SELECT value FROM runtime_state WHERE key=? AND length(CAST(value AS BLOB))<=?",(STATE_KEY,MAX_BYTES))
        if row:
            payload=validate(json.loads(row["value"]),now)
            return {**payload,"ready":True,"stale":now-datetime.fromisoformat(payload["fetched_at"])>timedelta(days=2)}
    except (KeyError,TypeError,ValueError,AttributeError,OverflowError):
        pass
    return {"ready":False,"reason":"parliament_snapshot_unavailable"}
