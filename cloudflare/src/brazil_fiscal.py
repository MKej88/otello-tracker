"""Independent BCB monthly fiscal read model; no visitor-side upstream calls."""
from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

STATE_KEY = "brazil_fiscal_snapshot_v1"
MAX_BYTES = 32768
CODES = {"gross_debt": 13762, "primary_financing_need": 5793}
CHANNEL = "BCB_GITHUB"
CATALOG = {
    "gross_debt": "https://dadosabertos.bcb.gov.br/dataset/13762-divida-bruta-do-governo-geral--pib---metodologia-utilizada-a-partir-de-2008",
    "primary_financing_need": "https://dadosabertos.bcb.gov.br/dataset/5793-nfsp-sem-desvalorizacao-cambial--pib---fluxo-acumulado-em-12-meses---resultado-primario---tota",
}


def day_in_brazil(now):
    return now.astimezone(ZoneInfo("America/Sao_Paulo")).date()


def month_number(day):
    return day.year * 12 + day.month


def validate(payload, now):
    if (not isinstance(payload, dict) or payload.get("schema") != 1
            or payload.get("channel") != CHANNEL):
        raise ValueError("Invalid fiscal snapshot")
    fetched = datetime.fromisoformat(payload["fetched_at"])
    if fetched.tzinfo is None or not timedelta(0) <= now-fetched <= timedelta(days=35):
        raise ValueError("Invalid fiscal fetch timestamp")
    target = date.fromisoformat(payload["as_of_date"])
    if target != day_in_brazil(fetched) or target > day_in_brazil(now):
        raise ValueError("Invalid fiscal reference date")
    series = payload["series"]
    if not isinstance(series, dict) or set(series) != set(CODES):
        raise ValueError("Invalid fiscal series")
    for key, code in CODES.items():
        item = series[key]
        if item["sgs"] != code or not isinstance(item["rows"], list) or not 24 <= len(item["rows"]) <= 30:
            raise ValueError("Invalid fiscal coverage")
        dates = []
        for row in item["rows"]:
            day = date.fromisoformat(row["date"])
            value = row["value"]
            if day.isoformat() != row["date"] or not target-timedelta(days=850) <= day <= target:
                raise ValueError("Invalid fiscal observation date")
            if type(value) not in (int, float) or not math.isfinite(value) or (key == "gross_debt" and value <= 0):
                raise ValueError("Invalid fiscal observation")
            dates.append(day)
        months = list(map(month_number, dates))
        if months != list(range(months[0], months[0]+len(months))):
            raise ValueError("Nonconsecutive fiscal months")
        if (target-dates[-1]).days > 95:
            raise ValueError("Invalid fiscal observation age")
    return payload


def summarize(payload, now):
    validate(payload, now)
    result = {}
    for key, code in CODES.items():
        rows = payload["series"][key]["rows"]
        latest, before = rows[-1], rows[-13]
        observed = date.fromisoformat(latest["date"])
        age = (day_in_brazil(now)-observed).days
        if age > 95:
            continue
        result[key] = {
            "sgs": code, "date": latest["date"], "value": latest["value"],
            "reference_date_12m": before["date"],
            "change_12m_pp": round(latest["value"]-before["value"], 6),
            "series": rows, "source": "Banco Central do Brasil / SGS",
            "source_url": CATALOG[key], "stale": age > 65 or now-datetime.fromisoformat(payload["fetched_at"]) > timedelta(days=3),
        }
    return {"ready": bool(result), "fetched_at": payload["fetched_at"],
            "channel": CHANNEL, "metrics": result}


async def fiscal_summary(repository, *, now=None):
    now = now or datetime.now(UTC)
    try:
        row = await repository.first(
            "SELECT value FROM runtime_state WHERE key=? AND length(CAST(value AS BLOB))<=?",
            (STATE_KEY, MAX_BYTES))
        if row:
            return summarize(json.loads(row["value"]), now)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        pass
    return {"ready": False, "reason": "fiscal_snapshot_unavailable"}
