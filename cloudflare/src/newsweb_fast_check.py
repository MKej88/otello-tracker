"""Record fast NewsWeb checks separately from nightly source-group health."""
from __future__ import annotations

import json
from datetime import UTC, datetime

KEY = "newsweb_fast_check_v1"
VALID = {"OK", "DEGRADED", "DOWN"}


def classify(result):
    if not isinstance(result, dict):
        return "DOWN"
    status = result.get("status")
    if status == "partial":
        return "DEGRADED"
    if status != "ok":
        return "DOWN"
    # Real collect_newsweb_fast always returns both component outcomes.
    history = result.get("history")
    buybacks = result.get("buybacks")
    if not isinstance(history, dict) or not isinstance(buybacks, dict):
        return "DOWN"
    if any(x.get("status") != "ok" or x.get("errors") for x in (history, buybacks)):
        return "DEGRADED"
    return "OK"


async def record_newsweb_fast_check(repository, result, *, checked_at=None):
    stamp = (checked_at or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    status = classify(result)
    # Keep the last actual completed check, including failures and empty successful polls.
    # Do not let a delayed/older run overwrite a more recent observation.
    await repository.run(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
           WHERE julianday(runtime_state.updated_at) <= julianday(excluded.updated_at)""",
        (KEY, json.dumps({"status": status}, sort_keys=True), stamp),
    )
    return {"status": "ok", "check_status": status, "checked_at": stamp}


def validated_check(row, now):
    try:
        checked = datetime.fromisoformat(str(row["checked_at"]).replace("Z", "+00:00"))
        status = row["status"]
        if checked.tzinfo is None or checked > now or status not in VALID:
            return None
        return checked, status
    except (KeyError, ValueError, TypeError):
        return None


def latest_newsweb_check(nightly, fast, now):
    old = validated_check(nightly, now)
    try:
        new = validated_check({"checked_at": fast["updated_at"],
                               "status": json.loads(fast["value"])["status"]}, now)
    except (KeyError, TypeError, ValueError):
        new = None
    # Never ignore a newer nightly failure; preserve nightly group failures
    # separately from successful fast discovery (which does not check attachments).
    if new is not None and (old is None or new[0] > old[0]):
        return {"checked_at": new[0].isoformat(), "status": new[1]}
    return nightly
