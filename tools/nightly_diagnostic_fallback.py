"""Decide whether a watchdog should run the missing full daily diagnosis."""
from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, time, timedelta
from urllib.request import Request, urlopen


def fallback_needed(now, body):
    current = now.astimezone(UTC)
    # Same 03:35 + 55-minute deadline as production_monitor.expected_nightly_date.
    if current.time() < time(4, 30):
        return False
    target = (current.date()-timedelta(days=1)).isoformat()
    date = re.search(r"(?m)^- Datadato: `(\d{4}-\d{2}-\d{2})`$", body)
    if not date or date.group(1) != target:
        return True
    published = re.search(r"(?m)^- Publisert: `([^\n`]+)`$", body)
    try:
        stamp = datetime.fromisoformat(published.group(1).replace("Z", "+00:00")) if published else None
        deadline = current.replace(hour=4, minute=30, second=0, microsecond=0)
        if stamp is None or stamp.tzinfo is None or not deadline <= stamp <= current + timedelta(minutes=5):
            return True
    except ValueError:
        return True
    # A previously failed or incomplete diagnosis is worth checking again.
    overall = re.search(r"(?m)^- Samlet status: \*\*(OK|ADVARSEL)\*\*$", body)
    d1 = re.search(r"(?m)^\| D1-produksjonsdiagnose \| (OK|ADVARSEL) \|$", body)
    return (not overall or not d1
            or "| GitHub Actions – diagnose | success |" not in body
            or "| Fulloppdatering (D1) | SUCCESS |" not in body
            or "| Workflow-instans | complete |" not in body
            or "**AVVIK**" in body)


def scheduled_needed(now, schedule, body=""):
    """Check actual UTC time, never rely on the nominal cron time."""
    if schedule not in {"30 4 * * *", "45 6 * * *", "17 */2 * * *"}:
        raise ValueError("Ukjent diagnoseplan")
    if now.astimezone(UTC).time() < time(4, 30):
        return False
    # Retain both ordinary full diagnoses, including their ability to
    # discover a new deviation. Only the fast watchdog deduplicates.
    return schedule != "17 */2 * * *" or fallback_needed(now, body)


def main():
    now = datetime.now(UTC)
    schedule = os.environ["DIAGNOSTIC_SCHEDULE"]
    needed = scheduled_needed(now, schedule)
    print(f"Planlagt trigger: {schedule}; faktisk kontrolltid (UTC): {now.isoformat(timespec='seconds')}")
    if needed and schedule == "17 */2 * * *":
        repo=os.environ["GITHUB_REPOSITORY"]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",repo):
            raise ValueError("Ugyldig repository")
        try:
            req=Request("https://api.github.com/repos/"+repo+"/issues/164",headers={
                "Authorization":"Bearer "+os.environ["GH_TOKEN"],
                "Accept":"application/vnd.github+json"})
            with urlopen(req,timeout=20) as resp:
                raw=resp.read(1024*1024+1)
                if len(raw)>1024*1024:
                    raise ValueError("Statusrapport for stor")
                issue=json.loads(raw)
            needed=scheduled_needed(now, schedule, str(issue.get("body") or ""))
        except Exception:
            # Fail safe to a read-only full diagnosis, not an assumed healthy result.
            needed=True
            print("Kunne ikke lese statusrapport; utfører reservekontroll.")
    with open(os.environ["GITHUB_OUTPUT"],"a",encoding="utf-8") as out:
        out.write(f"needed={'true' if needed else 'false'}\n")
    print("Reservekontroll nødvendig: "+str(needed))


if __name__=="__main__":
    main()
