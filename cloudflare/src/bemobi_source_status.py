from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class _SourceDefinition:
    key: str
    fact_types: tuple[str, ...]
    source_name: str | None
    source_label: str
    label: str


@dataclass(frozen=True)
class _OperationalSourceDefinition:
    key: str
    source_code: str
    source_label: str
    label: str


_OPERATIONAL_SOURCE_DEFINITIONS = (
    _OperationalSourceDefinition("norges_bank", "NORGES_BANK", "Norges Bank", "Valutakurser (BRL/NOK og USD/NOK)"),
    _OperationalSourceDefinition("b3", "B3", "B3", "Bemobi-kurs og markedsdata"),
    _OperationalSourceDefinition("euronext", "EURONEXT", "Euronext / OTEC", "OTEC-kurs og handler"),
    _OperationalSourceDefinition("yahoo_finance", "YAHOO_FINANCE", "Life360 / Yahoo Finance", "Life360-kurs"),
    _OperationalSourceDefinition("newsweb", "NEWSWEB", "NewsWeb", "Børsmeldinger og tilbakekjøp"),
    _OperationalSourceDefinition("otello_ir", "OTELLO_IR", "Otello IR", "Rapporter og selskapsinformasjon"),
    _OperationalSourceDefinition("life360_ir", "LIFE360_IR_LSEG", "Life360 IR / LSEG", "Reservekilde for Life360-kurs"),
)

_SOURCE_DEFINITIONS = (
    _SourceDefinition(
        "ir",
        ("OWNERSHIP", "ANALYST"),
        None,
        "Bemobi IR",
        "Eierandel og analytikerdekning",
    ),
    _SourceDefinition(
        "result_release", ("RESULT",), None, "CVM / Bemobi", "Resultater"
    ),
    _SourceDefinition(
        "consensus",
        ("FORWARD_CONSENSUS",),
        None,
        "Offentlige meglerhus",
        "Årsestimater / meglermodeller",
    ),
    _SourceDefinition(
        "xp_preview", ("NEXT_QUARTER",), "XP", "XP", "Forhåndsestimat neste kvartal"
    ),
)

_SKIPPED_DETAILS = {
    ("result_release", "latest_result_already_ingested"): (
        "Ingen ny rapport; siste offentlige rapport er allerede innlest."
    ),
    ("consensus", "source_specific_public_broker_models"): (
        "Kildeverifiserte meglermodeller beholdes til en nyere offentlig modell "
        "finnes."
    ),
}
_NOT_AVAILABLE_RESULTS = {
    ("xp_preview", "no_public_preview_for_next_quarter"): (
        "WAITING",
        "Ingen offentlig forhåndsrapport fra XP er funnet for neste kvartal.",
        False,
    ),
    ("xp_preview", "next_quarter_not_initialized"): (
        "WAITING",
        "Ingen offentlig forhåndsrapport fra XP er funnet for neste kvartal.",
        False,
    ),
}


def _sub_result(metadata: dict[str, Any], key: str) -> dict[str, Any]:
    result = metadata.get("result")
    if not isinstance(result, dict):
        return {}
    value = result.get(key)
    return value if isinstance(value, dict) else {}


# Public descriptions are deliberately bounded; provider messages and exceptions
# can contain English technical codes, URLs or other diagnostic details.
_REASON_DETAILS = {
    "rotating_cpu_budget": "Kontrollen er utsatt til en senere oppdatering.",
    "official_ir_refresh_failed": "Bemobis offisielle selskapsinformasjon kunne ikke oppdateres.",
    "official_distribution_ingestion_failed": "Offisielle opplysninger om utdelinger kunne ikke leses inn.",
    "confirmed_distribution_cash_sync_failed": "Bekreftede utdelinger kunne ikke avstemmes mot kontantdata.",
    "analyst_coverage_refresh_failed": "Analytikerdekningen kunne ikke oppdateres.",
    "no_new_result": "Ingen nyere resultatrapport er identifisert.",
    "no_official_result_document": "Ingen offisiell resultatrapport ble funnet.",
    "post_result_cvm_refresh_failed": "Oppfølgingen mot CVM etter resultatrapporten kunne ikke fullføres.",
    "custom_web_fetcher": "Kontrollen ble ikke utført i denne kjøringen.",
    "checked_by_daily_q3_watch": "Kontrollen håndteres av den daglige rapportkontrollen.",
    "q3_watch_not_pending": "Ingen ny rapportkontroll er påkrevd.",
    "index_discovery_incomplete": "Dokumentoversikten kunne ikke kontrolleres fullstendig.",
    "official_result_financial_fields_not_found": "Nødvendige regnskapstall ble ikke funnet i den offisielle rapporten.",
    "official_result_margin_backfill_unavailable": "Historiske margintall kunne ikke bekreftes.",
    "newer_result_documents_not_parseable": "En nyere resultatrapport ble funnet, men kunne ikke leses inn.",
    "stored_cvm_period_mismatch": "Den lagrede CVM-rapporten gjelder feil regnskapsperiode.",
    "live_cvm_result_not_parseable": "Ny resultatrapport fra CVM kunne ikke leses inn.",
    "result_documents_not_parseable": "Resultatdokumentene kunne ikke leses inn.",
    "next_quarter_not_initialized": "Neste kvartal er ennå ikke klargjort.",
}

