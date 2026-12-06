"""Optional FX macro data. Scheduled snapshots only; no visitor-side upstream calls."""
from __future__ import annotations

import asyncio
import csv
import io
import json
import math
from datetime import date, timedelta
from typing import Any

try:
    from .bounded_response import read_response_text
except ImportError:
    from bounded_response import read_response_text

SOURCES = {
    "nok_policy_rate": ("Norges Bank", "https://www.norges-bank.no/tema/Statistikk/Styringsrente-daglig/", "%"),
    "brent": ("EIA via FRED", "https://fred.stlouisfed.org/series/DCOILBRENTEU", "USD/fat"),
}
MAX_OBSERVATION_AGE = 7
MAX_BYTES = 128 * 1024
STATE_KEY = "fx_macro_snapshot_v1"


def parse_series(text: str, *, key: str, as_of: date) -> list[tuple[date, float]]:
    if key not in SOURCES:
        raise ValueError("Ukjent makroserie")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    fields = {str(field).strip().upper(): field for field in (reader.fieldnames or [])}
    if key == "nok_policy_rate":
        date_field, value_field = fields.get("TIME_PERIOD"), fields.get("OBS_VALUE")
        # If dimension columns are included, enforce the exact requested series.
        constraints = {"FREQ": "B", "INSTRUMENT_TYPE": "KPRA", "IR_TYPE": "KPRA",
                       "TENOR": "SD", "UNIT_MEASURE": "R"}
    else:
        date_field = fields.get("OBSERVATION_DATE") or fields.get("DATE")
        value_field = fields.get("DCOILBRENTEU")
        constraints = {}
    if not date_field or not value_field:
        raise ValueError("Uventet CSV-format")
    result: dict[date, float] = {}
    for row in reader:
        if any(str(row.get(fields[k], "")).strip() != expected
               for k, expected in constraints.items() if k in fields):
            continue
        try:
            day = date.fromisoformat(str(row[date_field]).strip())
            value = float(str(row[value_field]).strip())
        except (TypeError, ValueError):
            continue
        if not (as_of - timedelta(days=65) <= day <= as_of and math.isfinite(value)):
            continue
        if not (-5 <= value <= 30 if key == "nok_policy_rate" else 0 < value <= 500):
            continue
        if day in result and result[day] != value:
            raise ValueError("Motstridende observasjoner")
        result[day] = value
    if not result:
        raise ValueError("Ingen gyldige observasjoner")
    return sorted(result.items())


def parse_policy_rate_json(text: str, *, as_of: date) -> list[tuple[date, float]]:
    """Read exact daily key policy rate from the official SDMX-JSON series.

    Decode dimension IDs and observation indices, not localized column labels.
    Reject reserve/overnight rates, unexpected units and conflicting values.
    """
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Ugyldig Norges Bank JSON")
    root = payload.get("data")
    if not isinstance(root, dict) or "dataSets" not in root:
        root = payload
    try:
        structure = root["structure"]
        dimensions = structure["dimensions"]
        series_dims = dimensions["series"]
        observation_dims = dimensions["observation"]
        expected = {"FREQ": "B", "INSTRUMENT_TYPE": "KPRA", "TENOR": "SD", "UNIT_MEASURE": "R"}
        positions = {dim["id"]: i for i, dim in enumerate(series_dims)}
        if set(positions) != set(expected):
            raise ValueError("Uventede rentedimensjoner")
        if len(observation_dims) != 1 or observation_dims[0]["id"] != "TIME_PERIOD":
            raise ValueError("Uventet tidsdimensjon")
        times = observation_dims[0]["values"]
        rows: dict[date, float] = {}
        for dataset in root["dataSets"]:
            for series_key, series in dataset["series"].items():
                indices = [int(i) for i in series_key.split(":")]
                if len(indices) != len(series_dims) or any(i < 0 for i in indices):
                    raise ValueError("Ugyldig serienøkkel")
                actual = {key: series_dims[pos]["values"][indices[pos]]["id"] for key, pos in positions.items()}
                if actual != expected:
                    continue
                for i, attr in enumerate((structure.get("attributes") or {}).get("series") or []):
                    if attr.get("id") != "UNIT_MULT":
                        continue
                    values = series.get("attributes") or []
                    if i < len(values) and values[i] is not None:
                        if int(attr["values"][int(values[i])]["id"]) != 0:
                            raise ValueError("Uventet rentemultiplikator")
                for index, observation in series["observations"].items():
                    time_index = int(index)
                    if time_index < 0:
                        raise ValueError("Ugyldig observasjonsindeks")
                    day = date.fromisoformat(times[time_index]["id"])
                    raw = observation[0] if isinstance(observation, list) else observation
                    if raw is None:
                        continue
                    if isinstance(raw, bool):
                        raise ValueError("Ugyldig renteverdi")
                    value = float(raw)
                    if not (as_of-timedelta(days=65) <= day <= as_of and math.isfinite(value) and -5 <= value <= 30):
                        continue
                    if day in rows and rows[day] != value:
                        raise ValueError("Motstridende renteobservasjoner")
                    rows[day] = value
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Ugyldig Norges Bank SDMX-struktur") from exc
    if not rows:
        raise ValueError("Ingen gyldige styringsrenteobservasjoner")
    return sorted(rows.items())


