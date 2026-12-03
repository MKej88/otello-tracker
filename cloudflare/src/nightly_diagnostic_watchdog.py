"""Independent, bounded morning check of the GitHub diagnosis deadline."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from bounded_response import read_response_text

ISSUE_URL = "https://api.github.com/repos/MKej88/otello-tracker/issues/164"
STATE_PREFIX = "nightly_diagnostic_watchdog_v1:"


def watchdog_due(now: datetime) -> bool:
    # 08:30/09:00 CET, 09:30/10:00 CEST; after the 06:45 UTC daily diagnosis.
    return now.astimezone(UTC).strftime("%H:%M") in {"07:30", "08:00"}


def target_date(now: datetime) -> str:
    return (now.astimezone(UTC).date() - timedelta(days=1)).isoformat()


def published_for_target(body: str, now: datetime) -> bool:
    day = target_date(now)
    published = re.search(r"(?m)^- Publisert: `([^\n`]+)`$", body)
    if not published:
        return False
    try:
        stamp = datetime.fromisoformat(published.group(1).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return False
        deadline = now.astimezone(UTC).replace(hour=6, minute=45, second=0, microsecond=0)
        if not deadline <= stamp <= now.astimezone(UTC) + timedelta(minutes=5):
            return False
    except ValueError:
        return False
    return bool(
        re.search(r"(?m)^- Datadato: `" + re.escape(day) + r"`$", body)
        and re.search(r"(?m)^- Run-ID: `[0-9]+`$", body)
        and re.search(r"(?m)^- Samlet status: \*\*(OK|ADVARSEL|AVVIK)\*\*$", body)
        and "| GitHub Actions – diagnose | success |" in body
        and re.search(r"(?m)^\| D1-produksjonsdiagnose \| (OK|ADVARSEL|AVVIK) \|$", body)
    )


async def read_issue() -> str:
    from workers import fetch
    response = await fetch(
        ISSUE_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "otello-tracker-watchdog/1.0",
                 "Cache-Control": "no-cache"},
    )
    if not response.ok:
        raise RuntimeError("GitHub HTTP " + str(response.status))
    data = json.loads(await read_response_text(response, max_bytes=128 * 1024, label="GitHub status"))
    if not isinstance(data, dict) or data.get("number") != 164 or not isinstance(data.get("body"), str):
        raise ValueError("Unexpected GitHub issue response")
    return data["body"]


async def local_diagnosis(repository, day: str) -> dict:
    """Read recorded D1 evidence; do not start ingestion or change financial data."""
    jobs = await repository.all(
        """SELECT id, status, started_at, finished_at,
                  json_extract(metadata_json, '$.trigger') AS trigger,
                  json_extract(metadata_json, '$.preflight.ready') AS preflight_ready,
                  json_extract(metadata_json, '$.nav.status') AS nav_status,
                  json_extract(metadata_json, '$.source_health') AS source_health
           FROM job_runs WHERE job_name='cloudflare_full_refresh'
             AND json_valid(metadata_json)
             AND json_extract(metadata_json, '$.target_date')=?
           ORDER BY id DESC LIMIT 5""", (day,),
    )
    fast = await repository.first(
        """SELECT status, started_at, finished_at FROM job_runs
           WHERE job_name='cloudflare_fast_refresh' ORDER BY id DESC LIMIT 1"""
    )
    latest = jobs[0] if jobs else None
    return {"full_status": latest["status"] if latest else "MANGLER",
            "full_job": latest, "recorded_attempts": len(jobs),
            "fast_job": fast, "scope": "recorded_d1_only"}


async def send_alert(env, day: str, reason: str, evidence: dict) -> dict:
    from status_email import _env_text
    recipient = _env_text(env, "STATUS_EMAIL_TO")
    sender = _env_text(env, "STATUS_EMAIL_FROM")
    binding = getattr(env, "STATUS_EMAIL", None)
    if not recipient or not sender or binding is None:
        return {"status": "not_configured"}
    from js import Object
    from pyodide.ffi import to_js
    job = evidence.get("full_job") or {}
    fast = evidence.get("fast_job") or {}
    text = "\n".join([
        "Cloudflares uavhengige fristkontroll har ikke kunnet bekrefte GitHub-diagnosen.",
        f"Datadato: {day}",
        f"Årsak: {reason}",
        f"Fulloppdatering i D1: {evidence.get('full_status', 'UKJENT')}",
        f"Jobb-ID: {job.get('id', '-')}; slutt: {job.get('finished_at') or '-'}",
        f"Lagret NAV-status: {job.get('nav_status') or '-'}; preflight ready: {job.get('preflight_ready')}",
        f"Lagret kildehelse: {job.get('source_health') or '-'}",
        f"Siste hurtigoppdatering: {fast.get('status', 'UKJENT')}; slutt: {fast.get('finished_at') or '-'}",
        "Dette er en avgrenset reservekontroll av lagrede data, ikke en full GitHub-diagnose.",
        "Ingen ny fulloppdatering er startet. Kontroller #164 og #977.",
        "https://github.com/MKej88/otello-tracker/issues/164",
    ])
    payload = to_js({"to": recipient, "from": {"email": sender, "name": "Otello Tracker"},
                     "subject": f"OtelloTracker – manglende diagnose {day}", "text": text},
                    dict_converter=Object.fromEntries)
    await binding.send(payload)
    return {"status": "sent"}


async def run_watchdog(env, *, now: datetime, repository=None, reader=read_issue,
                       notifier=send_alert) -> dict:
    if not watchdog_due(now):
        return {"status": "skipped", "reason": "not_due"}
    if repository is None:
        from repository import D1WriteRepository

        repository = D1WriteRepository(env.DB)
    repo = repository
    day = target_date(now)
    key = STATE_PREFIX + day
    # The second morning tick can recover from a missed first tick. A claimed
    # alert is never sent twice, including ambiguous provider responses.
    if await repo.first("SELECT value FROM runtime_state WHERE key=?", (key,)):
        return {"status": "skipped", "reason": "already_claimed", "target_date": day}
    try:
        body = await asyncio.wait_for(reader(), timeout=15)
        if published_for_target(body, now):
            return {"status": "published", "target_date": day}
        reason = "GitHub-rapport mangler eller er ufullstendig for forventet datadato"
    except Exception as exc:
        reason = "GitHub-status kunne ikke leses (" + type(exc).__name__ + ")"
    try:
        evidence = await asyncio.wait_for(local_diagnosis(repo, day), timeout=20)
    except Exception as exc:
        evidence = {"full_status": "UKJENT", "error_type": type(exc).__name__}
    token = uuid4().hex
    claim = json.dumps({"token": token, "status": "claimed", "reason": reason,
                        "evidence": evidence}, ensure_ascii=False, default=str)
    await repo.run("INSERT OR IGNORE INTO runtime_state(key,value) VALUES (?,?)", (key, claim))
    row = await repo.first("SELECT value FROM runtime_state WHERE key=?", (key,))
    if not row or row.get("value") != claim:
        return {"status": "skipped", "reason": "claimed_by_other", "target_date": day}
    try:
        delivery = await asyncio.wait_for(notifier(env, day, reason, evidence), timeout=20)
    except Exception as exc:
        delivery = {"status": "error_or_unknown", "error_type": type(exc).__name__}
    final = {"status": "fallback_checked", "target_date": day, "reason": reason,
             "evidence": evidence, "notification": delivery}
    await repo.run(
        """UPDATE runtime_state SET value=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
           WHERE key=? AND value=?""",
        (json.dumps(final, ensure_ascii=False, default=str), key, claim),
    )
    return final