def _public_error_detail(reason: str, error: str, fallback: str) -> str:
    if reason in _REASON_DETAILS:
        return _REASON_DETAILS[reason]
    if re.search(r"\b(?:HTTP\s*)?(?:403|401)\b", error, re.IGNORECASE):
        return "Datakilden avviste automatisk tilgang."
    if re.search(r"\b(?:HTTP\s*)?429\b", error, re.IGNORECASE):
        return "Datakilden begrenset antall forespørsler."
    if re.search(r"timeout|timed out|tidsavbrudd", error, re.IGNORECASE):
        return "Datakilden svarte ikke innen fristen."
    if re.search(r"\bHTTP\s+5\d\d\b", error, re.IGNORECASE):
        return "Datakilden hadde en midlertidig serverfeil."
    # Only fixed, known descriptions may be returned, never arbitrary upstream text.
    known = {
        "nettfeil": "Nettverksforbindelsen til datakilden feilet.",
        "Ufullstendig respons": "Datakilden leverte et ufullstendig svar.",
        "Ufullstendig respons fra Otello IR": "Otello IR leverte et ufullstendig svar.",
        "Otello IR svarte ikke": "Otello IR svarte ikke.",
    }
    return known.get(error, fallback)


def _display_status(key: str, result: dict[str, Any]) -> tuple[str, str, bool]:
    status = str(result.get("status") or "").lower()
    reason = str(result.get("reason") or "")
    error = str(result.get("error") or "")
    if status in {"ok", "success"}:
        return "OK", "Siste kontroll fullført uten feil.", False
    if status == "skipped":
        detail = _SKIPPED_DETAILS.get(
            (key, reason), _REASON_DETAILS.get(reason, "Ingen nye data ble behandlet i denne kontrollen.")
        )
        return "OK", detail, False
    if status == "not_available":
        if key == "xp_preview" and (
            reason == "xp_access_denied" or "HTTP 403" in error
        ):
            return (
                "BLOCKED",
                "XP avviste automatisk tilgang. "
                "Den offentlige rapportoversikten kan åpnes manuelt. "
                "Ingen nye XP-estimater er bekreftet; eventuelle tidligere "
                "validerte estimater beholdes.",
                True,
            )
        if key == "xp_preview" and error:
            detail = (
                "Den valgfrie kontrollen hos XP kunne ikke fullføres. " +
                _public_error_detail(reason, error, "Årsaken er ikke bekreftet.") + " Ingen nye estimater er hentet."
            )
            return "WAITING", detail, False
        known_result = _NOT_AVAILABLE_RESULTS.get((key, reason))
        if known_result is not None:
            return known_result
        return "DEGRADED", _public_error_detail(reason, error, "Datakilden var ikke tilgjengelig. Årsaken er ikke bekreftet."), True
    if status == "partial":
        return "DEGRADED", "Deler av innhentingen feilet; siste gode data beholdes.", True
    if status in {"error", "failed", "down"}:
        return "ERROR", _public_error_detail(reason, error, "Kildekontrollen feilet. Årsaken er ikke bekreftet."), True
    return "UNKNOWN", "Ingen ny fulloppdatering er registrert etter aktivering.", False


def _result_release_status(
    result: dict[str, Any],
    fact: dict[str, Any] | None,
    status: str,
    detail: str,
    uses_last_good: bool,
) -> tuple[str, str, bool]:
    """Treat an expected between-quarter parse gap as healthy when a valid result exists."""
    if (
        fact is not None
        and str(result.get("status") or "").lower() == "not_available"
        and str(result.get("reason") or "") == "result_documents_not_parseable"
    ):
        return (
            "OK",
            "Ingen ny kvartalsrapport er identifisert. Siste innleste resultatrapport beholdes frem til en nyere rapport publiseres.",
            False,
        )
    return status, detail, uses_last_good


