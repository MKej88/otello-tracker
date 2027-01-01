"""Read-only market hours and the latest completed fast-refresh diagnostics."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from b3_calendar import b3_equity_session, is_ash_wednesday, is_b3_trading_day
from fx_calendar import brazilian_fx_restricted, fx_week
from oslo_calendar import is_oslo_bors_trading_day, is_oslo_shortened_day, oslo_equity_session

OSLO = ZoneInfo("Europe/Oslo")
SAO_PAULO = ZoneInfo("America/Sao_Paulo")
DIAGNOSTIC_MAX_AGE = timedelta(minutes=50)


def _iso(value: datetime) -> str:
    return value.astimezone(OSLO).isoformat(timespec="minutes")


def _equity_status(
    now: datetime,
    zone: ZoneInfo,
    is_trading_day: Callable[[date], bool],
    session: Callable[[date], tuple[datetime, datetime]],
    *,
    shortened: bool,
    job_at: datetime | None,
    job_status: str | None,
) -> dict[str, Any]:
    day = now.astimezone(zone).date()
    if is_trading_day(day):
        opening, closing = session(day)
        if now < opening:
            return {"state": "before_open", "next_open_at": _iso(opening), "shortened": shortened}
        if now < closing:
            return {
                "state": "open",
                "shortened": shortened,
                "closes_at": _iso(closing),
                "quote_state": "error" if job_at is not None and job_at >= opening
                and job_status in ("error", "failed") else None,
            }
        state = "closed"
    else:
        state = "closed_today" if day.weekday() < 5 else "closed"

    next_day = day + timedelta(days=1)
    while not is_trading_day(next_day):
        next_day += timedelta(days=1)
    return {"state": state, "next_open_at": _iso(session(next_day)[0]), "shortened": shortened}


def _fx_status(now: datetime, jobs: list[dict[str, Any]]) -> dict[str, Any]:
    opening, closing = fx_week(now)
    if now >= closing:
        return {"state": "closed", "next_open_at": _iso(opening + timedelta(days=7))}

    session_jobs = [job for job in jobs if job["at"] >= opening]
    latest = session_jobs[0] if session_jobs else {}
    provider_session = next(
        (job["fx_session"] for job in session_jobs if job.get("fx_session") in ("open", "interbank_closed")),
        None,
    )
    if provider_session == "interbank_closed":
        # The latest-rate endpoint does not publish a reopening time for
        # exceptional closures. The regular weekly reopening may be too late.
        state = "closed_today"
    else:
        state = "limited" if brazilian_fx_restricted(now) else "open"
    return {"state": state, "quote_state": latest.get("fx_quote_state")}


async def market_status(repository: Any, *, now: datetime | None = None) -> dict[str, Any]:
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    # Read only fixed diagnostic codes. The existing scheduled job owns the
    # source requests and already stores these results in job_runs.
    rows = await repository.all(
        """SELECT started_at,
                  json_extract(metadata_json, '$.steps.otec_delayed.status') AS oslo_job_status,
                  json_extract(metadata_json, '$.steps.bmob3_delayed.status') AS b3_job_status,
                  json_extract(metadata_json, '$.steps.exchangerate_dev_fx.market_session') AS fx_session,
                  json_extract(metadata_json, '$.steps.exchangerate_dev_fx.quote_state') AS fx_quote_state
           FROM job_runs
           WHERE job_name='cloudflare_fast_refresh' AND finished_at IS NOT NULL
             AND started_at>=? AND started_at<=?
           ORDER BY started_at DESC, id DESC LIMIT 2""",
        tuple(
            value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            for value in (moment - DIAGNOSTIC_MAX_AGE, moment)
        ),
    )
    jobs = [{**row, "at": datetime.fromisoformat(row["started_at"])} for row in rows]
    latest = jobs[0] if jobs else {}
    oslo_day = moment.astimezone(OSLO).date()
    b3_day = moment.astimezone(SAO_PAULO).date()
    return {
        "oslo": _equity_status(
            moment, OSLO, is_oslo_bors_trading_day, oslo_equity_session,
            shortened=is_oslo_shortened_day(oslo_day),
            job_at=latest.get("at"), job_status=latest.get("oslo_job_status"),
        ),
        "b3": _equity_status(
            moment, SAO_PAULO, is_b3_trading_day, b3_equity_session,
            shortened=is_ash_wednesday(b3_day),
            job_at=latest.get("at"), job_status=latest.get("b3_job_status"),
        ),
        "fx": _fx_status(moment, jobs),
    }
