from __future__ import annotations

import hashlib
import json
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime, time as dt_time, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from b3_calendar import is_ash_wednesday, is_b3_trading_day
from bounded_response import read_response_bytes
from repository import D1WriteRepository

BMOB3_SYMBOL = "BMOB3"
B3_TZ = ZoneInfo("America/Sao_Paulo")
B3_QUOTE_URL = "https://cotacao.b3.com.br/mds/api/v1/instrumentQuotation/BMOB3"
B3_PUBLIC_DELAY_MINUTES = 15
MAX_QUOTE_BYTES = 256 * 1024
INTRADAY_START = dt_time(10, 15)
ASH_WEDNESDAY_START = dt_time(13, 15)
EOD_FINALIZE_AFTER = dt_time(19, 15)
# A same-session secondary LAST quote may only qualify as EOD fallback late in the session.
# This is never recorded as an official B3 CLOSE.
SECONDARY_EOD_MIN_TIME = dt_time(16, 45)
YAHOO_SYMBOL = "BMOB3.SA"
YAHOO_QUERY1_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
YAHOO_QUERY2_BASE = "https://query2.finance.yahoo.com/v8/finance/chart"
YAHOO_CHART_BASES = (YAHOO_QUERY1_BASE, YAHOO_QUERY2_BASE)
MAX_YAHOO_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Bmob3WebQuote:
    symbol: str
    price: Decimal
    provider_datetime: datetime
    open_price: Decimal | None
    min_price: Decimal | None
    max_price: Decimal | None
    average_price: Decimal | None
    price_change_pct: Decimal | None
    total_trades: int | None
    description: str | None
    market_name: str | None

    @property
    def trading_date(self) -> str:
        return self.provider_datetime.astimezone(B3_TZ).date().isoformat()

    @property
    def provider_at(self) -> str:
        return self.provider_datetime.astimezone(UTC).isoformat().replace("+00:00", "Z")

    @property
    def observed_at(self) -> str:
        effective = self.provider_datetime - timedelta(minutes=B3_PUBLIC_DELAY_MINUTES)
        return effective.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Bmob3YahooQuote:
    price: Decimal
    provider_datetime: datetime
    exchange_timezone: str
    volume_shares: int | None
    volume_basis: str | None

    @property
    def trading_date(self) -> str:
        return self.provider_datetime.astimezone(B3_TZ).date().isoformat()

    @property
    def provider_at(self) -> str:
        return self.provider_datetime.astimezone(UTC).isoformat().replace("+00:00", "Z")

    @property
    def observed_at(self) -> str:
        return self.provider_at


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _nonnegative_int(value: Any) -> int | None:
    number = _decimal(value)
    if number is None or not number.is_finite() or number < 0:
        return None
    integral = number.to_integral_value()
    if number != integral:
        return None
    return int(integral)


def parse_bmob3_web_quote(payload: bytes | str) -> Bmob3WebQuote:
    text = payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload
    if len(text.encode("utf-8")) > MAX_QUOTE_BYTES:
        raise ValueError("B3 quote response overstiger Worker-grensen")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("B3 quote response is not an object")
    if ((data.get("BizSts") or {}).get("cd")) != "OK":
        raise ValueError(f"B3 quote status is not OK: {data.get('BizSts')!r}")

    timestamp = ((data.get("Msg") or {}).get("dtTm"))
    if not timestamp:
        raise ValueError("B3 quote response is missing Msg.dtTm")
    provider_datetime = datetime.strptime(str(timestamp), "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=B3_TZ
    )

    selected: dict[str, Any] | None = None
    for item in data.get("Trad") or []:
        security = item.get("scty") or {}
        if str(security.get("symb") or "").upper() == BMOB3_SYMBOL:
            selected = item
            break
    if selected is None:
        raise ValueError("B3 quote response did not contain BMOB3")

    security = selected.get("scty") or {}
    quotation = security.get("SctyQtn") or {}
    price = _decimal(quotation.get("curPrc"))
    if price is None or price <= 0:
        raise ValueError(f"B3 BMOB3 curPrc is invalid: {quotation.get('curPrc')!r}")

    total_trades = selected.get("ttlQty")
    try:
        total_trades = int(total_trades) if total_trades is not None else None
    except (TypeError, ValueError):
        total_trades = None

    return Bmob3WebQuote(
        symbol=BMOB3_SYMBOL,
        price=price,
        provider_datetime=provider_datetime,
        open_price=_decimal(quotation.get("opngPric")),
        min_price=_decimal(quotation.get("minPric")),
        max_price=_decimal(quotation.get("maxPric")),
        average_price=_decimal(quotation.get("avrgPric")),
        price_change_pct=_decimal(quotation.get("prcFlcn")),
        total_trades=total_trades,
        description=str(security.get("desc")) if security.get("desc") is not None else None,
        market_name=(
            str((security.get("mkt") or {}).get("nm"))
            if (security.get("mkt") or {}).get("nm") is not None
            else None
        ),
    )


