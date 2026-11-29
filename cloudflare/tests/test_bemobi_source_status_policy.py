from __future__ import annotations

from src.bemobi_source_status import (
    _OperationalSourceDefinition,
    _display_status,
    _operational_display_status,
    _result_release_status,
)


def test_display_status_preserves_general_status_policy() -> None:
    assert _display_status("ir", {"status": "success"}) == (
        "OK",
        "Siste kontroll fullført uten feil.",
        False,
    )
    assert _display_status("ir", {"status": "partial"}) == (
        "DEGRADED",
        "Deler av innhentingen feilet; siste gode data beholdes.",
        True,
    )
    assert _display_status("ir", {"status": "failed", "error": "nettfeil"}) == (
        "ERROR",
        "Nettverksforbindelsen til datakilden feilet.",
        True,
    )
    assert _display_status("ir", {}) == (
        "UNKNOWN",
        "Ingen ny fulloppdatering er registrert etter aktivering.",
        False,
    )


def test_display_status_preserves_source_specific_exceptions() -> None:
    assert _display_status(
        "result_release",
        {"status": "skipped", "reason": "latest_result_already_ingested"},
    ) == (
        "OK",
        "Ingen ny rapport; siste offentlige rapport er allerede innlest.",
        False,
    )
    assert _display_status(
        "consensus",
        {"status": "skipped", "reason": "source_specific_public_broker_models"},
    ) == (
        "OK",
        "Kildeverifiserte meglermodeller beholdes til en nyere offentlig modell finnes.",
        False,
    )
    assert _display_status(
        "xp_preview",
        {"status": "not_available", "reason": "next_quarter_not_initialized"},
    ) == (
        "WAITING",
        "Ingen offentlig forhåndsrapport fra XP er funnet for neste kvartal.",
        False,
    )


def test_result_gap_is_healthy_when_previous_result_is_available() -> None:
    status, detail, uses_last_good = _result_release_status(
        {
            "status": "not_available",
            "reason": "result_documents_not_parseable",
        },
        {"fact_type": "RESULT", "fact_key": "2Q26"},
        "DEGRADED",
        "result documents not parseable",
        True,
    )

    assert status == "OK"
    assert "Ingen ny kvartalsrapport" in detail
    assert uses_last_good is False


def test_newer_result_parse_failure_still_warns() -> None:
    status, detail, uses_last_good = _result_release_status(
        {
            "status": "not_available",
            "reason": "newer_result_documents_not_parseable",
        },
        {"fact_type": "RESULT", "fact_key": "2Q26"},
        "DEGRADED",
        "newer result documents not parseable",
        True,
    )

    assert status == "DEGRADED"
    assert detail == "newer result documents not parseable"
    assert uses_last_good is True


def test_otello_last_good_is_ok_without_health_status() -> None:
    source = _OperationalSourceDefinition(
        "otello_ir",
        "OTELLO_IR",
        "Otello IR",
        "Rapporter og selskapsinformasjon",
    )

    status, detail = _operational_display_status(
        source,
        {"fetched_at": "2026-08-20T08:00:00Z"},
    )

    assert status == "OK"
    assert detail is not None
    assert "ingen aktiv kildefeil" in detail


def test_other_source_remains_unknown_without_health_status() -> None:
    source = _OperationalSourceDefinition(
        "norges_bank",
        "NORGES_BANK",
        "Norges Bank",
        "Valutakurser",
    )

    status, detail = _operational_display_status(
        source,
        {"fetched_at": "2026-08-20T08:00:00Z"},
    )

    assert status == "UNKNOWN"
    assert detail == "Ingen kildekontroll er registrert ennå."


def test_otello_explicit_degraded_status_is_preserved() -> None:
    source = _OperationalSourceDefinition(
        "otello_ir",
        "OTELLO_IR",
        "Otello IR",
        "Rapporter og selskapsinformasjon",
    )

    status, detail = _operational_display_status(
        source,
        {
            "status": "DEGRADED",
            "fetched_at": "2026-08-20T08:00:00Z",
            "error_message": "Ufullstendig respons",
        },
    )

    assert status == "DEGRADED"
    assert detail == "Datakilden leverte et ufullstendig svar."


def test_otello_explicit_down_status_becomes_error() -> None:
    source = _OperationalSourceDefinition(
        "otello_ir",
        "OTELLO_IR",
        "Otello IR",
        "Rapporter og selskapsinformasjon",
    )

    status, detail = _operational_display_status(
        source,
        {
            "status": "DOWN",
            "fetched_at": "2026-08-20T08:00:00Z",
            "error_message": "Otello IR svarte ikke",
        },
    )

    assert status == "ERROR"
    assert detail == "Otello IR svarte ikke."


def test_public_source_errors_never_show_unrecognized_provider_details():
    raw = "RuntimeError: secret_internal_code https://private.example"
    state, detail, fallback = _display_status("ir", {"status": "failed", "error": raw})
    assert state == "ERROR" and fallback
    assert "secret_internal_code" not in detail and "RuntimeError" not in detail
    assert _display_status("ir", {"status": "skipped", "reason": "unknown_internal_code"})[1] == "Ingen nye data ble behandlet i denne kontrollen."
    assert "innen fristen" in _display_status("ir", {"status": "not_available", "error": "TimeoutError"})[1]
    assert "nyere resultatrapport" in _display_status("result_release", {"status": "not_available", "reason": "newer_result_documents_not_parseable"})[1]