async def _latest_facts(repository) -> dict[str, dict[str, Any]]:
    """Load the latest fact for every investor source in one D1 round trip."""
    definition_rows = [
        (source.key, fact_type, source.source_name)
        for source in _SOURCE_DEFINITIONS
        for fact_type in source.fact_types
    ]
    placeholders = ",".join("(?, ?, ?)" for _ in definition_rows)
    parameters = tuple(value for row in definition_rows for value in row)
    rows = await repository.all(
        f"""
        WITH source_definitions(source_key, fact_type, source_name) AS (
            VALUES {placeholders}
        ), ranked AS (
            SELECT d.source_key, f.fact_type, f.fact_key, f.as_of_date,
                   f.published_date, f.source_name, f.source_url, f.quality,
                   f.updated_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY d.source_key
                       ORDER BY f.updated_at DESC, f.id DESC
                   ) AS row_number
            FROM source_definitions d
            JOIN bemobi_investor_facts f ON f.fact_type = d.fact_type
             AND (d.source_name IS NULL OR f.source_name = d.source_name)
        )
        SELECT source_key, fact_type, fact_key, as_of_date, published_date,
               source_name, source_url, quality, updated_at
        FROM ranked
        WHERE row_number = 1
        """,
        parameters,
    )
    return {str(row["source_key"]): row for row in rows}


def _operational_display_status(
    source: _OperationalSourceDefinition,
    values: dict[str, Any],
) -> tuple[str, str | None]:
    raw_health_status = str(values.get("status") or "").upper()
    has_last_good = values.get("fetched_at") is not None

    if not raw_health_status and source.key == "otello_ir" and has_last_good:
        return (
            "OK",
            "Siste lagrede Otello-rapportdata er tilgjengelig; ingen aktiv kildefeil er registrert.",
        )

    health_status = raw_health_status or "UNKNOWN"
    status = "ERROR" if health_status == "DOWN" else health_status
    error = str(values.get("error_message") or "")
    detail = None
    if status == "UNKNOWN":
        detail = "Ingen kildekontroll er registrert ennå."
    elif status == "OK":
        detail = "Siste kontroll fullført uten feil."
    else:
        detail = _public_error_detail("", error, "Datakilden har et registrert avvik. Årsaken er ikke bekreftet.")
    return status, detail


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo is not None else None
    except ValueError:
        return None


def _life360_reserve_status(values: dict[str, Any], primary: dict[str, Any], *, now: datetime | None = None) -> tuple[str, str] | None:
    """Classify only an unchecked reserve with positive, recent provenance."""
    # A recorded status (including UNKNOWN, DOWN or DEGRADED) must not be hidden.
    if values.get("code") != "LIFE360_IR_LSEG" or values.get("status") or values.get("checked_at") or values.get("error_message"):
        return None
    now = now or datetime.now(UTC)
    try:
        price_date = date.fromisoformat(str(primary.get("lif_date") or ""))
    except ValueError:
        return None
    if not 0 <= (now.date() - price_date).days <= 7:
        return None
    if primary.get("lif_source") == "LIFE360_IR_LSEG":
        return ("DEGRADED", "Siste lagrede LIF-sluttkurs kommer fra reservekilden. Reservens nåværende tilgjengelighet er ikke kontrollert.")
    if str(primary.get("status") or "").upper() != "OK":
        return None
    checked = _timestamp(primary.get("checked_at"))
    if checked is None or not timedelta(0) <= now - checked <= timedelta(hours=36):
        return None
    try:
        metadata = json.loads(str(primary.get("metadata_json") or "{}"))
        result = metadata.get("result") if isinstance(metadata, dict) else None
        if not isinstance(result, dict):
            return None
        series = result.get("series")
        lif = series.get("LIF") if isinstance(series, dict) else None
    except (TypeError, ValueError):
        return None
    if (result.get("status") != "ok" or not isinstance(lif, dict)
            or lif.get("status") != "ok"):
        return None
    if (result.get("fallback_used") is not False or result.get("provider") != "Yahoo Finance"
            or primary.get("lif_source") != "YAHOO_FINANCE"):
        return None
    # A reserve document fetched after the last verified primary check may
    # signal a subsequent fallback attempt; do not declare it inactive.
    reserve_fetched = _timestamp(values.get("fetched_at"))
    if values.get("fetched_at") and (reserve_fetched is None or reserve_fetched > checked):
        return None
    return ("NOT_REQUIRED", "Reserve – ikke i bruk. Siste kildekontroll og LIF-sluttkurs er bekreftet fra Yahoo Finance. Reservens tilgjengelighet er ikke kontrollert.")


