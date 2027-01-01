"""Near-Oslo-close BRL/NOK reference using the existing delayed EXR feed.

Free EXR has no historical 1-minute retrieval. Instead, scheduled Oslo-close
reference minutes capture the quote *observed* near the close, roughly 15 min
after the event. Never infer the close from a daily Norges Bank fix.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

try:
    from .bemobi_after_oslo import capture_window, iso, timestamp, latest_oslo_close
    from .exchangerate_dev_fx import URL, MAX_RESPONSE_BYTES, parse_brl_nok
    from .bounded_response import read_response_bytes
    from .oslo_calendar import next_oslo_open_after
except ImportError:
    from bemobi_after_oslo import capture_window, iso, timestamp, latest_oslo_close
    from exchangerate_dev_fx import URL, MAX_RESPONSE_BYTES, parse_brl_nok
    from bounded_response import read_response_bytes
    from oslo_calendar import next_oslo_open_after

REFERENCE_PREFIX = "brlnok_oslo_reference_v1:"
PREFERRED_CLOSE_LOOKBACK = timedelta(minutes=3)
CLOSE_LOOKBACK = timedelta(minutes=5)
# Don't accept an FX observation after close; the indicator is then no
# longer an accurate close reference. Allow 5s rounding on the source clock.
CLOSE_FUTURE_TOLERANCE = timedelta(seconds=5)
MAX_NB_DEVIATION = Decimal("0.12")


async def fx_close_movement(repository: Any, close: datetime, current: datetime, *, include_history: bool = True) -> dict[str, Any]:
    """Measure the closed Oslo session only, ending at the next opening."""
    next_open = next_oslo_open_after(close)
    measured_until = min(current, next_open)
    key = REFERENCE_PREFIX + close.astimezone(ZoneInfo("Europe/Oslo")).date().isoformat()
    # The latest stored EXR quote is useful to show independently, even when
    # no valid close benchmark exists. It never becomes a fabricated benchmark.
    latest = await repository.first(
        """SELECT fr.rate, fr.observed_at, s.code AS source
           FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
           WHERE fr.base_currency='BRL' AND fr.quote_currency='NOK'
             AND s.code='EXCHANGERATE_DEV'
             AND julianday(fr.observed_at)>julianday(?)
             AND julianday(fr.observed_at)<=julianday(?)
           ORDER BY julianday(fr.observed_at) DESC, fr.id DESC LIMIT 1""",
        (iso(close), iso(measured_until)),
    )
    latest_display: dict[str, Any] = {}
    latest_at = timestamp(latest.get("observed_at")) if latest else None
    if latest:
        try:
            latest_rate = Decimal(str(latest["rate"]))
            if latest_rate.is_finite() and latest_rate > 0 and latest_at is not None:
                latest_display = {
                    "latest_rate": float(latest_rate), "latest_at": iso(latest_at),
                    "latest_source": "EXCHANGERATE_DEV",
                }
        except (TypeError, ValueError, ArithmeticError):
            pass
    stored = await repository.first("SELECT value FROM runtime_state WHERE key=?", (key,))
    if not stored:
        attempt = await repository.first(
            "SELECT value, updated_at FROM runtime_state WHERE key=?",
            ("brlnok_oslo_capture_last_result",),
        )
        capture_details: dict[str, Any] = {}
        capture_seen = False
        if attempt:
            try:
                captured_at = timestamp(attempt.get("updated_at"))
                details = json.loads(attempt["value"])
                if (captured_at is not None and close <= captured_at <= measured_until
                        and isinstance(details, dict)):
                    capture_seen = True
                    allowed = {
                        "fx_disabled_or_not_approved", "upstream_error",
                        "observation_not_near_oslo_close", "missing_sanity_reference",
                        "deviation_from_official_rate", "provider_error",
                        "no_valid_stored_reference", "awaiting_closer_reference",
                    }
                    if details.get("reason") in allowed:
                        capture_details["capture_reason"] = details["reason"]
                    observed = timestamp(details.get("observed_at"))
                    if observed is not None:
                        capture_details["capture_observed_at"] = iso(observed)
            except (TypeError, ValueError, ArithmeticError, KeyError):
                pass
        if not capture_seen and current >= close + timedelta(minutes=35):
            capture_details["capture_reason"] = "capture_not_recorded"
        return {"ready": False, "reason": "missing_oslo_close_fx_reference",
                **latest_display, **capture_details}
    try:
        ref = json.loads(stored["value"])
        close_time = timestamp(ref.get("oslo_close_at"))
        observed = timestamp(ref.get("observed_at"))
        rate = Decimal(str(ref.get("rate")))
    except (TypeError, ValueError, ArithmeticError):
        return {"ready": False, "reason": "invalid_oslo_close_fx_reference"}
    if (
        close_time != close
        or observed is None
        or observed < close - CLOSE_LOOKBACK
        or observed > close + CLOSE_FUTURE_TOLERANCE
        or not rate.is_finite()
        or rate <= 0
        or ref.get("source") != "EXCHANGERATE_DEV"
    ):
        return {"ready": False, "reason": "invalid_oslo_close_fx_reference",
                **latest_display}
    # Clock tolerance can place the reference itself just after the auction.
    movement_start = max(close, observed)
    if not latest or (latest_at is not None and latest_at <= movement_start):
        return {"ready": False, "reason": "missing_fx_after_oslo_close",
                "reference_rate": float(rate), "reference_at": iso(observed),
                "reference_source": "EXCHANGERATE_DEV"}
    try:
        recent = Decimal(str(latest["rate"]))
    except (TypeError, ValueError, ArithmeticError):
        return {"ready": False, "reason": "invalid_latest_fx"}
    if not recent.is_finite() or recent <= 0 or latest_at is None:
        return {"ready": False, "reason": "invalid_latest_fx"}
    # Use stored intraday observations for a compact, date-accurate FX chart.
    points = []
    if include_history:
        history = await repository.all(
            """SELECT fr.rate, fr.observed_at
               FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
               WHERE fr.base_currency='BRL' AND fr.quote_currency='NOK'
                 AND s.code='EXCHANGERATE_DEV'
                 AND julianday(fr.observed_at)>julianday(?)
                 AND julianday(fr.observed_at)<=julianday(?)
               ORDER BY julianday(fr.observed_at) DESC, fr.id DESC LIMIT 320""",
            (iso(movement_start), iso(measured_until)),
        )
        points = [{"at": iso(close), "change_pct": 0.0}]
        for quote in reversed(history):
            try:
                quote_at = timestamp(quote.get("observed_at"))
                quote_rate = Decimal(str(quote.get("rate")))
            except (TypeError, ValueError, ArithmeticError):
                continue
            if (quote_at is None or not movement_start < quote_at <= measured_until
                    or not quote_rate.is_finite() or quote_rate <= 0):
                continue
            points.append({"at": iso(quote_at), "change_pct": float((quote_rate / rate - 1) * 100)})
        # Keep the displayed latest observation at the end even if the chart is capped.
        if points[-1]["at"] != iso(latest_at):
            points.append({"at": iso(latest_at), "change_pct": float((recent / rate - 1) * 100)})
    return {
        "ready": True,
        "measurement_complete": current >= next_open,
        "next_oslo_open_at": iso(next_open),
        "measurement_end_at": iso(measured_until),
        "points": points,
        "reference_rate": float(rate),
        "reference_at": iso(observed),
        "reference_source": "EXCHANGERATE_DEV",
        "reference_approximate": True,
        "reference_offset_seconds": int((observed - close).total_seconds()),
        "latest_rate": float(recent),
        "latest_at": iso(latest_at),
        "latest_source": "EXCHANGERATE_DEV",
        "change_pct": float((recent / rate - 1) * 100),
    }


async def capture_fx_close_reference(
    repository: Any,
    *,
    now: datetime,
    enabled: bool,
    license_approved: bool,
    api_key: str | None,
    fetcher=None,
) -> dict[str, Any]:
    """Best-effort one-reference-per-day capture during B3 reference cron."""
    if not enabled or not license_approved:
        return {"status": "skipped", "reason": "fx_disabled_or_not_approved"}
    close = capture_window(now)
    if close is None:
        return {"status": "skipped", "reason": "outside_reference_window"}
    key = REFERENCE_PREFIX + close.astimezone(ZoneInfo("Europe/Oslo")).date().isoformat()
    existing = await repository.first("SELECT value FROM runtime_state WHERE key=?", (key,))
    if existing:
        return {"status": "skipped", "reason": "already_captured"}
    if fetcher is None:
        from workers import fetch
        fetcher = fetch
    try:
        headers = {"Accept": "application/json"}
        if api_key and api_key.strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"
        response = await fetcher(URL, headers=headers)
        if not getattr(response, "ok", False):
            return {"status": "skipped", "reason": "upstream_error", "http_status": getattr(response, "status", None)}
        data = await read_response_bytes(response, max_bytes=MAX_RESPONSE_BYTES, label="EXR close BRL/NOK")
        quote = parse_brl_nok(data, now=now)
        observed = timestamp(quote["observed_at"])
        if (
            observed is None
            or observed < close - CLOSE_LOOKBACK
            or observed > close + CLOSE_FUTURE_TOLERANCE
        ):
            return {
                "status": "skipped",
                "reason": "observation_not_near_oslo_close",
                "observed_at": quote["observed_at"],
                "close_at": iso(close),
            }
        nb = await repository.first(
            """SELECT fr.rate FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
               WHERE s.code='NORGES_BANK' AND fr.base_currency='BRL'
                 AND fr.quote_currency='NOK' AND julianday(fr.observed_at)<=julianday(?)
               ORDER BY julianday(fr.observed_at) DESC LIMIT 1""",
            (iso(close),),
        )
        if not nb:
            return {"status": "skipped", "reason": "missing_sanity_reference"}
        nb_rate = Decimal(str(nb["rate"]))
        if nb_rate <= 0 or abs(quote["rate"] / nb_rate - 1) > MAX_NB_DEVIATION:
            return {"status": "skipped", "reason": "deviation_from_official_rate"}
        source_id = await repository.source_id("EXCHANGERATE_DEV")
        await repository.run(
            """INSERT INTO fx_rates(base_currency,quote_currency,observed_at,rate,source_id)
               VALUES ('BRL','NOK',?,?,?)
               ON CONFLICT(base_currency,quote_currency,observed_at,source_id)
               DO NOTHING""",
            (quote["observed_at"], format(quote["rate"], "f"), source_id),
        )
        # Save a real 3–5 minute candidate, but wait for the normal capture
        # window to finish before freezing it. Recovery picks the nearest row.
        if observed < close - PREFERRED_CLOSE_LOOKBACK:
            return {"status": "skipped", "reason": "awaiting_closer_reference",
                    "observed_at": quote["observed_at"], "close_at": iso(close)}
        reference = {
            "rate": format(quote["rate"], "f"),
            "observed_at": quote["observed_at"],
            "oslo_close_at": iso(close),
            "source": "EXCHANGERATE_DEV",
            "approximate": True,
            "delay_minutes": 15,
        }
        await repository.run(
            """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
               ON CONFLICT(key) DO NOTHING""",
            (key, json.dumps(reference, sort_keys=True), iso(now)),
        )
        return {"status": "ok", "observed_at": quote["observed_at"], "close_at": iso(close)}
    except Exception as exc:
        # Do not log the key, raw response, or stack traces containing headers.
        return {"status": "skipped", "reason": "provider_error", "error_type": type(exc).__name__}



async def recover_fx_close_reference(repository: Any, *, now: datetime) -> dict[str, Any]:
    """Repair a missed close using *stored* validated EXR intraday observations.

    The free EXR endpoint has no historical minute lookup. Never synthesize a
    near-close quote from a later spot value, an official daily fix or a provider
    response whose timestamp falls outside the strict close window.
    """
    close = latest_oslo_close(now)
    if now < close + timedelta(minutes=18):
        return {"status": "skipped", "reason": "awaiting_reference_window"}
    key = REFERENCE_PREFIX + close.astimezone(ZoneInfo("Europe/Oslo")).date().isoformat()
    if await repository.first("SELECT value FROM runtime_state WHERE key=?", (key,)):
        return {"status": "skipped", "reason": "already_captured"}
    row = await repository.first(
        """SELECT fr.rate, fr.observed_at
           FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
           WHERE fr.base_currency='BRL' AND fr.quote_currency='NOK'
             AND s.code='EXCHANGERATE_DEV'
             AND julianday(fr.observed_at)>=julianday(?)
             AND julianday(fr.observed_at)<=julianday(?)
           ORDER BY julianday(fr.observed_at) DESC, fr.id DESC LIMIT 1""",
        (iso(close - CLOSE_LOOKBACK), iso(close + CLOSE_FUTURE_TOLERANCE)),
    )
    if not row:
        return {"status": "missing", "reason": "no_valid_stored_reference"}
    try:
        observed = timestamp(row.get("observed_at"))
        rate = Decimal(str(row.get("rate")))
    except (TypeError, ValueError, ArithmeticError):
        return {"status": "missing", "reason": "invalid_stored_reference"}
    if (observed is None or not close - CLOSE_LOOKBACK <= observed <= close + CLOSE_FUTURE_TOLERANCE
            or not rate.is_finite() or rate <= 0):
        return {"status": "missing", "reason": "invalid_stored_reference"}
    official = await repository.first(
        """SELECT fr.rate FROM fx_rates fr JOIN sources s ON s.id=fr.source_id
           WHERE s.code='NORGES_BANK' AND fr.base_currency='BRL'
             AND fr.quote_currency='NOK'
             AND julianday(fr.observed_at)<=julianday(?)
             AND julianday(fr.observed_at)>=julianday(?)
           ORDER BY julianday(fr.observed_at) DESC LIMIT 1""",
        (iso(close), iso(close - timedelta(days=7))),
    )
    if not official:
        return {"status": "missing", "reason": "missing_sanity_reference"}
    try:
        nb_rate = Decimal(str(official["rate"]))
    except (TypeError, ValueError, ArithmeticError):
        return {"status": "missing", "reason": "invalid_sanity_reference"}
    if (not nb_rate.is_finite() or nb_rate <= 0
            or abs(rate / nb_rate - 1) > MAX_NB_DEVIATION):
        return {"status": "missing", "reason": "deviation_from_official_rate"}
    reference = {
        "rate": format(rate, "f"),
        "observed_at": iso(observed),
        "oslo_close_at": iso(close),
        "source": "EXCHANGERATE_DEV",
        "approximate": True,
        "delay_minutes": 15,
        "recovered": True,
    }
    await repository.run(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO NOTHING""",
        (key, json.dumps(reference, sort_keys=True), iso(now)),
    )
    return {"status": "ok", "reason": "recovered_from_stored_quote",
            "observed_at": iso(observed), "close_at": iso(close)}


