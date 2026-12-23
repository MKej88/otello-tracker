from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

import brazil_dashboard as base

FOCUS_KEYS = ("selic", "ipca", "gdp", "usd_brl")
TREND_STATE_KEY = "brazil_focus_trend_history_v1"


def _finite(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _focus_point(values: Any, key: str, year: int) -> dict[str, Any] | None:
    if not isinstance(values, dict):
        return None
    by_year = values.get(key)
    if not isinstance(by_year, dict):
        return None
    point = by_year.get(str(year))
    return point if isinstance(point, dict) else None


def _comparison_points(
    current_values: Any,
    previous_values: Any,
    *,
    year: int,
) -> dict[str, Any]:
    points: dict[str, Any] = {}
    for key in FOCUS_KEYS:
        current = _focus_point(current_values, key, year)
        previous = _focus_point(previous_values, key, year)
        current_value = _finite((current or {}).get("median"))
        previous_value = _finite((previous or {}).get("median"))
        change = (
            current_value - previous_value
            if current_value is not None and previous_value is not None
            else None
        )
        points[key] = {
            "year": year,
            "current": current_value,
            "previous": previous_value,
            "change": change,
            "change_bp": (
                change * 100
                if change is not None and key in {"selic", "ipca"}
                else None
            ),
            "current_survey_date": (current or {}).get("survey_date"),
            "previous_survey_date": (previous or {}).get("survey_date"),
        }
    return points


async def build_focus_trend(
    *,
    as_of_date: str,
    current_focus: Any,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
    repository: Any = None,
    mirror_history: dict | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Compare current Focus medians with snapshots around 7 and 30 days earlier.

    The historical comparison reuses the same official BCB Olinda endpoint and the
    same parser as the live Focus card. Both the current and next calendar year are
    compared. Each comparison is independent so a missing historical response never
    blanks the current dashboard.
    """
    current_values = (
        current_focus.get("values")
        if isinstance(current_focus, dict)
        and isinstance(current_focus.get("values"), dict)
        else {}
    )
    fallback_target = date.fromisoformat(as_of_date)
    meta = current_focus.get("focus_meta") if isinstance(current_focus, dict) else None
    current_ref_date = (
        str(meta.get("ref_date"))
        if isinstance(meta, dict) and meta.get("ref_date")
        else as_of_date
    )
    target = date.fromisoformat(current_ref_date)
    current_year = (
        int(meta.get("current_year"))
        if isinstance(meta, dict) and meta.get("current_year") is not None
        else fallback_target.year
    )
    comparison_dates = {
        "7d": (target - timedelta(days=7)).isoformat(),
        "30d": (target - timedelta(days=30)).isoformat(),
    }
    history: dict[str, Any] = {}
    cache_errors: list[str] = []
    if repository is not None:
        try:
            row = await repository.first(
                "SELECT value FROM runtime_state WHERE key = ?", (TREND_STATE_KEY,)
            )
            stored = json.loads(row["value"]) if row else {}
            if isinstance(stored, dict):
                history = stored
        except Exception as exc:
            cache_errors.append(f"{type(exc).__name__}: {exc}")
    live_history: dict[str, Any] = {}
    observations: dict[str, dict[str, Any]] = {}

    def add_observation(day: str, values: dict[str, Any]) -> None:
        if all(
            _finite(values[str(year)][key]) is not None
            or (year == current_year and key == "selic" and values[str(year)][key] is None)
            for year in (current_year, current_year + 1) for key in FOCUS_KEYS
        ):
            observations[day] = values

    def collect(payload: Any, cutoff: str) -> None:
        """Accept only dated, finite, complete observations for these exact years."""
        if not isinstance(payload, dict):
            return
        raw_history = payload.get("history")
        if isinstance(raw_history, list):
            for row in raw_history[:150]:
                try:
                    day = row["date"]
                    age = (date.fromisoformat(cutoff) - date.fromisoformat(day)).days
                    if not 0 <= age <= 60 or day > current_ref_date:
                        continue
                    add_observation(day, row["values"])
                except (TypeError, KeyError, ValueError, OverflowError):
                    continue
        # Older cached payloads may only contain a single observation.
        try:
            ref = (payload.get("focus_meta") or {}).get("ref_date") or cutoff
            age = (date.fromisoformat(cutoff) - date.fromisoformat(ref)).days
            if not 0 <= age <= 60 or ref > current_ref_date:
                return
            points = payload["values"]
            if not base.valid_focus_snapshot(points, current_year, ref):
                return
            values = {
                str(year): {
                    key: points[key][str(year)].get("median")
                    for key in FOCUS_KEYS
                }
                for year in (current_year, current_year + 1)
            }
            add_observation(ref, values)
        except (TypeError, KeyError, ValueError, OverflowError, AttributeError):
            pass

    cached_comparisons: list[str] = []
    mirrored_comparisons: list[str] = []

    def historical_values(payload: Any, target_date: str) -> tuple[str, dict[str, Any]]:
        if not isinstance(payload, dict):
            raise ValueError("BCB Focus mangler historiske forventninger")
        values = payload.get("values")
        historical_meta = payload.get("focus_meta") or {}
        if not isinstance(historical_meta, dict):
            raise ValueError("BCB Focus mangler gyldig historisk metadata")
        ref_date = str(historical_meta.get("ref_date") or target_date)
        if (
            not isinstance(values, dict)
            or not base.valid_focus_snapshot(values, current_year, ref_date)
            or date.fromisoformat(ref_date) > date.fromisoformat(target_date)
        ):
            raise ValueError("BCB Focus mangler komplett historisk snapshot")
        return ref_date, values

    # A newer published report can move the comparison cutoffs beyond the
    # reserve's precomputed keys. Reuse already validated reserve observations.
    for reserve_item in (mirror_history or {}).values():
        collect(reserve_item, current_ref_date)
    reserve_observations = dict(observations)

    async def load(
        label: str, target_date: str
    ) -> tuple[str, str, dict[str, Any] | None, str | None]:
        try:
            payload = await base._load_focus(
                target_date,
                current_year=current_year,
                require_complete=True,
                fetcher=fetcher,
            )
            ref_date, values = historical_values(payload, target_date)
            collect(payload, target_date)
            live_history[f"{current_year}:{label}:{target_date}"] = payload
            return label, ref_date, values, None
        except Exception as exc:  # noqa: BLE001 - comparisons are independent
            error = f"{type(exc).__name__}: {exc}"
            try:
                ref_date, values = historical_values((mirror_history or {}).get(target_date), target_date)
                collect((mirror_history or {}).get(target_date), target_date)
                mirrored_comparisons.append(label)
                return label, ref_date, values, error
            except (TypeError, ValueError):
                pass
            try:
                ref_date, values = historical_values(
                    history.get(f"{current_year}:{label}:{target_date}"), target_date
                )
                collect(history.get(f"{current_year}:{label}:{target_date}"), target_date)
                cached_comparisons.append(label)
                return label, ref_date, values, error
            except (TypeError, ValueError):
                eligible = [
                    day for day in reserve_observations
                    if 0 <= (date.fromisoformat(target_date) - date.fromisoformat(day)).days <= 7
                ]
                if not eligible:
                    return label, target_date, None, error
                ref_date = max(eligible)
                mirrored_comparisons.append(label)
                values = {
                    key: {
                        year: {"median": group[key], "survey_date": ref_date}
                        for year, group in reserve_observations[ref_date].items()
                    }
                    for key in FOCUS_KEYS
                }
                return label, ref_date, values, error

    loaded = await asyncio.gather(
        *(load(label, target_date) for label, target_date in comparison_dates.items())
    )
    collect(current_focus, current_ref_date)
    collect(current_focus, current_ref_date)
    if repository is not None and live_history:
        # Keep four recent pairs of exact date/year queries. Never reuse a delta:
        # calculate it again from today's Focus values and the stored raw medians.
        history.update(live_history)
        retained = {
            key for label in comparison_dates
            for key in sorted(key for key in history if f":{label}:" in key)[-4:]
        }
        # Merge fresh entries atomically so simultaneous requests cannot erase a
        # historical snapshot another request fetched successfully.
        obsolete_paths = [f'$."{key}"' for key in history if key not in retained]
        merged = "json_patch(CASE WHEN json_valid(runtime_state.value) THEN runtime_state.value ELSE '{}' END, excluded.value)"
        if obsolete_paths:
            merged = f"json_remove({merged}, {', '.join('?' for _ in obsolete_paths)})"
        try:
            await repository.run(
                f"""INSERT INTO runtime_state(key, value, updated_at)
                VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT(key) DO UPDATE SET
                    value={merged}, updated_at=excluded.updated_at""",
                (TREND_STATE_KEY, json.dumps(live_history, ensure_ascii=False), *obsolete_paths),
            )
        except Exception as exc:
            cache_errors.append(f"{type(exc).__name__}: {exc}")
    next_year = current_year + 1
    comparison_years = (current_year, next_year)
    comparisons: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for label, ref_date, values, error in loaded:
        target_date = comparison_dates[label]
        if error:
            errors[label] = error
        if values is None:
            errors[label] = str(error or "unknown error")
            comparisons[label] = {
                "ready": False,
                "target_date": target_date,
                "points": {},
                "points_by_year": {},
            }
            continue
        points_by_year = {
            str(year): _comparison_points(current_values, values, year=year)
            for year in comparison_years
        }
        comparisons[label] = {
            "ready": True,
            "fallback_cached": label in cached_comparisons or label in mirrored_comparisons,
            "target_date": target_date,
            "ref_date": ref_date,
            # Keep the legacy next-year shape for callers that have not migrated yet.
            "points": points_by_year[str(next_year)],
            "points_by_year": points_by_year,
        }

    ready = any(bool(item.get("ready")) for item in comparisons.values())
    return (
        {
            "ready": ready,
            "comparison_year": next_year,
            "comparison_years": list(comparison_years),
            "comparisons": comparisons,
            "source": "Banco Central do Brasil / Focus",
            "current_ref_date": current_ref_date,
            "history": [{"date": day, "values": observations[day]} for day in sorted(observations)],
        },
        {
            "ready": ready,
            "comparison_dates": comparison_dates,
            "errors": errors,
            "fallback": bool(cached_comparisons or mirrored_comparisons),
            "fallback_source": "BCB_GITHUB_MIRROR" if mirrored_comparisons and not cached_comparisons and len(mirrored_comparisons) == len(errors) else None,
            "cached_comparisons": sorted(cached_comparisons),
            "cache_errors": cache_errors,
        },
    )


def _tone_from_change(
    value: float | None, *, positive_when_lower: bool, threshold: float
) -> str:
    if value is None or abs(value) < threshold:
        return "neutral"
    improved = value < 0 if positive_when_lower else value > 0
    return "positive" if improved else "negative"


def _tone_score(tone: str) -> int:
    if tone == "positive":
        return 1
    if tone == "negative":
        return -1
    return 0


def _metric_value(metrics: Any, key: str, field: str = "value") -> float | None:
    if not isinstance(metrics, dict) or not isinstance(metrics.get(key), dict):
        return None
    return _finite(metrics[key].get(field))


def _trend_change(
    focus_trend: Any,
    period: str,
    key: str,
    *,
    year: int | None = None,
) -> float | None:
    if not isinstance(focus_trend, dict):
        return None
    comparisons = focus_trend.get("comparisons")
    if not isinstance(comparisons, dict):
        return None
    comparison = comparisons.get(period)
    if not isinstance(comparison, dict):
        return None

    points: Any = None
    if year is not None:
        points_by_year = comparison.get("points_by_year")
        if isinstance(points_by_year, dict):
            points = points_by_year.get(str(year))
        if points is None and focus_trend.get("comparison_year") == year:
            points = comparison.get("points")
    else:
        points = comparison.get("points")

    if not isinstance(points, dict) or not isinstance(points.get(key), dict):
        return None
    return _finite(points[key].get("change"))


def build_investor_summary(result: dict[str, Any], focus_trend: Any) -> dict[str, Any]:
    """Build a transparent three-channel Brazil view for an Otello investor."""
    metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    focus = result.get("focus") if isinstance(result.get("focus"), dict) else {}
    values = focus.get("values") if isinstance(focus.get("values"), dict) else {}
    as_of = str(result.get("as_of_date") or "")
    year = (
        int(as_of[:4]) if len(as_of) >= 4 and as_of[:4].isdigit() else date.today().year
    )

    selic_now = _metric_value(metrics, "selic")
    selic_current_year = _finite(
        (_focus_point(values, "selic", year) or {}).get("median")
    )
    selic_next_year = _finite(
        (_focus_point(values, "selic", year + 1) or {}).get("median")
    )
    expected_easing_current_year_bp = (
        (selic_current_year - selic_now) * 100
        if selic_now is not None and selic_current_year is not None
        else None
    )
    expected_easing_bp = (
        (selic_next_year - selic_now) * 100
        if selic_now is not None and selic_next_year is not None
        else None
    )
    expected_current_to_next_year_bp = (
        (selic_next_year - selic_current_year) * 100
        if selic_current_year is not None and selic_next_year is not None
        else None
    )

    # Preserve the existing regime logic: the next-year expectation remains the
    # long-duration valuation signal, while the UI now also exposes current-year moves.
    selic_30d = _trend_change(focus_trend, "30d", "selic", year=year + 1)
    ipca_30d = _trend_change(focus_trend, "30d", "ipca", year=year + 1)
    rate_tone = _tone_from_change(selic_30d, positive_when_lower=True, threshold=0.10)
    if rate_tone == "neutral" and expected_easing_bp is not None:
        if expected_easing_bp <= -50:
            rate_tone = "positive"
        elif expected_easing_bp >= 50:
            rate_tone = "negative"
    inflation_tone = _tone_from_change(
        ipca_30d, positive_when_lower=True, threshold=0.05
    )
    if rate_tone == "neutral" and inflation_tone != "neutral":
        rate_tone = inflation_tone

    activity_values = [
        value
        for value in (
            _metric_value(metrics, "ibc_br"),
            _metric_value(metrics, "ibc_services"),
        )
        if value is not None
    ]
    if len(activity_values) >= 2 and all(value > 0 for value in activity_values):
        activity_tone = "positive"
    elif len(activity_values) >= 2 and all(value < 0 for value in activity_values):
        activity_tone = "negative"
    else:
        activity_tone = "neutral"

    brl_change_1m = _metric_value(metrics, "brl_nok", "change_1m_pct")
    currency_tone = _tone_from_change(
        brl_change_1m, positive_when_lower=False, threshold=1.0
    )

    score = sum(_tone_score(tone) for tone in (rate_tone, activity_tone, currency_tone))
    if score >= 2:
        overall_tone = "positive"
        headline = "Makrobildet er i bedring"
    elif score <= -2:
        overall_tone = "negative"
        headline = "Makrobildet er blitt mer krevende"
    else:
        overall_tone = "neutral"
        headline = "Makrobildet er blandet"

    rate_summary = "Rentebanen er stabil i Focus."
    if selic_30d is not None:
        direction = "ned" if selic_30d < 0 else "opp" if selic_30d > 0 else "uendret"
        rate_summary = f"Neste års Selic-estimat er {direction} {abs(selic_30d) * 100:.0f} bp siste 30 dager."
    elif expected_easing_bp is not None:
        direction = "lavere" if expected_easing_bp < 0 else "høyere"
        rate_summary = f"Focus peker mot {abs(expected_easing_bp):.0f} bp {direction} rente enn i dag neste år."

    if activity_tone == "positive":
        activity_summary = (
            "Både samlet aktivitet og tjenester viser positiv siste månedsutvikling."
        )
    elif activity_tone == "negative":
        activity_summary = (
            "Både samlet aktivitet og tjenester viser negativ siste månedsutvikling."
        )
    else:
        activity_summary = "Aktivitetssignalene er blandede eller omtrent flate."

    if brl_change_1m is None:
        currency_summary = "Månedsendring i BRL/NOK er ikke tilgjengelig."
    else:
        currency_summary = f"BRL/NOK er {brl_change_1m:+.1f} % siste måned, med direkte effekt på Otellos Bemobi-verdi i NOK."

    return {
        "tone": overall_tone,
        "headline": headline,
        "score": score,
        "method": "Tre transparente kanaler: rentebane, økonomisk aktivitet og BRL/NOK. Ingen AI-score.",
        "drivers": {
            "valuation": {
                "tone": rate_tone,
                "label": "Verdsettelse",
                "summary": rate_summary,
            },
            "operations": {
                "tone": activity_tone,
                "label": "Bemobi-drift",
                "summary": activity_summary,
            },
            "nav_fx": {
                "tone": currency_tone,
                "label": "Otello NAV",
                "summary": currency_summary,
            },
        },
        "rate_path": {
            "current": selic_now,
            "current_year_estimate": selic_current_year,
            "next_year_estimate": selic_next_year,
            "expected_change_to_current_year_bp": expected_easing_current_year_bp,
            "expected_change_to_next_year_bp": expected_easing_bp,
            "expected_change_current_to_next_year_bp": expected_current_to_next_year_bp,
        },
    }
