"""Collect official public BCB data outside the Worker, with separate read/write stages."""
from __future__ import annotations

import argparse
import asyncio
import json
import urllib.request
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import brazil_dashboard as base
import brazil_official_mirror as mirror


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Response:
    def __init__(self, response):
        self.status = response.status
        self.ok = self.status == 200
        self.headers = response.headers
        self.raw = response.read(base.MAX_RESPONSE_BYTES + 1)

    def arrayBuffer(self):
        return self.raw


async def fetch(url, *, headers):
    # Only the two exact official endpoint families used by the existing parser.
    if not (url.startswith("https://api.bcb.gov.br/dados/serie/bcdata.sgs.")
            or url.startswith(base.FOCUS_URL + "?")):
        raise ValueError("Unapproved BCB URL")
    def request():
        with urllib.request.build_opener(NoRedirect()).open(
            urllib.request.Request(url, headers=headers), timeout=15
        ) as response:
            return Response(response)
    return await asyncio.to_thread(request)


async def collect():
    day = base._default_as_of_date().isoformat()
    # Match the production v2 choice of seasonally adjusted services series.
    base.SERIES["ibc_services"]["code"] = mirror.SERIES["ibc_services"]
    metrics = {}
    for key in mirror.SERIES:
        metrics[key] = await base._load_sgs_series(key, as_of_date=day, fetcher=fetch)
    focus = await base._load_focus(day, require_complete=True, fetcher=fetch)
    ref = date.fromisoformat(focus["focus_meta"]["ref_date"])
    history = {}
    for n in (7, 30):
        target = (ref - timedelta(days=n)).isoformat()
        history[target] = await base._load_focus(target, current_year=int(day[:4]),
                                                 require_complete=True, fetcher=fetch)
    payload = {"schema":1, "fetched_at":datetime.now(UTC).isoformat(), "as_of_date":day,
               "metrics":metrics, "focus":focus, "history":history}
    if not mirror.validate(payload, now=datetime.now(UTC), as_of_date=day):
        raise ValueError("Incomplete or invalid official mirror")
    return payload


def reserve_current_today(query, now):
    day = base._default_as_of_date(now).isoformat()
    rows = query("""SELECT value FROM runtime_state
                    WHERE key=? AND length(CAST(value AS BLOB))<=?
                    LIMIT 1""", (mirror.STATE_KEY, mirror.MAX_BYTES))["results"]
    if len(rows) != 1:
        return False
    try:
        payload = json.loads(rows[0]["value"])
        return (isinstance(payload, dict) and payload.get("as_of_date") == day
                and mirror.validate(payload, now=now, as_of_date=day) is not None)
    except (KeyError, TypeError, ValueError):
        return False


def needed(query, now):
    # Extract only bounded status fields; never download the large dashboard snapshot.
    rows = query("""SELECT json_extract(rs.value,'$.generated_at') AS generated_at,
                         json_extract(j.value,'$.http_status') AS http_status,
                         json_extract(j.value,'$.live_ready') AS live_ready
                    FROM runtime_state rs, json_each(
                         CASE WHEN json_valid(rs.value) THEN rs.value ELSE '{}' END,
                         CASE WHEN rs.key='brazil_sgs_http_diagnostics_v1'
                              THEN '$.sources' ELSE '$.source_status' END) j
                    WHERE rs.key IN ('brazil_sgs_http_diagnostics_v1','brazil_dashboard_snapshot_v1')
                      AND ((rs.key='brazil_sgs_http_diagnostics_v1' AND j.key IN ('selic','ipca_12m','ibc_br','ibc_services'))
                           OR (rs.key='brazil_dashboard_snapshot_v1' AND j.key='focus'))
                    LIMIT 5""", ())["results"]
    for row in rows:
        try:
            stamp = mirror.timestamp(row["generated_at"])
            if (timedelta(0) <= now-stamp <= timedelta(hours=6)
                    and row["http_status"] == 403 and not row["live_ready"]):
                return not reserve_current_today(query, now)
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return False


def publish(query, payload, now):
    if not mirror.validate(payload, now=now, as_of_date=base._default_as_of_date(now).isoformat()):
        raise ValueError("Invalid or expired official mirror")
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode()) > mirror.MAX_BYTES:
        raise ValueError("Official mirror too large")
    result = query("""INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
                       ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                       WHERE julianday(excluded.updated_at)>julianday(runtime_state.updated_at)
                       AND json_extract(excluded.value,'$.focus.focus_meta.ref_date') >=
                           COALESCE(json_extract(runtime_state.value,'$.focus.focus_meta.ref_date'),'')
                       """, (mirror.STATE_KEY, encoded, payload["fetched_at"]))
    changes = result["meta"]["changes"]
    if changes not in (0, 1):
        raise ValueError("Unexpected mirror write count")
    print(f"BCB-reserve: {changes} rad oppdatert; Focus {payload['focus']['focus_meta']['ref_date']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("check", "collect", "publish"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.mode == "collect":
        payload = asyncio.run(collect())
        args.file.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        print("Fire SGS-serier og tre komplette Focus-snapshots validert")
        return
    from reactivate_bemobi_translation_documents import d1_client
    if args.mode == "check":
        result = needed(d1_client("CLOUDFLARE_READ_TOKEN"), datetime.now(UTC))
        args.file.write_text("needed=" + str(result).lower() + "\n", encoding="utf-8")
        print("BCB-reserve nødvendig: " + str(result))
    else:
        publish(d1_client("CLOUDFLARE_API_TOKEN"),
                json.loads(args.file.read_text(encoding="utf-8")), datetime.now(UTC))


if __name__ == "__main__":
    main()