def parse_bmob3_yahoo_quote(payload: bytes | str) -> Bmob3YahooQuote:
    text = payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload
    if len(text.encode("utf-8")) > MAX_YAHOO_BYTES:
        raise ValueError("Yahoo BMOB3 response overstiger Worker-grensen")
    result, meta, timezone_name = _validated_yahoo_result(json.loads(text))

    timestamps = result.get("timestamp")
    indicators = result.get("indicators")
    quote_rows = indicators.get("quote") if isinstance(indicators, dict) else None
    quote_row = (
        quote_rows[0]
        if isinstance(quote_rows, list)
        and len(quote_rows) == 1
        and isinstance(quote_rows[0], dict)
        else None
    )
    closes = quote_row.get("close") if quote_row is not None else None
    volumes = quote_row.get("volume") if quote_row is not None else None
    latest_close = _latest_timestamped_close(timestamps, closes)
    if latest_close is not None:
        timestamp, price = latest_close
    else:
        regular_market_time = meta.get("regularMarketTime")
        price = _decimal(meta.get("regularMarketPrice"))
        if regular_market_time is None or price is None or price <= 0:
            raise ValueError("Yahoo BMOB3 response mangler tidsstemplet intradagkurs")
        try:
            timestamp = int(regular_market_time)
        except (TypeError, ValueError) as exc:
            raise ValueError("Yahoo BMOB3 regularMarketTime er ugyldig") from exc

    regular_volume = _nonnegative_int(meta.get("regularMarketVolume"))
    minute_volume = (
        _minute_volume_through(timestamps, volumes, timestamp)
        if regular_volume is None
        else None
    )
    if regular_volume is not None:
        volume_shares = regular_volume
        volume_basis = "YAHOO_REGULAR_MARKET_VOLUME"
    else:
        volume_shares = minute_volume
        volume_basis = "YAHOO_1M_VOLUME_SUM" if minute_volume is not None else None

    provider_datetime = datetime.fromtimestamp(timestamp, tz=UTC)
    return Bmob3YahooQuote(
        price=price,
        provider_datetime=provider_datetime,
        exchange_timezone=timezone_name,
        volume_shares=volume_shares,
        volume_basis=volume_basis,
    )