def metric(rows: list[tuple[date, float]], *, key: str, as_of: date) -> dict[str, Any]:
    day, value = rows[-1]
    prior = next(((d, n) for d, n in reversed(rows) if d <= day - timedelta(days=30)), None)
    source, source_url, unit = SOURCES[key]
    return {
        "date": day.isoformat(), "value": value, "source": source,
        "source_url": source_url, "unit": unit,
        "stale": (as_of - day).days > MAX_OBSERVATION_AGE,
        "fallback": False,
        "reference_date_30d": prior[0].isoformat() if prior else None,
        "change_30d": round(value - prior[1], 6) if prior and key == "nok_policy_rate" else None,
        "change_30d_pct": round((value / prior[1] - 1) * 100, 6) if prior and key == "brent" else None,
    }


class SourceHttpError(RuntimeError):
    def __init__(self, status):
        self.status = int(status) if isinstance(status, (int, float)) else None
        super().__init__("HTTP error")


async def fetch_metric(key: str, *, as_of: date, fetcher=None) -> dict[str, Any]:
    start = (as_of - timedelta(days=65)).isoformat()
    end = as_of.isoformat()
    if key == "nok_policy_rate":
        url = f"https://data.norges-bank.no/api/data/IR/B.KPRA.SD.R?format=sdmx-json&startPeriod={start}&endPeriod={end}"
    else:
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id=DCOILBRENTEU&cosd={start}&coed={end}"
    if fetcher is None:
        from workers import fetch as fetcher
    accept = ("application/vnd.sdmx.data+json;version=1.0.0,application/json,*/*;q=0.8"
              if key == "nok_policy_rate" else "text/csv,*/*;q=0.5")
    response = await fetcher(url, headers={"Accept": accept})
    if not getattr(response, "ok", False):
        raise SourceHttpError(getattr(response, "status", None))
    text = await read_response_text(response, max_bytes=MAX_BYTES, label=key)
    rows = (parse_policy_rate_json(text, as_of=as_of) if key == "nok_policy_rate"
            else parse_series(text, key=key, as_of=as_of))
    return metric(rows, key=key, as_of=as_of)


async def collect_fx_macro(*, as_of: date, previous: dict | None = None, fetcher=None) -> dict:
    async def collect(key):
        failure = {}
        try:
            fresh = await asyncio.wait_for(fetch_metric(key, as_of=as_of, fetcher=fetcher), timeout=8)
            if not fresh["stale"]:
                return key, {**fresh, "status": "ok"}
            failure = {"status": "stale", "error_kind": "old_observation"}
        except TimeoutError:
            fresh = None
            failure = {"status": "error", "error_kind": "timeout"}
        except SourceHttpError as exc:
            fresh = None
            failure = {"status": "error", "error_kind": "http_error", "http_status": exc.status}
        except ValueError:
            fresh = None
            failure = {"status": "error", "error_kind": "invalid_series"}
        except Exception:
            fresh = None
            failure = {"status": "error", "error_kind": "fetch_failed"}
        old = (previous or {}).get(key)
        # Never substitute a cached price without explicitly identifying it.
        if isinstance(old, dict):
            try:
                age = (as_of - date.fromisoformat(old["date"])).days
                value = old["value"]
                if 0 <= age <= 30 and isinstance(value, (int, float)) and math.isfinite(value):
                    if fresh is None or old["date"] > fresh["date"]:
                        return key, {**{k: v for k, v in old.items() if k not in {"status", "error_kind", "http_status"}}, **failure, "fallback": True, "stale": age > MAX_OBSERVATION_AGE}
            except (KeyError, ValueError, TypeError):
                pass
        return key, {**(fresh or {"value": None, "stale": True, "fallback": False,
                                 "source": SOURCES[key][0], "source_url": SOURCES[key][1]}), **failure}
    return dict(await asyncio.gather(*(collect(key) for key in SOURCES)))


def rate_spread(selic: dict | None, nok: dict | None, *, as_of: date) -> float | None:
    try:
        if not selic or not nok or nok.get("stale") or nok.get("fallback"):
            return None
        br_day, no_day = (date.fromisoformat(item["date"]) for item in (selic, nok))
        br, no = (float(item["value"]) for item in (selic, nok))
        if not (0 <= (as_of - br_day).days <= MAX_OBSERVATION_AGE
                and 0 <= (as_of - no_day).days <= MAX_OBSERVATION_AGE
                and 0 <= br <= 50 and -5 <= no <= 30):
            return None
        return round(br - no, 6)
    except (KeyError, TypeError, ValueError):
        return None
