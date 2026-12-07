from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend/src/BuybackPage.tsx"


def test_buyback_page_prioritizes_shareholder_value_creation() -> None:
    source = PAGE.read_text(encoding="utf-8")

    for label in (
        "Verdiskaping fra tilbakekjøp",
        "Netto NAV-effekt",
        "Kapital brukt",
        "Gjennomsnittlig kjøpskurs",
        "Aksjer kjøpt tilbake",
        "Effekt av færre aksjer",
        "Netto verdi skapt",
        "Programstatus",
        "Hvordan programmet faktisk gjennomføres",
    ):
        assert label in source

    for removed_label in (
        "Bemobi per 1 000 OTEC",
        "Slik leses effekten",
    ):
        assert removed_label not in source

    assert "share_count_nav_effect_per_share_nok" in source


def test_buyback_page_does_not_request_unused_bemobi_data() -> None:
    source = PAGE.read_text(encoding="utf-8")

    assert "/api/bemobi/dashboard" not in source
    assert "BemobiDashboard" not in source



def test_historical_forecast_price_warning_is_not_displayed_as_live_alert() -> None:
    """A Friday-locked price cap may be lower than today's amended mandate.

    Forecast price warnings remain model data, not live investor alerts.
    Other actionable alerts (data refresh errors and mandate expiry) stay.
    """
    source = PAGE.read_text(encoding="utf-8")

    assert "forecastWarning" not in source
    assert "warningLabel(estimate?.warning)" not in source
    assert "<strong>Kursbegrensning</strong>" not in source
    assert "{(completionWarning || failed) && (" in source
    assert "<strong>Ny oppdatering feilet.</strong>" in source
    assert "Makspris ved prognosetidspunkt" in source
    assert "Makspris" in source


def test_buyback_analysis_has_cumulative_chart_live_cap_and_nav_scenario() -> None:
    source = PAGE.read_text(encoding="utf-8")
    for token in ("BuybackProgressChart", "program_progress", "verifiedProgress", "completionTempos", "priceGate", "simulateBuyback", "navBasisMatches", "/api/market/quotes", "/api/dashboard/economic", "buybackAnalysisGrid", "Potensiell ytterligere NAV-effekt", "Estimert kapitalbehov"):
        assert token in source
    assert "buybackKpis investorBuybackKpis" not in source


def test_buyback_page_shows_program_history_even_without_active_program() -> None:
    source = PAGE.read_text(encoding="utf-8")
    assert "BuybackBacktestChart" not in source
    assert "Historisk modelltest mot faktisk" not in source
    assert "Hvor godt treffer prognosen?" not in source
    assert source.count("<BuybackForecastArchive/>") == 2
    cards = (ROOT / "frontend/src/BuybackHistoryCards.tsx").read_text(encoding="utf-8")
    assert "BuybackHistoricalValidation" not in cards
    assert source.count("<BuybackProgramHistory ") == 2
    assert "/api/dashboard/history-events" in source


def test_program_history_mobile_contains_wide_table_and_wraps_heading() -> None:
    css = (ROOT / "frontend/src/buyback-page.css").read_text(encoding="utf-8")
    cards = (ROOT / "frontend/src/BuybackHistoryCards.tsx").read_text(encoding="utf-8")
    assert ".buybackPage { grid-template-columns:minmax(0,1fr); }" in css
    assert ".buybackProgramHistory .cardHeader h3 { overflow-wrap:anywhere; }" in css
    wrapper = css.split(".buybackProgramHistory .buybackTableWrap {", 1)[1].split("}", 1)[0]
    assert "max-width:100%" in wrapper
    assert "overflow-x:auto" in wrapper
    assert "box-sizing:border-box" in wrapper
    assert 'role="region" aria-label="Historiske tilbakekjøpsprogrammer – rullbar tabell" tabIndex={0}' in cards
