from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

from fastapi.encoders import jsonable_encoder

try:
    from .nav_crosscheck import check_nav
except ImportError:
    from nav_crosscheck import check_nav


# Keep the hot-snapshot read path intentionally light. These wrappers preserve the public
# module names used by tests, but only import the expensive calculators if a snapshot really
# has to be rebuilt. A normal first-page HIT therefore avoids importing the whole NAV stack.
async def dashboard_summary(repository: Any) -> dict[str, Any]:
    try:
        from .dashboard_service import dashboard_summary as implementation
    except ImportError:
        from dashboard_service import dashboard_summary as implementation
    return await implementation(repository)


async def enrich_dashboard_summary(
    summary: dict[str, Any], repository: Any
) -> dict[str, Any]:
    try:
        from .dashboard_service import enrich_dashboard_summary as implementation
    except ImportError:
        from dashboard_service import enrich_dashboard_summary as implementation
    return await implementation(summary, repository)


async def economic_nav_summary(repository: Any) -> dict[str, Any]:
    try:
        from .economic_nav_investor import economic_nav_summary as implementation
    except ImportError:
        from economic_nav_investor import economic_nav_summary as implementation
    return await implementation(repository)


async def market_quote_details(repository: Any) -> dict[str, Any]:
    try:
        from .quote_details import market_quote_details as implementation
    except ImportError:
        from quote_details import market_quote_details as implementation
    return await implementation(repository)


async def buyback_overview_status(
    repository: Any, *args: Any, **kwargs: Any
) -> dict[str, Any]:
    try:
        from .buyback_dashboard import buyback_overview_status as implementation
    except ImportError:
        from buyback_dashboard import buyback_overview_status as implementation
    return await implementation(repository, *args, **kwargs)


async def overview_events(repository: Any) -> dict[str, Any]:
    try:
        from .overview_events import overview_events as implementation
    except ImportError:
        from overview_events import overview_events as implementation
    return await implementation(repository)


# Persisted hot snapshots contain already-rendered API payloads. Bump both the key
# and version whenever response semantics change so a newly deployed Worker cannot
# serve a payload produced by the previous application version.
STATE_KEY = "dashboard_hot_snapshot_v12"
SNAPSHOT_VERSION = 12
SNAPSHOT_MAX_AGE_SECONDS = 90 * 60
_COMPONENTS = {"summary", "economic", "quotes", "buyback", "events"}


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _discount_pct(price: float, nav_per_share: Any) -> float | None:
    nav = _number(nav_per_share)
    if nav is None or nav <= 0:
        return None
    return (1 - price / nav) * 100


def canonical_otec_quote(quotes: dict[str, Any]) -> dict[str, Any]:
    quote = dict((quotes.get("symbols") or {}).get("OTEC") or {})
    price = _number(quote.get("last"))
    if not quote.get("ready") or price is None or price <= 0:
        return {}
    quote["last"] = price
    return quote


def sync_otec_price(
    payload: dict[str, Any], quote: dict[str, Any], *, economic: bool = False
) -> dict[str, Any]:
    """Bruk markedsvisningens OTEC-kurs i alle kort med nåverdier."""
    price = _number(quote.get("last"))
    if price is None or price <= 0:
        return payload

    result = dict(payload)
    old_discount = _number(result.get("nav_discount_pct"))
    current_discount = _discount_pct(price, result.get("nav_per_share"))
    result.update(
        {
            "otec_price": price,
            "otec_price_updated_at": quote.get("last_updated_at"),
            "otec_price_trading_date": quote.get("trading_date"),
            "otec_price_type": quote.get("last_price_type"),
            "otec_price_source": quote.get("source"),
            "discount_pct" if economic else "nav_discount_pct": current_discount,
        }
    )
    if economic:
        result["conservative_discount_pct"] = _discount_pct(
            price, result.get("conservative_nav_per_share")
        )
        return result

    insights = dict(result.get("nav_discount_insights") or {})
    if insights:
        previous_insight_discount = _number(insights.get("discount_pct"))
        insights["share_price"] = price
        insights["discount_pct"] = current_discount
        nav = _number(insights.get("nav_per_share"))
        insights["upside_to_nav_pct"] = (
            (nav / price - 1) * 100
            if nav is not None and nav > 0
            else None
        )
        month_change = _number(insights.get("month_change_pp"))
        if (
            current_discount is not None
            and previous_insight_discount is not None
            and month_change is not None
        ):
            insights["month_change_pp"] = (
                month_change + current_discount - previous_insight_discount
            )
        range_1y = dict(insights.get("range_1y") or {})
        low = _number(range_1y.get("low"))
        high = _number(range_1y.get("high"))
        if current_discount is not None and low is not None and high is not None:
            range_1y["position_pct"] = (
                50.0 if high == low else (current_discount - low) / (high - low) * 100
            )
        insights["range_1y"] = range_1y
        result["nav_discount_insights"] = insights

    changes = dict(result.get("changes") or {})
    quote_daily_pct = _number((quote.get("changes") or {}).get("daily_pct"))
    if quote_daily_pct is not None:
        changes["otec_pct"] = quote_daily_pct
    discount_change = _number(changes.get("discount_pp"))
    if (
        current_discount is not None
        and old_discount is not None
        and discount_change is not None
    ):
        changes["discount_pp"] = discount_change + current_discount - old_discount
    if changes:
        result["changes"] = changes

    return result


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _snapshot_validation_reason(
    payload: dict[str, Any], *, generated: datetime | None, current: datetime
) -> str | None:
    """Use the same structural and exact-age checks for serving and diagnostics."""
    if payload.get("version") != SNAPSHOT_VERSION:
        return "version_mismatch"
    if not all(isinstance(payload.get(name), dict) for name in _COMPONENTS):
        return "missing_or_invalid_components"
    if generated is None:
        return "invalid_generated_at"
    age = (current - generated).total_seconds()
    if age < 0:
        return "generated_at_in_future"
    if age > SNAPSHOT_MAX_AGE_SECONDS:
        return "stale"
    return None