async def run_fx_close_capture(database: Any, *, now: datetime, enabled: bool, approved: bool, api_key: str | None) -> dict[str, Any]:
    """Independent best-effort reference job: Bemobi capture must not block it."""
    from repository import D1WriteRepository
    repository = D1WriteRepository(database)
    if capture_window(now) is None:
        return {"status": "skipped", "reason": "outside_reference_window"}
    try:
        result = await capture_fx_close_reference(
            repository, now=now, enabled=enabled, license_approved=approved, api_key=api_key,
        )
        # The last reference-window attempt also tries a strictly time-validated
        # quote already saved by the ordinary FX poller. Never synthesize a close.
        if (enabled and approved and result.get("status") != "ok"
                and now >= capture_window(now) + timedelta(minutes=18)):
            recovery = await recover_fx_close_reference(repository, now=now)
            if recovery.get("status") == "ok":
                result = {**recovery, "capture_fallback_reason": result.get("reason")}
    except Exception as exc:
        # Record the failure without provider bodies, URLs or credentials.
        result = {"status": "error", "reason": "capture_exception", "error_type": type(exc).__name__}
    # Preserve individual attempts for the session, including rejected provider
    # timestamps. The existing last-result key remains backward compatible.
    attempt_key = "brlnok_oslo_capture_attempt:" + capture_window(now).astimezone(ZoneInfo("Europe/Oslo")).date().isoformat() + ":" + iso(now)
    await repository.run(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (attempt_key, json.dumps(result, sort_keys=True), iso(now)),
    )
    # Explicit, non-secret result for later read-only production diagnostics.
    await repository.run(
        """INSERT INTO runtime_state(key,value,updated_at) VALUES (?,?,?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        ("brlnok_oslo_capture_last_result", json.dumps(result, sort_keys=True), iso(now)),
    )
    return result
