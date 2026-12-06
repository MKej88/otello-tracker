"""Collect official BCB fiscal observations and publish one independently validated cache."""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from probe_brazil_fiscal_sources import fetch
from brazil_fiscal import CODES, STATE_KEY, CHANNEL, MAX_BYTES, day_in_brazil, validate


def collect(now):
    day = day_in_brazil(now)
    result = {"schema": 1, "channel": CHANNEL, "fetched_at": now.isoformat(),
              "as_of_date": day.isoformat(), "series": {}}
    for key, code in CODES.items():
        result["series"][key] = {"sgs": code, "rows": [
            {"date": observed.isoformat(), "value": value}
            for observed, value in fetch(key, day)]}
    return validate(result, now)


def publish(query, payload, now):
    validate(payload, now)
    if day_in_brazil(now).isoformat() != payload["as_of_date"]:
        raise ValueError("Not today's fiscal collection")
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    if len(raw.encode()) > MAX_BYTES:
        raise ValueError("Fiscal snapshot too large")
    result = query("""INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
                      ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at
                      WHERE julianday(excluded.updated_at)>julianday(runtime_state.updated_at)
                        AND json_extract(excluded.value,'$.series.gross_debt.rows[#-1].date') >=
                            COALESCE(json_extract(runtime_state.value,'$.series.gross_debt.rows[#-1].date'),'')
                        AND json_extract(excluded.value,'$.series.primary_financing_need.rows[#-1].date') >=
                            COALESCE(json_extract(runtime_state.value,'$.series.primary_financing_need.rows[#-1].date'),'')""",
                   (STATE_KEY, raw, payload["fetched_at"]))
    if result["meta"]["changes"] not in (0,1):
        raise ValueError("Unexpected fiscal write count")
    print("Fiscal cache: " + str(result["meta"]["changes"]) + " row updated")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("collect", "publish"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    now = datetime.now(UTC)
    if args.mode == "collect":
        payload = collect(now)
        args.file.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        print("Two official fiscal series validated")
    else:
        from reactivate_bemobi_translation_documents import d1_client
        publish(d1_client("CLOUDFLARE_API_TOKEN"),
                json.loads(args.file.read_text(encoding="utf-8")), now)


if __name__ == "__main__":
    main()