async def _build_dashboard_core(repository: Any) -> dict[str, Any]:
    async def build_summary() -> dict[str, Any]:
        summary = await dashboard_summary(repository)
        return await enrich_dashboard_summary(summary, repository)

    summary, economic, quotes = await asyncio.gather(
        build_summary(),
        economic_nav_summary(repository),
        market_quote_details(repository),
    )
    return {"summary": summary, "economic": economic, "quotes": quotes}


def _dashboard_nav_pair(snapshot: dict[str, Any]) -> dict[str, Any]:
    quote = canonical_otec_quote(snapshot["quotes"])
    return {
        "summary": sync_otec_price(snapshot["summary"], quote),
        "economic": sync_otec_price(snapshot["economic"], quote, economic=True),
    }


async def build_dashboard_hot_snapshot(repository: Any) -> dict[str, Any]:
    """Build the expensive first-screen payload outside the user request path."""
    core, buyback, events = await asyncio.gather(
        _build_dashboard_core(repository),
        buyback_overview_status(repository),
        overview_events(repository),
    )
    nav_pair = _dashboard_nav_pair(core)
    generated_at = _now_iso()

    return jsonable_encoder(
        {
            "version": SNAPSHOT_VERSION,
            "generated_at": generated_at,
            **nav_pair,
            "quotes": core["quotes"],
            "buyback": buyback,
            "events": events,
        }
    )