async def _operational_source_items(repository) -> list[dict[str, Any]]:
    source_codes = tuple(source.source_code for source in _OPERATIONAL_SOURCE_DEFINITIONS)
    placeholders = ",".join("?" for _ in source_codes)
    rows = await repository.all(
        f"""
        SELECT s.code, s.base_url, sh.checked_at, sh.status, sh.error_message,
               CASE WHEN s.code = 'YAHOO_FINANCE' THEN sh.metadata_json END AS metadata_json,
               sd.fetched_at, sd.published_at,
               lif.lif_source, lif.lif_date
        FROM sources s
        LEFT JOIN source_health sh ON sh.id = (
            SELECT id FROM source_health WHERE source_id = s.id
            ORDER BY checked_at DESC, id DESC LIMIT 1
        )
        LEFT JOIN source_documents sd ON sd.id = (
            SELECT id FROM source_documents WHERE source_id = s.id
            ORDER BY fetched_at DESC, id DESC LIMIT 1
        )
        LEFT JOIN (
            SELECT ps.code AS lif_source, mp.trading_date AS lif_date
            FROM market_prices mp
            JOIN instruments i ON i.id = mp.instrument_id
            JOIN sources ps ON ps.id = mp.source_id
            WHERE i.symbol = 'LIF' AND mp.currency = 'USD' AND mp.price_type = 'CLOSE'
            ORDER BY mp.trading_date DESC, mp.observed_at DESC, mp.id DESC
            LIMIT 1
        ) lif ON s.code IN ('YAHOO_FINANCE', 'LIFE360_IR_LSEG')
        WHERE s.code IN ({placeholders})
        """,
        source_codes,
    )
    values_by_code = {str(row["code"]): row for row in rows}
    items: list[dict[str, Any]] = []
    for source in _OPERATIONAL_SOURCE_DEFINITIONS:
        values = values_by_code.get(source.source_code, {})
        status, detail = _operational_display_status(source, values)
        if source.key == "life360_ir":
            reserve = _life360_reserve_status(values, values_by_code.get("YAHOO_FINANCE", {}))
            if reserve is not None:
                status, detail = reserve
        items.append({
            "key": source.key,
            "label": source.label,
            "source": source.source_label,
            "status": status,
            "checked_at": values.get("checked_at"),
            "last_good_at": values.get("fetched_at"),
            "data_date": values.get("published_at"),
            "quality": None,
            "url": values.get("base_url"),
            "uses_last_good": status in {"DEGRADED", "ERROR"} and values.get("fetched_at") is not None
            and not (source.key == "life360_ir" and not values.get("status")),
            "detail": detail,
        })
    return items


async def bemobi_source_status(repository) -> dict[str, Any]:
    health = await repository.first("""
        SELECT sh.checked_at, sh.status, sh.error_message, sh.metadata_json
        FROM source_health sh
        JOIN sources s ON s.id = sh.source_id
        WHERE s.code = 'BEMOBI_IR'
        ORDER BY sh.checked_at DESC, sh.id DESC
        LIMIT 1
    """)
    metadata: dict[str, Any] = {}
    if health is not None:
        try:
            parsed = json.loads(str(health.get("metadata_json") or "{}"))
            if isinstance(parsed, dict):
                metadata = parsed
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}

    items = await _operational_source_items(repository)
    latest_facts = await _latest_facts(repository)
    for source in _SOURCE_DEFINITIONS:
        result = _sub_result(metadata, source.key)
        status, detail, uses_last_good = _display_status(source.key, result)
        fact = latest_facts.get(source.key)
        if source.key == "result_release":
            status, detail, uses_last_good = _result_release_status(
                result,
                fact,
                status,
                detail,
                uses_last_good,
            )
        items.append({
            "key": source.key,
            "label": source.label,
            "source": (fact or {}).get("source_name") or source.source_label,
            "status": status,
            "checked_at": None if health is None else health.get("checked_at"),
            "last_good_at": None if fact is None else fact.get("updated_at"),
            "data_date": None if fact is None else (fact.get("as_of_date") or fact.get("published_date")),
            "quality": None if fact is None else fact.get("quality"),
            "url": (fact or {}).get("source_url") or (
                "https://conteudos.xpi.com.br/acoes/bmob3/relatorios/"
                if source.key == "xp_preview" else None
            ),
            "uses_last_good": uses_last_good and fact is not None,
            "detail": detail,
            **({"report_coverage": result.get("report_coverage"),
                "cvm_live_discovery": result.get("cvm_live_discovery")}
               if source.key == "result_release" and "cvm_live_discovery" in result else {}),
        })

    critical = next(item for item in items if item["key"] == "ir")
    if critical["status"] == "ERROR":
        overall = "ERROR"
    elif any(item["status"] in {"ERROR", "DEGRADED"} for item in items):
        overall = "PARTIAL"
    elif health is None or any(item["status"] == "UNKNOWN" for item in items):
        overall = "UNKNOWN"
    else:
        overall = "OK"
    return {
        "overall_status": overall,
        "checked_at": None if health is None else health.get("checked_at"),
        "workflow_status": None if health is None else health.get("status"),
        "items": items,
        "policy": "official-first-last-good-preserved",
    }