def _validated_yahoo_result(
    data: Any,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    if not isinstance(data, dict):
        raise ValueError("Yahoo BMOB3 response is not an object")
    chart = data.get("chart")
    if not isinstance(chart, dict):
        raise ValueError("Yahoo BMOB3 response mangler chart")
    if chart.get("error"):
        raise ValueError(f"Yahoo BMOB3 response inneholder feil: {chart.get('error')}")
    results = chart.get("result")
    if (
        not isinstance(results, list)
        or len(results) != 1
        or not isinstance(results[0], dict)
    ):
        raise ValueError("Yahoo BMOB3 response mangler én entydig resultatserie")

    result = results[0]
    meta = result.get("meta")
    if not isinstance(meta, dict):
        raise ValueError("Yahoo BMOB3 response mangler metadata")
    if str(meta.get("symbol") or "") != YAHOO_SYMBOL:
        raise ValueError(f"Yahoo BMOB3 symbol matcher ikke {YAHOO_SYMBOL}")
    if str(meta.get("currency") or "") != "BRL":
        raise ValueError("Yahoo BMOB3 valuta er ikke BRL")

    timezone_name = str(meta.get("exchangeTimezoneName") or "")
    if timezone_name != "America/Sao_Paulo":
        raise ValueError("Yahoo BMOB3 exchangeTimezoneName er ikke America/Sao_Paulo")
    try:
        ZoneInfo(timezone_name)
    except (KeyError, ValueError) as exc:
        raise ValueError("Yahoo BMOB3 har ugyldig exchangeTimezoneName") from exc
    return result, meta, timezone_name


def _latest_timestamped_close(
    timestamps: Any, closes: Any
) -> tuple[int, Decimal] | None:
    if not (
        isinstance(timestamps, list)
        and isinstance(closes, list)
        and len(timestamps) == len(closes)
    ):
        return None

    candidates: list[tuple[int, Decimal]] = []
    for raw_timestamp, raw_close in zip(timestamps, closes, strict=True):
        if raw_close is None:
            continue
        try:
            timestamp = int(raw_timestamp)
            price = Decimal(str(raw_close))
        except (InvalidOperation, TypeError, ValueError):
            continue
        if price.is_finite() and Decimal("0") < price < Decimal("100000"):
            candidates.append((timestamp, price))
    return max(candidates, key=lambda item: item[0]) if candidates else None


def _minute_volume_through(
    timestamps: Any, volumes: Any, latest_timestamp: int
) -> int | None:
    if not (
        isinstance(timestamps, list)
        and isinstance(volumes, list)
        and len(timestamps) == len(volumes)
    ):
        return None

    valid_volumes: list[int] = []
    for raw_timestamp, raw_volume in zip(timestamps, volumes, strict=True):
        try:
            volume_timestamp = int(raw_timestamp)
        except (TypeError, ValueError):
            continue
        volume = _nonnegative_int(raw_volume)
        if volume_timestamp <= latest_timestamp and volume is not None:
            valid_volumes.append(volume)
    return sum(valid_volumes) if valid_volumes else None


def _quote_metadata(quote: Bmob3WebQuote, *, feed_mode: str) -> dict[str, Any]:
    return {
        "feed": "B3_PUBLIC_WEB_QUOTE",
        "feed_mode": feed_mode,
        "price_semantics": "DELAYED_CURRENT_PRICE_NOT_COTAHIST_CLOSE",
        "public_delay_minutes": B3_PUBLIC_DELAY_MINUTES,
        "provider_timestamp_sao_paulo": quote.provider_datetime.isoformat(),
        "provider_timestamp_utc": quote.provider_at,
        "market_data_effective_at": quote.observed_at,
        "open_price": format(quote.open_price, "f") if quote.open_price is not None else None,
        "min_price": format(quote.min_price, "f") if quote.min_price is not None else None,
        "max_price": format(quote.max_price, "f") if quote.max_price is not None else None,
        "average_price": format(quote.average_price, "f") if quote.average_price is not None else None,
        "price_change_pct": format(quote.price_change_pct, "f") if quote.price_change_pct is not None else None,
        "total_trades": quote.total_trades,
        "description": quote.description,
        "market_name": quote.market_name,
        "official_close_upgrade": "B3 daily COTAHIST CLOSE outranks same-day LAST when available",
        "payload_policy": "BOUNDED_JSON_RESPONSE",
    }


def _yahoo_volume_metadata(quote: Bmob3YahooQuote) -> dict[str, Any]:
    if quote.volume_shares is None:
        return {}
    return {
        "volume_shares": quote.volume_shares,
        "volume_source": "YAHOO_FINANCE",
        "volume_basis": quote.volume_basis,
        "volume_provisional": True,
        "volume_observed_at": quote.observed_at,
        "volume_semantics": "INTRADAY_CUMULATIVE_NOT_OFFICIAL_CLOSE",
    }


def _yahoo_url(base: str) -> str:
    query = urllib.parse.urlencode(
        {
            "interval": "1m",
            "range": "1d",
            "includePrePost": "false",
            "events": "div,splits",
        }
    )
    return f"{base}/{urllib.parse.quote(YAHOO_SYMBOL, safe='')}?{query}"


async def download_bmob3_web_quote(
    *,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> tuple[str, bytes]:
    if fetcher is None:
        from workers import fetch

        fetcher = fetch
    response = await fetcher(
        B3_QUOTE_URL,
        headers={
            "User-Agent": "Mozilla/5.0 otello-tracker/1.0 (+private research)",
            "Accept": "application/json",
        },
    )
    if not bool(getattr(response, "ok", False)):
        status = getattr(response, "status", "unknown")
        raise RuntimeError(f"B3 BMOB3 quote feilet med HTTP {status}")
    payload = await read_response_bytes(
        response,
        max_bytes=MAX_QUOTE_BYTES,
        label="B3 quote response",
    )
    if not payload.lstrip().startswith(b"{"):
        raise ValueError("B3 quote endpoint returnerte ikke JSON")
    return B3_QUOTE_URL, payload


async def download_bmob3_yahoo_quote(
    *,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> tuple[str, bytes, Bmob3YahooQuote, str]:
    if fetcher is None:
        from workers import fetch

        fetcher = fetch
    failures: list[str] = []
    for base in YAHOO_CHART_BASES:
        url = _yahoo_url(base)
        try:
            response = await fetcher(
                url,
                headers={
                    "User-Agent": "OtelloTracker/1.0 (+https://otellotracker.com)",
                    "Accept": "application/json,*/*;q=0.8",
                },
            )
            if not bool(getattr(response, "ok", False)):
                raise RuntimeError(f"HTTP {getattr(response, 'status', 'unknown')}")
            payload = await read_response_bytes(
                response,
                max_bytes=MAX_YAHOO_BYTES,
                label="Yahoo BMOB3 chart JSON",
            )
            quote = parse_bmob3_yahoo_quote(payload)
            return url, payload, quote, base
        except Exception as exc:
            failures.append(f"{urllib.parse.urlsplit(base).netloc}: {str(exc)[:300]}")
    raise RuntimeError("Yahoo BMOB3 intradag feilet på alle endepunkter: " + "; ".join(failures))


async def _persist_quote(
    repository: D1WriteRepository,
    quote: Bmob3WebQuote,
    payload: bytes,
    *,
    source_url: str,
    feed_mode: str,
    external_id: str,
    document_type: str,
    title: str,
    volume_quote: Bmob3YahooQuote | None = None,
) -> int:
    digest = hashlib.sha256(payload).hexdigest()
    metadata = _quote_metadata(quote, feed_mode=feed_mode)
    if (
        volume_quote is not None
        and volume_quote.trading_date == quote.trading_date
        and volume_quote.volume_shares is not None
    ):
        metadata.update(_yahoo_volume_metadata(volume_quote))
    if feed_mode == "EOD_LAST_QUOTE":
        metadata["price_semantics"] = "FINAL_DELAYED_WEB_QUOTE_NOT_COTAHIST_CLOSE"
    document_id = await repository.create_source_document(
        source_code="B3",
        external_id=external_id.format(digest=digest),
        document_type=document_type,
        title=title,
        url=source_url,
        published_at=quote.provider_at,
        content_sha256=digest,
        metadata=metadata,
    )
    return await repository.upsert_market_price(
        symbol=BMOB3_SYMBOL,
        observed_at=quote.observed_at,
        trading_date=quote.trading_date,
        price_type="LAST",
        price=format(quote.price, "f"),
        currency="BRL",
        source_code="B3",
        source_document_id=document_id,
        quality="DIRECT",
        metadata=metadata,
    )


async def _persist_yahoo_quote(
    repository: D1WriteRepository,
    quote: Bmob3YahooQuote,
    payload: bytes,
    *,
    source_url: str,
    provider_base: str,
    fallback_reason: str,
    eod_check: bool = False,
) -> int:
    digest = hashlib.sha256(payload).hexdigest()
    metadata = {
        "feed": "YAHOO_FINANCE_CHART",
        "feed_mode": "SECONDARY_EOD_LAST_FALLBACK" if eod_check else "SECONDARY_INTRADAY_FALLBACK",
        "provider": "Yahoo Finance",
        "provider_symbol": YAHOO_SYMBOL,
        "provider_endpoint": provider_base,
        "provider_endpoints": list(YAHOO_CHART_BASES),
        "exchange_timezone": quote.exchange_timezone,
        "price_semantics": (
            "SECONDARY_LATE_SESSION_LAST_NOT_OFFICIAL_CLOSE"
            if eod_check else "SECONDARY_INTRADAY_LAST_NOT_OFFICIAL_CLOSE"
        ),
        "market_data_effective_at": quote.observed_at,
        "provider_timestamp_utc": quote.provider_at,
        "source_policy": "UNOFFICIAL_SECONDARY_FALLBACK",
        "fallback_only": True,
        "fallback_from": B3_QUOTE_URL,
        "fallback_reason": fallback_reason[:700],
        "official_close_upgrade": "B3 daily COTAHIST CLOSE outranks same-day LAST when available",
        "payload_policy": "BOUNDED_JSON_RESPONSE",
        **_yahoo_volume_metadata(quote),
    }
    document_id = await repository.create_source_document(
        source_code="YAHOO_FINANCE",
        external_id=(
            f"bmob3-eod-last-check-{quote.trading_date}"
            if eod_check else f"bmob3-yahoo-intraday-{digest[:20]}"
        ),
        document_type="EOD_MARKET_DATA_CHECK" if eod_check else "API_RESPONSE",
        title=(
            f"BMOB3 Yahoo Finance late-session LAST fallback {quote.trading_date}"
            if eod_check else f"BMOB3 Yahoo Finance intraday fallback {quote.provider_at}"
        ),
        url=source_url,
        published_at=quote.provider_at,
        content_sha256=digest,
        metadata=metadata,
    )
    return await repository.upsert_market_price(
        symbol=BMOB3_SYMBOL,
        observed_at=quote.observed_at,
        trading_date=quote.trading_date,
        price_type="LAST",
        price=format(quote.price, "f"),
        currency="BRL",
        source_code="YAHOO_FINANCE",
        source_document_id=document_id,
        quality="DIRECT",
        metadata=metadata,
    )


async def refresh_bmob3_intraday_price(
    database: Any | None = None,
    *,
    repository: D1WriteRepository | None = None,
    now: datetime | None = None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    if repository is None:
        if database is None:
            raise ValueError("D1 database eller repository må oppgis")
        repository = D1WriteRepository(database)

    current = now or datetime.now(B3_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=B3_TZ)
    current = current.astimezone(B3_TZ)
    day = current.date()
    target_date = day.isoformat()

    if not is_b3_trading_day(day):
        return {"status": "skipped", "reason": "not_b3_trading_day", "target_date": target_date}
    start = ASH_WEDNESDAY_START if is_ash_wednesday(day) else INTRADAY_START
    if current.time().replace(tzinfo=None) < start:
        return {"status": "skipped", "reason": "before_b3_quote_window", "target_date": target_date}
    if current.time().replace(tzinfo=None) >= EOD_FINALIZE_AFTER:
        return {"status": "skipped", "reason": "eod_window_has_priority", "target_date": target_date}

    b3_error: str | None = None
    try:
        url, payload = await download_bmob3_web_quote(fetcher=fetcher)
        quote = parse_bmob3_web_quote(payload)
        if quote.trading_date != target_date:
            raise RuntimeError(
                f"B3 provider_date_mismatch: target={target_date}, provider={quote.trading_date}"
            )
    except Exception as exc:
        b3_error = str(exc)
    else:
        volume_quote: Bmob3YahooQuote | None = None
        try:
            _, _, candidate_volume_quote, _ = await download_bmob3_yahoo_quote(fetcher=fetcher)
            if candidate_volume_quote.trading_date == target_date:
                volume_quote = candidate_volume_quote
        except Exception:
            volume_quote = None

        price_id = await _persist_quote(
            repository,
            quote,
            payload,
            source_url=url,
            feed_mode="DELAYED_INTRADAY",
            external_id="bmob3-web-quote-{digest:.20}",
            document_type="API_RESPONSE",
            title=f"B3 public BMOB3 delayed web quote {quote.provider_at}",
            volume_quote=volume_quote,
        )
        return {
            "status": "ok",
            "feed_mode": "delayed_intraday",
            "price_id": price_id,
            "price_type": "LAST",
            "quality": "DIRECT",
            "price_brl": format(quote.price, "f"),
            "trading_date": quote.trading_date,
            "observed_at": quote.observed_at,
            "provider_at": quote.provider_at,
            "delay_minutes": B3_PUBLIC_DELAY_MINUTES,
            "source_url": url,
            "volume_shares": volume_quote.volume_shares if volume_quote else None,
            "volume_source": "YAHOO_FINANCE" if volume_quote and volume_quote.volume_shares is not None else None,
        }

    try:
        yahoo_url, yahoo_payload, yahoo_quote, provider_base = await download_bmob3_yahoo_quote(
            fetcher=fetcher
        )
    except Exception as exc:
        raise RuntimeError(
            f"B3 BMOB3 intradag feilet: {b3_error}; Yahoo fallback feilet: {str(exc)[:700]}"
        ) from exc
    if yahoo_quote.trading_date != target_date:
        raise RuntimeError(
            "B3 BMOB3 intradag feilet: "
            f"{b3_error}; Yahoo fallback var stale: target={target_date}, "
            f"provider={yahoo_quote.trading_date}"
        )

    price_id = await _persist_yahoo_quote(
        repository,
        yahoo_quote,
        yahoo_payload,
        source_url=yahoo_url,
        provider_base=provider_base,
        fallback_reason=b3_error or "ukjent B3-feil",
    )
    return {
        "status": "ok",
        "feed_mode": "yahoo_intraday_fallback",
        "price_id": price_id,
        "price_type": "LAST",
        "quality": "DIRECT",
        "price_brl": format(yahoo_quote.price, "f"),
        "trading_date": yahoo_quote.trading_date,
        "observed_at": yahoo_quote.observed_at,
        "provider_at": yahoo_quote.provider_at,
        "source_url": yahoo_url,
        "provider_endpoint": provider_base,
        "fallback_from": "B3_PUBLIC_WEB_QUOTE",
        "fallback_reason": b3_error,
        "volume_shares": yahoo_quote.volume_shares,
        "volume_source": "YAHOO_FINANCE" if yahoo_quote.volume_shares is not None else None,
    }


async def bmob3_eod_check_done(repository: D1WriteRepository, target_date: str) -> bool:
    marker_id = f"bmob3-eod-last-check-{target_date}"
    marker = await repository.first(
        """
        SELECT 1 AS ok
        FROM source_documents sd
        JOIN sources s ON s.id=sd.source_id
        JOIN market_prices mp ON mp.source_document_id=sd.id AND mp.source_id=s.id
        JOIN instruments i ON i.id=mp.instrument_id
        WHERE i.symbol='BMOB3' AND mp.trading_date=? AND mp.price_type='LAST'
          AND s.code IN ('B3','YAHOO_FINANCE') AND (
              sd.external_id=? OR json_extract(sd.metadata_json,'$.logical_external_id')=?
          )
        LIMIT 1
        """,
        (target_date, marker_id, marker_id),
    )
    if marker is not None:
        return True
    official_close = await repository.first(
        """
        SELECT 1 AS ok
        FROM market_prices mp
        JOIN instruments i ON i.id=mp.instrument_id
        JOIN sources s ON s.id=mp.source_id
        WHERE i.symbol='BMOB3' AND s.code='B3'
          AND mp.trading_date=? AND mp.price_type='CLOSE'
        LIMIT 1
        """,
        (target_date,),
    )
    return official_close is not None


async def _official_eod_fallback(
    repository: D1WriteRepository,
    *,
    target_date: str,
    fetcher: Callable[..., Awaitable[Any]] | None,
    quote_error: str,
) -> dict[str, Any]:
    """Prefer the official same-day CLOSE; use a clearly labelled secondary LAST only
    when both B3 quote and the official daily file cannot provide today's data.

    A stale Yahoo quote is not acceptable. If neither source supplies a validated
    same-session late quote, the error remains critical for the watchdog.
    """
    from b3_full_refresh import refresh_bmob3_close

    try:
        fallback = await refresh_bmob3_close(
            repository,
            target_date=target_date,
            max_lookback_days=0,
            fetcher=fetcher,
        )
    except Exception as exc:
        cotahist_problem = f"{type(exc).__name__}: {str(exc)[:300]}"
    else:
        if fallback.get("status") == "ok" and fallback.get("trading_date") == target_date:
            return {
                "status": "ok",
                "feed_mode": "official_cotahist_fallback",
                "target_date": target_date,
                "price_id": fallback.get("price_id"),
                "price_type": "CLOSE",
                "quality": "DIRECT",
                "price_brl": fallback.get("price_brl"),
                "source_document_id": fallback.get("source_document_id"),
                "fallback_from": "B3_PUBLIC_WEB_QUOTE",
                "fallback_reason": quote_error[:700],
                "attempted_dates": fallback.get("attempted_dates"),
            }
        cotahist_problem = f"not_available: {str(fallback)[:300]}"

    try:
        yahoo_url, yahoo_payload, yahoo_quote, provider_base = await download_bmob3_yahoo_quote(
            fetcher=fetcher
        )
        if yahoo_quote.trading_date != target_date:
            raise ValueError(
                f"stale_yahoo_session: target={target_date}, provider={yahoo_quote.trading_date}"
            )
        if yahoo_quote.provider_datetime.astimezone(B3_TZ).time().replace(tzinfo=None) < SECONDARY_EOD_MIN_TIME:
            raise ValueError("stale_yahoo_late_session: quote earlier than 16:45 Sao Paulo")
    except Exception as exc:
        raise RuntimeError(
            "BMOB3 EOD: B3 quote unavailable, COTAHIST unavailable and "
            "no verified late-session Yahoo LAST: "
            f"quote={quote_error[:250]}; cotahist={cotahist_problem[:350]}; "
            f"yahoo={type(exc).__name__}: {str(exc)[:350]}"
        ) from exc

    price_id = await _persist_yahoo_quote(
        repository,
        yahoo_quote,
        yahoo_payload,
        source_url=yahoo_url,
        provider_base=provider_base,
        fallback_reason=f"B3 quote: {quote_error[:250]}; COTAHIST: {cotahist_problem[:300]}",
        eod_check=True,
    )
    return {
        "status": "ok",
        "feed_mode": "yahoo_eod_last_fallback",
        "target_date": target_date,
        "price_id": price_id,
        "price_type": "LAST",
        "quality": "DIRECT",
        "price_brl": format(yahoo_quote.price, "f"),
        "observed_at": yahoo_quote.observed_at,
        "provider_at": yahoo_quote.provider_at,
        "source_url": yahoo_url,
        "source_policy": "UNOFFICIAL_SECONDARY_FALLBACK",
        "official_close_confirmed": False,
        "fallback_from": "B3_PUBLIC_WEB_QUOTE_AND_COTAHIST",
        "fallback_reason": quote_error[:700],
        "cotahist_reason": cotahist_problem[:500],
    }


async def finalize_bmob3_eod_price(
    repository: D1WriteRepository,
    *,
    target_date: str,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    if await bmob3_eod_check_done(repository, target_date):
        return {"status": "skipped", "reason": "eod_already_finalized", "target_date": target_date}

    try:
        url, payload = await download_bmob3_web_quote(fetcher=fetcher)
        quote = parse_bmob3_web_quote(payload)
    except Exception as exc:
        return await _official_eod_fallback(
            repository,
            target_date=target_date,
            fetcher=fetcher,
            quote_error=str(exc),
        )

    if quote.trading_date != target_date:
        return await _official_eod_fallback(
            repository,
            target_date=target_date,
            fetcher=fetcher,
            quote_error=(
                f"provider_date_mismatch: target={target_date}, provider={quote.trading_date}"
            ),
        )
    price_id = await _persist_quote(
        repository,
        quote,
        payload,
        source_url=url,
        feed_mode="EOD_LAST_QUOTE",
        external_id=f"bmob3-eod-last-check-{target_date}",
        document_type="EOD_MARKET_DATA_CHECK",
        title=f"BMOB3 B3 delayed EOD last-quote check {target_date}",
    )
    return {
        "status": "ok",
        "feed_mode": "eod_last_quote",
        "target_date": target_date,
        "price_id": price_id,
        "price_type": "LAST",
        "quality": "DIRECT",
        "price_brl": format(quote.price, "f"),
        "observed_at": quote.observed_at,
        "provider_at": quote.provider_at,
        "delay_minutes": B3_PUBLIC_DELAY_MINUTES,
        "source_url": url,
    }


async def maybe_finalize_bmob3_eod(
    database: Any | None = None,
    *,
    repository: D1WriteRepository | None = None,
    now: datetime | None = None,
    fetcher: Callable[..., Awaitable[Any]] | None = None,
) -> dict[str, Any]:
    if repository is None:
        if database is None:
            raise ValueError("D1 database eller repository må oppgis")
        repository = D1WriteRepository(database)

    current = now or datetime.now(B3_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=B3_TZ)
    current = current.astimezone(B3_TZ)
    day = current.date()
    target_date = day.isoformat()
    if not is_b3_trading_day(day):
        return {"status": "skipped", "reason": "not_b3_trading_day", "target_date": target_date}
    if current.time().replace(tzinfo=None) < EOD_FINALIZE_AFTER:
        return {"status": "skipped", "reason": "before_b3_eod_cutoff", "target_date": target_date}
    return await finalize_bmob3_eod_price(repository, target_date=target_date, fetcher=fetcher)
