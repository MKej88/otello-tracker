"""Bounded public GET of the existing source-status endpoint; no credentials."""
from __future__ import annotations

import json
import re
import subprocess
from datetime import date, datetime

URL = "https://otellotracker.com/api/bemobi/source-status"
MAX_BYTES = 65536
KEYS = (
    "norges_bank", "b3", "euronext", "yahoo_finance", "newsweb",
    "otello_ir", "life360_ir", "ir", "result_release", "consensus", "xp_preview",
)
STATUSES = frozenset({"OK", "PARTIAL", "ERROR", "DEGRADED", "UNKNOWN", "WAITING", "BLOCKED", "SKIPPED", "NOT_REQUIRED", "INACTIVE"})


def safe_date(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2}))?", value
    ):
        return None
    try:
        if len(value) == 10:
            date.fromisoformat(value)
        else:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value


def bounded_status(value):
    return value if isinstance(value, str) and value in STATUSES else "UNRECOGNIZED"


def summarize(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise ValueError("invalid_payload")
    items = payload["items"]
    if (len(items) != len(KEYS) or any(not isinstance(item, dict) for item in items)
            or [item.get("key") for item in items] != list(KEYS)):
        raise ValueError("unexpected_source_keys")
    overall = bounded_status(payload.get("overall_status"))
    rows = [{
        "key": item["key"],
        "status": bounded_status(item.get("status")),
        "checked_at": safe_date(item.get("checked_at")),
        "last_good_at": safe_date(item.get("last_good_at")),
        "data_date": safe_date(item.get("data_date")),
        "uses_last_good": item.get("uses_last_good") if type(item.get("uses_last_good")) is bool else None,
    } for item in items]
    return {"overall_status": overall, "checked_at": safe_date(payload.get("checked_at")),
            "items": rows}


def read_public_status():
    # No redirects, credentials, config file, raw upstream output or writes.
    result = subprocess.run(
        ["curl", "-q", "--silent", "--show-error", "--fail", "--max-time", "30",
         "--max-filesize", str(MAX_BYTES), "--proto", "=https",
         "--header", "Accept: application/json", "--url", URL],
        capture_output=True, check=False, timeout=35,
    )
    if result.returncode or len(result.stdout) > MAX_BYTES:
        raise ValueError("public_get_failed")
    return summarize(json.loads(result.stdout))


def main():
    try:
        result = read_public_status()
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Kildestatus: offentlig GET eller validering feilet; ingen helsetilstand bekreftet.")
        return 1
    print(json.dumps({"overall_status": result["overall_status"], "checked_at": result["checked_at"]}, sort_keys=True))
    for row in result["items"]:
        print(json.dumps(row, sort_keys=True))
    print("Ukjente kildeområder: " + ", ".join(row["key"] for row in result["items"] if row["status"] in {"UNKNOWN", "UNRECOGNIZED"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
