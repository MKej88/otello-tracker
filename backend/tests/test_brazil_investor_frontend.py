from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend/src/BrazilPage.tsx"


def test_brazil_page_prioritizes_investor_impact_over_macro_terminal_detail() -> None:
    source = PAGE.read_text(encoding="utf-8")

    for text in (
        "Tre kanaler betyr mest for Otello",
        "RENTER",
        "BRL / NOK",
        "AKTIVITET",
        "PROGNOSEREVISJONER",
        "SISTE VIKTIGE MAKROTALL",
        "NESTE VIKTIGE HENDELSER",
        "MARKEDSFORVENTNINGER",
        "ALLE INDIKATORER",
        "FULL MAKROKALENDER",
        "KILDER OG METODE",
    ):
        assert text in source

    assert "summary?.headline" in source
    assert "summary?.tone" in source
    assert '"/api/brazil/dashboard"' in source
    assert '"/api/dashboard/economic"' in source
    assert "brlNavImpact10" in source
    assert "bemobiPerShare * 0.10" in source
    assert "Investing.com brukes bare som sekundær kilde" in source


def test_brazil_page_shows_current_and_next_year_rate_path_and_focus_changes() -> None:
    source = PAGE.read_text(encoding="utf-8")

    assert "current_year_estimate" in source
    assert "next_year_estimate" in source
    assert "expected_change_to_current_year_bp" in source
    assert "expected_change_to_next_year_bp" in source
    assert "innen årsslutt" in source
    assert "til utgangen av {nextYear}" in source
    assert "points_by_year" in source
    assert "[currentYear,nextYear].map" in source
    assert "setSelectedYear(value)" in source
    assert "focusSeries(data,year,item.key)" in source


def test_brazil_page_keeps_technical_source_errors_out_of_primary_view() -> None:
    source = PAGE.read_text(encoding="utf-8")

    assert "Investing.com-hentingen feilet" not in source
    assert "NO_FORECAST_PUBLISHED" not in source
    assert "SOURCE_ERROR" not in source
    assert "Ingen AI-score" not in source
    assert "AI-score" in source


def test_brazil_page_shows_one_revision_table_with_previous_levels() -> None:
    source = PAGE.read_text(encoding="utf-8")
    assert "Utvikling i prognosene for {year}" in source
    assert "Endringene gjelder prognosene, ikke utviklingen fra dagens nivå" in source
    assert "medianen av markedsaktørenes prognoser, ikke sentralbankens egne forventninger" in source
    assert "BRL/NOK · faktisk endring siste måned" in source
    assert "Ikke en Focus-prognose" in source
    assert "Fra {number(revision.previous)} {item.unit}" in source
    assert "focusComparison(series,days)" in source
    assert "deltaLabel(revision.delta,item.key)" in source
    assert "deltaTone(revision.delta,item.key)" in source
    assert source.count('className="brazilTable brazilRevisionTable"') == 1
    for removed in ("brazilChangeCard", "brazilChangeTable", "FocusChangeCell", "HVA HAR ENDRET SEG?"):
        assert removed not in source


def test_brazil_history_and_compact_layout_reuse_existing_sources() -> None:
    source = PAGE.read_text(encoding="utf-8")
    style = (PAGE.parent / "brazil-page.css").read_text(encoding="utf-8")
    assert "FocusHistoryPanel" in source
    assert "previous_survey_date" in source
    assert "Historikken dekker ikke hele valgt periode." in source
    assert "[7,30,90]" in source
    assert "INFLASJON (IPCA)" in source
    assert "metrics.ipca_12m?.series" in source
    assert "metrics.selic?.series" in source
    assert "metrics.brl_nok?.series" in source
    assert "metrics.ibc_br?.series" in source
    assert "repeat(2,minmax(0,1fr))" in style
    assert "max-width: 760px" in style


def test_focus_is_prioritized_and_parliament_section_removed() -> None:
    source = PAGE.read_text(encoding="utf-8")
    style = (PAGE.parent / "brazil-page.css").read_text(encoding="utf-8")
    driver = source.index('<section className="brazilDriverGrid">')
    focus = source.index("<FocusHistoryPanel data={data}")
    market = source.index("<BrazilMarketCard />")
    fiscal = source.index("<BrazilFiscalCard />")
    yield_card = source.index("<BrazilTreasuryYieldCard />")
    assert driver < focus < market < fiscal < yield_card
    assert source.count("<FocusHistoryPanel data={data}") == 1
    for removed in ("BrazilParliamentCard", "LOVBEHANDLING", "Parlamentariske hendelser", "/api/brazil/parliament"):
        assert removed not in source
    assert ".brazilParliament" not in style
