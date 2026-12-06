"""Read-only, bounded checks of the actual served optional FX macro data and public sources."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from urllib.request import Request, urlopen

from fx_macro_sources import fetch_metric

API = "https://otellotracker.com/api/brazil/dashboard"
MAX_API_BYTES = 2_000_000
FIELDS = ("value", "date", "status", "stale", "fallback", "error_kind", "http_status", "source", "reference_date_30d", "change_30d", "change_30d_pct")


def download(url, headers=None, limit=MAX_API_BYTES):
    request = Request(url, headers={"User-Agent": "OtelloTracker-readonly-macro-check/1.0", **(headers or {})})
    with urlopen(request, timeout=12) as response:
        content = response.read(limit + 1)
        if len(content) > limit:
            raise ValueError("response_too_large")
        return content, response.status


class Response:
    def __init__(self, content, status):
        self.content = content
        self.status = status
        self.ok = 200 <= status < 300

    async def text(self):
        return self.content.decode("utf-8-sig")


async def fetcher(url, headers=None):
    content, status = await asyncio.to_thread(download, url, headers, 128 * 1024)
    return Response(content, status)


def safe_fields(item):
    if not isinstance(item, dict):
        return {}
    return {key: item[key] for key in FIELDS if key in item}


async def probe_source(key, target):
    try:
        result = await fetch_metric(key, as_of=target, fetcher=fetcher)
        return {"outcome": "stale" if result.get("stale") else "ok", **safe_fields(result)}
    except Exception as exc:
        status = getattr(exc, "code", getattr(exc, "status", None))
        return {"outcome": "unavailable", "error_kind": type(exc).__name__,
                **({"http_status": status} if isinstance(status, int) else {})}


async def main():
    now = datetime.now(UTC)
    report = {"checked_at": now.isoformat()}
    try:
        content, status = await asyncio.to_thread(download, API, {"Accept": "application/json", "Cache-Control": "no-cache"})
        payload = json.loads(content)
        macro = payload.get("fx_macro") or {}
        report["production"] = {
            "http_status": status, "ready": payload.get("ready"),
            "as_of_date": payload.get("as_of_date"),
            "generated_at": payload.get("generated_at"),
            "snapshot_stale": payload.get("snapshot_stale"),
            "fx_macro_generated_at": payload.get("fx_macro_generated_at"),
            "selic": safe_fields((payload.get("metrics") or {}).get("selic")),
            "nok_policy_rate": safe_fields(macro.get("nok_policy_rate")),
            "brent": safe_fields(macro.get("brent")),
            "rate_spread_pp": macro.get("rate_spread_pp"),
        }
    except Exception as exc:
        report["production"] = {"error_kind": type(exc).__name__}
    keys = ("nok_policy_rate", "brent")
    report["direct_public_sources"] = dict(zip(keys, await asyncio.gather(*(probe_source(key, now.date()) for key in keys))))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    prod = report["production"]
    missing = [key for key in keys if not isinstance(prod.get(key), dict) or prod[key].get("value") is None]
    if prod.get("rate_spread_pp") is None:
        missing.append("rate_spread_pp")
    if missing:
        print("::warning::Production macro values not verified: " + ", ".join(missing))
    else:
        print("Production macro values present; inspect observation dates and source status above.")


if __name__ == "__main__":
    asyncio.run(main())