async def load_dashboard_hot_snapshot(
    repository: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    row = await repository.first(
        "SELECT value, updated_at FROM runtime_state WHERE key = ?",
        (STATE_KEY,),
    )
    if row is None:
        return None
    try:
        payload = json.loads(str(row.get("value") or ""))
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    generated_at = _parse_timestamp(
        payload.get("generated_at") or row.get("updated_at")
    )
    current = (now or datetime.now(UTC)).astimezone(UTC)
    if _snapshot_validation_reason(payload, generated=generated_at, current=current) is not None:
        return None
    # Older snapshots can contain already-rendered calendar titles. Normalize only
    # the two legacy titles, leaving dates, sources, identity and NAV data untouched.
    events = payload.get("events")
    if isinstance(events, dict) and isinstance(events.get("events"), list):
        titles = {
            "Betalingsdato for JCP": "Utbetaling av renter på egenkapital",
            "Ex-dato for JCP": "Ex-dato for renter på egenkapital",
        }
        for event in events["events"]:
            if isinstance(event, dict) and event.get("company") == "Bemobi":
                title = event.get("title")
                if isinstance(title, str) and title in titles:
                    event["title"] = titles[title]
    return payload


async def dashboard_bootstrap_payload(repository: Any) -> dict[str, Any]:
    """Return all first-screen components through one D1 snapshot read.

    A live calculation is kept only as a fail-safe for a missing/invalid snapshot.
    The response includes small timing metadata so cold-start vs application work can
    be distinguished in production without exposing investor internals.
    """
    started = perf_counter()
    snapshot = await load_dashboard_hot_snapshot(repository)
    source = "hot_snapshot"
    if snapshot is None:
        snapshot = await build_dashboard_hot_snapshot(repository)
        source = "live_fallback"

    return {
        **_dashboard_nav_pair(snapshot),
        "quotes": snapshot["quotes"],
        "buyback": snapshot["buyback"],
        "events": snapshot["events"],
        "meta": {
            "source": source,
            "snapshot_version": snapshot.get("version"),
            "generated_at": snapshot.get("generated_at"),
            "server_ms": round((perf_counter() - started) * 1000, 2),
        },
    }


async def dashboard_nav_pair_payload(repository: Any) -> dict[str, Any]:
    """Serve the NAV inputs from one snapshot, including on a cold start."""
    snapshot = await load_dashboard_hot_snapshot(repository)
    if snapshot is None:
        snapshot = await _build_dashboard_core(repository)
    return _dashboard_nav_pair(snapshot)


async def dashboard_hot_snapshot_status(
    repository: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Expose small, non-sensitive cache diagnostics without returning cached investor data."""
    row = await repository.first(
        "SELECT value, updated_at FROM runtime_state WHERE key = ?",
        (STATE_KEY,),
    )
    base = {
        "state_key": STATE_KEY,
        "expected_version": SNAPSHOT_VERSION,
        "available": row is not None,
        "valid": False,
        "cache_status": "MISS",
        "stored_version": None,
        "generated_at": None,
        "age_seconds": None,
        "bytes": 0,
        "components": [],
        "reason": "missing" if row is None else None,
    }
    if row is None:
        return base

    raw = str(row.get("value") or "")
    base["bytes"] = len(raw.encode("utf-8"))
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return {**base, "reason": "invalid_json", "generated_at": row.get("updated_at")}

    if not isinstance(payload, dict):
        return {
            **base,
            "reason": "invalid_payload",
            "generated_at": row.get("updated_at"),
        }

    stored_version = payload.get("version")
    generated_at = payload.get("generated_at") or row.get("updated_at")
    present_components = sorted(
        name for name in _COMPONENTS if isinstance(payload.get(name), dict)
    )
    current = (now or datetime.now(UTC)).astimezone(UTC)
    generated = _parse_timestamp(generated_at)
    age_seconds = (
        max(0, int((current - generated).total_seconds()))
        if generated is not None else None
    )
    reason = _snapshot_validation_reason(payload, generated=generated, current=current)

    valid = reason is None
    return {
        **base,
        "valid": valid,
        "nav_crosscheck": check_nav(payload),
        "cache_status": "HIT" if valid else "MISS",
        "stored_version": stored_version,
        "generated_at": generated_at,
        "age_seconds": age_seconds,
        "max_age_seconds": SNAPSHOT_MAX_AGE_SECONDS,
        "components": present_components,
        "reason": reason,
    }


async def dashboard_hot_component(
    repository: Any, component: str
) -> dict[str, Any] | None:
    """Return one cached API payload without changing its public response shape."""
    if component not in _COMPONENTS:
        raise ValueError(f"Unknown dashboard hot-snapshot component: {component}")
    payload = await load_dashboard_hot_snapshot(repository)
    if payload is None:
        return None
    value = payload.get(component)
    return value if isinstance(value, dict) else None


async def dashboard_hot_components(
    repository: Any, *components: str
) -> tuple[dict[str, Any] | None, ...]:
    """Return several cached components through one D1 snapshot read."""
    unknown = set(components) - _COMPONENTS
    if unknown:
        raise ValueError(
            "Unknown dashboard hot-snapshot component: " + sorted(unknown)[0]
        )
    payload = await load_dashboard_hot_snapshot(repository)
    if payload is None:
        return (None,) * len(components)
    return tuple(
        value if isinstance(value := payload.get(component), dict) else None
        for component in components
    )


async def refresh_dashboard_hot_snapshot(
    repository: Any,
    *,
    force: bool = True,
) -> dict[str, Any]:
    """Refresh the persisted first-screen snapshot, or seed it if it does not exist."""
    if not force:
        existing = await load_dashboard_hot_snapshot(repository)
        if existing is not None:
            return {
                "status": "skipped",
                "reason": "inputs_unchanged",
                "generated_at": existing.get("generated_at"),
            }

    payload = await build_dashboard_hot_snapshot(repository)
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    generated_at = str(payload["generated_at"])
    await repository.run(
        """
        INSERT INTO runtime_state(key, value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at
        """,
        (STATE_KEY, encoded, generated_at),
    )
    return {
        "status": "ok",
        "generated_at": generated_at,
        "bytes": len(encoded.encode("utf-8")),
        "nav_crosscheck": check_nav(payload),
        "components": sorted(_COMPONENTS),
    }
