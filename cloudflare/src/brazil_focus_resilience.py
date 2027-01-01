from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

from brazil_focus_snapshot import focus_selic_unavailable, valid_focus_snapshot

ANNUAL_STATE_KEY = "brazil_focus_annual_v1"
EVENT_STATE_KEY = "brazil_focus_event_expectations_v1"
BOOTSTRAP_REFERENCE_DATE = "2026-08-21"
BOOTSTRAP_PUBLICATION_DATE = "2026-08-24"
BOOTSTRAP_SOURCE_URL = "https://www.bcb.gov.br/publicacoes/focus/21082026"
FOCUS_STALE_AFTER_DAYS = 21

# Emergency bootstrap from the latest published BCB Focus report available when this
# fallback was introduced. It is only used if Olinda is unavailable and no newer
# last-good snapshot has ever been persisted. A successful Olinda response immediately
# supersedes this seed.
_BOOTSTRAP_VALUES: dict[str, dict[str, dict[str, Any]]] = {
    "selic": {
        "2026": {"median": 13.75, "survey_date": BOOTSTRAP_REFERENCE_DATE},
        "2027": {"median": 12.00, "survey_date": BOOTSTRAP_REFERENCE_DATE},
    },
    "ipca": {
        "2026": {"median": 5.02, "survey_date": BOOTSTRAP_REFERENCE_DATE},
        "2027": {"median": 4.25, "survey_date": BOOTSTRAP_REFERENCE_DATE},
    },
    "gdp": {
        "2026": {"median": 1.95, "survey_date": BOOTSTRAP_REFERENCE_DATE},
        "2027": {"median": 1.50, "survey_date": BOOTSTRAP_REFERENCE_DATE},
    },
    "usd_brl": {
        "2026": {"median": 5.20, "survey_date": BOOTSTRAP_REFERENCE_DATE},
        "2027": {"median": 5.30, "survey_date": BOOTSTRAP_REFERENCE_DATE},
    },
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _latest_survey_date(values: Any) -> str | None:
    if not isinstance(values, dict):
        return None
    dates: list[str] = []
    for by_year in values.values():
        if not isinstance(by_year, dict):
            continue
        for point in by_year.values():
            if not isinstance(point, dict):
                continue
            value = str(point.get("survey_date") or "")[:10]
            if value:
                dates.append(value)
    return max(dates) if dates else None


def _focus_meta(
    values: Any,
    *,
    as_of_date: str,
    publication_date: str | None = None,
) -> dict[str, Any] | None:
    ref_date = _latest_survey_date(values)
    if ref_date is None:
        return None
    current_year = date.fromisoformat(as_of_date).year
    age_days = (date.fromisoformat(as_of_date) - date.fromisoformat(ref_date)).days
    dates = [
        str(point.get("survey_date") or "")[:10]
        for by_year in values.values() for year, point in by_year.items()
        if str(year) in {str(current_year), str(current_year + 1)}
        and isinstance(point, dict) and point.get("survey_date")
    ]
    oldest = min(dates) if dates else ref_date
    result: dict[str, Any] = {
        "ref_date": ref_date,
        "current_year": current_year,
        "next_year": current_year + 1,
        "latest_available_ref_date": ref_date,
        "age_days": age_days,
        "oldest_ref_date": oldest,
        "mixed_dates": len(set(dates)) > 1,
        "stale": (date.fromisoformat(as_of_date) - date.fromisoformat(oldest)).days > FOCUS_STALE_AFTER_DAYS,
    }
    if publication_date is not None:
        result["publication_date"] = publication_date
    if focus_selic_unavailable(values, current_year):
        result["missing_current_year_selic"] = True
    return result


def _valid_values(values: Any) -> bool:
    if not isinstance(values, dict) or not values:
        return False
    return any(
        isinstance(by_year, dict)
        and any(
            isinstance(point, dict) and point.get("median") is not None
            for point in by_year.values()
        )
        for by_year in values.values()
    )


def _merge_missing_annual_values(
    live_values: dict[str, Any],
    cached_values: Any,
    *,
    as_of_date: str,
) -> dict[str, Any]:
    """Merge per point without regressing to an older survey."""
    merged: dict[str, Any] = {}
    if isinstance(cached_values, dict):
        for indicator, by_year in cached_values.items():
            if not isinstance(by_year, dict):
                continue
            eligible = {
                str(year): dict(point)
                for year, point in by_year.items()
                if isinstance(point, dict)
                and point.get("median") is not None
                and (
                    not str(point.get("survey_date") or "")[:10]
                    or str(point.get("survey_date") or "")[:10] <= as_of_date
                )
            }
            if eligible:
                merged[str(indicator)] = eligible

    for indicator, by_year in live_values.items():
        if not isinstance(by_year, dict):
            continue
        target = merged.setdefault(str(indicator), {})
        for year, point in by_year.items():
            previous = target.get(str(year))
            if isinstance(previous, dict) and isinstance(point, dict) and (
                str(previous.get("survey_date") or "") > str(point.get("survey_date") or "")
            ):
                continue
            target[str(year)] = dict(point) if isinstance(point, dict) else point
    return merged


async def _read_state(repository: Any, key: str) -> dict[str, Any] | None:
    row = await repository.first(
        "SELECT value, updated_at FROM runtime_state WHERE key = ?",
        (key,),
    )
    if row is None:
        return None
    try:
        payload = json.loads(str(row.get("value") or ""))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("D1 Focus-cache inneholder ugyldig JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("D1 Focus-cache inneholder ikke et JSON-objekt")
    payload.setdefault("cached_at", row.get("updated_at"))
    return payload


def _annual_point_statement(
    indicator: str,
    year: str,
    point: dict[str, Any],
    *,
    source: str,
    source_url: str | None,
) -> tuple[str, tuple[Any, ...]]:
    """Atomically merge one annual point unless the cache has a newer survey."""
    updated_at = _now_iso()
    survey_date = str(point.get("survey_date") or "")[:10]
    payload = {
        "values": {indicator: {year: point}},
        "source": source,
        "source_url": source_url,
        "survey_date": survey_date,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    return (
        """
        INSERT INTO runtime_state(key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            -- Replace this observation so omitted statistics cannot leak from an older survey.
            value = json_patch(
                json_remove(runtime_state.value, '$.values.' || json_quote(?) || '.' || json_quote(?)),
                excluded.value
            ),
            updated_at = excluded.updated_at
        WHERE COALESCE(
                  json_extract(runtime_state.value, '$.values.' || json_quote(?) || '.'
                               || json_quote(?) || '.survey_date'),
                  ''
              ) <= ?
        """,
        (ANNUAL_STATE_KEY, encoded, updated_at, indicator, year, indicator, year, survey_date),
    )


async def _write_event_expectation(
    repository: Any,
    key: str,
    expectation: dict[str, Any],
) -> None:
    """Atomically add one event unless the cache already has a newer survey."""
    updated_at = _now_iso()
    payload = {"expectations": {key: expectation}}
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    # Each upsert carries exactly one event. This lets SQLite serialize the
    # read/compare/merge at the write boundary while json_patch preserves every
    # unrelated event written by concurrent dashboard requests.
    await repository.run(
        """
        INSERT INTO runtime_state(key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = json_patch(runtime_state.value, excluded.value),
            updated_at = excluded.updated_at
        WHERE COALESCE(
                  json_extract(runtime_state.value, '$.expectations.' || json_quote(?) || '.survey_date'),
                  ''
              ) <= COALESCE(
                  json_extract(excluded.value, '$.expectations.' || json_quote(?) || '.survey_date'),
                  ''
              )
        """,
        (EVENT_STATE_KEY, encoded, updated_at, key, key),
    )


async def persist_annual_focus(
    repository: Any,
    focus_payload: dict[str, Any],
    *,
    as_of_date: str,
) -> None:
    values = focus_payload.get("values")
    if not _valid_values(values):
        return

    # Once the report was public, seed every write with its complete coverage.
    # Per-point conflict checks keep this seed from replacing fresher live values,
    # while filling gaps in an empty or previously partial cache.
    batches = []
    if as_of_date >= BOOTSTRAP_PUBLICATION_DATE:
        batches.append(
            (_BOOTSTRAP_VALUES, "Banco Central do Brasil / Focus", BOOTSTRAP_SOURCE_URL)
        )
    year = date.fromisoformat(as_of_date).year
    if focus_selic_unavailable(values, year) and focus_payload.get("data_source"):
        values = {
            indicator: {
                y: {"data_source": focus_payload["data_source"], **point}
                for y, point in group.items()
            }
            for indicator, group in values.items()
        }
    batches.append(
        (
            values,
            focus_payload.get("source") or "Banco Central do Brasil / Focus",
            focus_payload.get("source_url"),
        )
    )
    statements = []
    for batch, source, source_url in batches:
        statements.extend(
            _annual_point_statements(batch, source=source, source_url=source_url)
        )
    if statements:
        await repository.run_batch(statements)


def _annual_point_statements(
    values: dict[str, Any],
    *,
    source: str,
    source_url: str | None,
) -> list[tuple[str, tuple[Any, ...]]]:
    statements = []
    for indicator, by_year in values.items():
        if not isinstance(by_year, dict):
            continue
        for year, point in by_year.items():
            if not isinstance(point, dict) or (point.get("median") is None and point.get("unavailable") is not True):
                continue
            point = dict(point)
            if indicator == "selic":
                point["unavailable"] = point.get("unavailable") is True
            statements.append(
                _annual_point_statement(
                    str(indicator),
                    str(year),
                    point,
                    source=source,
                    source_url=source_url,
                )
            )
    return statements


async def resolve_annual_focus(
    repository: Any,
    live_focus: Any,
    *,
    as_of_date: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    year = date.fromisoformat(as_of_date).year
    if (
        isinstance(live_focus, dict)
        and live_focus.get("ready")
        and _valid_values(live_focus.get("values"))
    ):
        cache_error = None
        try:
            await persist_annual_focus(repository, live_focus, as_of_date=as_of_date)
        except Exception as exc:  # noqa: BLE001 - live data remains authoritative
            cache_error = f"{type(exc).__name__}: {exc}"
        survey_date = _latest_survey_date(live_focus.get("values"))
        result = dict(live_focus)
        try:
            cached = await _read_state(repository, ANNUAL_STATE_KEY)
        except (
            Exception
        ):  # noqa: BLE001 - cache completion must not hide valid live data
            cached = None
        completion_values = cached.get("values") if cached else None
        keep_snapshot = focus_selic_unavailable(result["values"], year)
        cached_ref = _latest_survey_date(completion_values) or ""
        cached_missing_selic = focus_selic_unavailable(completion_values, year)
        if keep_snapshot or cached_missing_selic:
            if (survey_date or "") < cached_ref <= as_of_date and valid_focus_snapshot(completion_values, year, cached_ref):
                result = {**result, "values": completion_values, "source": cached.get("source"),
                          "source_url": cached.get("source_url"), "fallback": True,
                          "data_source": "LAST_GOOD_D1_CACHE", "history": []}
                survey_date = cached_ref
                keep_snapshot = True
            completion_values = None
        if not keep_snapshot:
            if completion_values is None and as_of_date >= BOOTSTRAP_PUBLICATION_DATE:
                completion_values = _BOOTSTRAP_VALUES
            result["values"] = _merge_missing_annual_values(
                result["values"], completion_values, as_of_date=as_of_date,
            )
        result["focus_meta"] = _focus_meta(result["values"], as_of_date=as_of_date)
        result["fallback"] = bool(result.get("fallback"))
        result["data_source"] = result.get("data_source") or "BCB_OLINDA_LIVE"
        status = {
            "ready": True,
            "fallback": result["fallback"],
            "fallback_source": result["data_source"] if result["fallback"] else None,
            "survey_date": survey_date,
            "age_days": (result.get("focus_meta") or {}).get("age_days"),
        }
        if cache_error:
            status["cache_error"] = cache_error
        return result, status

    cache_error = None
    try:
        cached = await _read_state(repository, ANNUAL_STATE_KEY)
    except Exception as exc:  # noqa: BLE001 - bootstrap is the final reserve
        cached = None
        cache_error = f"{type(exc).__name__}: {exc}"
    if cached and _valid_values(cached.get("values")):
        survey_date = _latest_survey_date(cached.get("values"))
        missing_selic = focus_selic_unavailable(cached["values"], year)
        if ((not survey_date or survey_date <= as_of_date)
                and (not missing_selic or valid_focus_snapshot(cached["values"], year, survey_date))):
            cached_values = cached["values"]
            if not missing_selic and as_of_date >= BOOTSTRAP_PUBLICATION_DATE:
                # A sequence of per-point writes can be interrupted after only
                # part of the bootstrap or live response has reached D1. Complete
                # that partial snapshot for this response while keeping every
                # cached point authoritative over the published seed.
                cached_values = _merge_missing_annual_values(
                    cached_values,
                    _BOOTSTRAP_VALUES,
                    as_of_date=as_of_date,
                )
            result = {
                "ready": True,
                "values": cached_values,
                "source": cached.get("source") or "Banco Central do Brasil / Focus",
                "source_url": cached.get("source_url"),
                "fallback": True,
                "data_source": "LAST_GOOD_D1_CACHE",
                "cached_at": cached.get("cached_at"),
                "note": (
                    "BCB Olinda svarte ikke. Viser siste gode Focus-data som er lagret i trackeren. "
                    f"Siste måling: {survey_date or 'ukjent'}."
                ),
                "focus_meta": _focus_meta(cached_values, as_of_date=as_of_date),
            }
            status = {
                "ready": True,
                "fallback": True,
                "fallback_source": "LAST_GOOD_D1_CACHE",
                "survey_date": survey_date,
                "age_days": (result.get("focus_meta") or {}).get("age_days"),
            }
            if cache_error:
                status["cache_error"] = cache_error
            return result, status

    # The survey reference date predates publication; historical responses must not
    # expose the report until it was publicly available.
    if as_of_date >= BOOTSTRAP_PUBLICATION_DATE:
        result = {
            "ready": True,
            "values": _BOOTSTRAP_VALUES,
            "source": "Banco Central do Brasil / Focus",
            "source_url": BOOTSTRAP_SOURCE_URL,
            "fallback": True,
            "data_source": "PUBLISHED_FOCUS_BOOTSTRAP",
            "note": (
                "BCB Olinda svarte ikke og ingen nyere lagret Focus-respons finnes ennå. "
                f"Viser publisert Focus fra {BOOTSTRAP_REFERENCE_DATE} "
                f"(publisert {BOOTSTRAP_PUBLICATION_DATE}) som nød-fallback."
            ),
            "focus_meta": _focus_meta(
                _BOOTSTRAP_VALUES,
                as_of_date=as_of_date,
                publication_date=BOOTSTRAP_PUBLICATION_DATE,
            ),
        }
        status = {
            "ready": True,
            "fallback": True,
            "fallback_source": "PUBLISHED_FOCUS_BOOTSTRAP",
            "survey_date": BOOTSTRAP_REFERENCE_DATE,
            "age_days": (result.get("focus_meta") or {}).get("age_days"),
        }
        if cache_error:
            status["cache_error"] = cache_error
        return result, status

    result = (
        dict(live_focus)
        if isinstance(live_focus, dict)
        else {"ready": False, "values": {}}
    )
    return result, {"ready": False, "fallback": False}


def _event_key(event: dict[str, Any]) -> str:
    return "|".join(
        [
            str(event.get("date") or ""),
            str(event.get("name") or ""),
            str(event.get("reference") or ""),
        ]
    )


async def persist_event_expectations(
    repository: Any, events: list[dict[str, Any]]
) -> None:
    for event in events:
        expectation = event.get("expectation")
        if not isinstance(expectation, dict) or not expectation.get("event_consensus"):
            continue
        await _write_event_expectation(repository, _event_key(event), dict(expectation))


async def apply_cached_event_expectations(
    repository: Any,
    events: list[dict[str, Any]],
    *,
    as_of_date: str,
) -> tuple[list[dict[str, Any]], int]:
    cached = await _read_state(repository, EVENT_STATE_KEY)
    stored = cached.get("expectations") if isinstance(cached, dict) else None
    if not isinstance(stored, dict):
        return events, 0
    restored = 0
    output: list[dict[str, Any]] = []
    for raw in events:
        event = dict(raw)
        current = event.get("expectation")
        if isinstance(current, dict) and current.get("event_consensus"):
            output.append(event)
            continue
        expectation = stored.get(_event_key(event))
        survey_date = (
            str(expectation.get("survey_date") or "")
            if isinstance(expectation, dict)
            else ""
        )
        if isinstance(expectation, dict) and (
            not survey_date or survey_date <= as_of_date
        ):
            restored_expectation = dict(expectation)
            restored_expectation["fallback_cached"] = True
            event["expectation"] = restored_expectation
            restored += 1
        output.append(event)
    return output, restored
