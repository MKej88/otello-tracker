from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend" / "src"


def read_frontend(name: str) -> str:
    return (FRONTEND / name).read_text(encoding="utf-8")


def test_investor_navigation_is_split_into_a_small_component() -> None:
    app = read_frontend("InvestorApp.tsx")
    navigation = read_frontend("InvestorNavigation.tsx")

    assert 'import InvestorNavigation from "./InvestorNavigation"' in app
    assert 'aria-label="Hovedmeny"' in navigation
    assert "navigationGroups.map((group)" in navigation
    assert 'aria-current={item === activeView ? "page" : undefined}' in navigation


def test_navigation_only_preloads_after_intentional_hover() -> None:
    navigation = read_frontend("InvestorNavigation.tsx")

    assert "INTENT_PRELOAD_DELAY_MS = 120" in navigation
    assert "onMouseEnter={() => scheduleHoverPreload(item)}" in navigation
    assert "onMouseLeave={cancelHoverPreload}" in navigation
    assert "onFocus={() => scheduleHoverPreload(item)}" in navigation
    assert "onBlur={cancelHoverPreload}" in navigation


def test_views_support_deep_links_and_update_the_browser_title() -> None:
    app = read_frontend("InvestorApp.tsx")
    views = read_frontend("investorViews.ts")

    assert "window.location.hash = viewSlugs[view]" in app
    assert "viewFromHash(window.location.hash)" in app
    assert "document.title = `${viewTitles[activeView]} | Otello`" in app
    for slug in ("oversikt", "nav", "historikk", "tilbakekjop", "datakvalitet"):
        assert f'"{slug}"' in views


def test_skip_link_targets_focusable_main_content() -> None:
    app = read_frontend("InvestorApp.tsx")

    assert 'href="#main-content"' in app
    assert "event.preventDefault()" in app
    assert 'document.getElementById("main-content")?.focus()' in app
    assert 'id="main-content" tabIndex={-1}' in app


def test_shared_formatting_and_resource_messages_are_used() -> None:
    overview = read_frontend("OverviewPage.tsx")
    history = read_frontend("EstimatedHistoryPage.tsx")
    quality = read_frontend("DataQualityPage.tsx")

    assert 'from "./uiFormat"' in overview
    assert 'from "./uiFormat"' in history
    assert 'from "./uiFormat"' in quality
    assert 'from "./ResourceNotice"' in history
    assert 'kind="error"' in history


def test_data_quality_shows_safe_preflight_warning_messages() -> None:
    quality = read_frontend("DataQualityPage.tsx")

    assert "warnings?: Array<{ code: string; message: string }>" in quality
    assert "const preflightWarnings = nightly?.preflight?.warnings ?? []" in quality
    assert "preflightWarnings.map((warning)" in quality
    assert "{warning.message}" in quality


def test_data_quality_prioritizes_trust_and_active_deviations() -> None:
    quality = read_frontend("DataQualityPage.tsx")

    for label in (
        "DATAKVALITET NÅ",
        "AKTIVE AVVIK",
        "KRITISKE GRUNNLAGSDATA FOR NAV",
        "Dataene som faktisk driver verdsettelsen",
        "Kompakt kildeoversikt",
        "TEKNISK DIAGNOSTIKK",
        "Vis trinn i rapportinnlesingen",
    ):
        assert label in quality

    assert '"/api/bemobi/source-status"' in quality
    assert "uses_last_good" in quality
    assert "Siste gode data er beholdt" in quality
    assert "Advarsler stopper ikke oppdateringen når antall blokkeringer er 0" in quality
    assert "«Delvis» betyr at kjøringen ble fullført" in quality
    assert 'import BemobiSourceStatusPanel' not in quality


def test_data_quality_critical_inputs_cover_current_nav_drivers() -> None:
    quality = read_frontend("DataQualityPage.tsx")

    for label in (
        "Bemobi-kurs",
        "BRL/NOK",
        "OTEC-kurs",
        "Life360-kurs",
        "Bemobi-eierandel",
        "Otello rapportdata",
    ):
        assert label in quality

    assert "qualitySourceRow" in quality
    assert "Sist kontrollert" in quality
    assert "Brukes av" in quality


def test_history_chart_has_a_text_summary() -> None:
    history = read_frontend("EstimatedHistoryPage.tsx")

    chart = read_frontend("DataChart.tsx")
    assert '<DataChart label={isValue ? "Historisk NAV og aksjekurs" : "Historisk rabatt til NAV"}' in history
    assert 'role={foreground ? "group" : undefined}' in chart
    assert 'aria-hidden={foreground ? undefined : true}' in chart
    assert 'aria-label={label}' in chart
    assert 'className="chartSummary"' in history
    assert "Siste historiske observasjon" in history
    assert "OTEC-kurs" in history


def test_history_event_markers_have_accessible_controls() -> None:
    history = read_frontend("EstimatedHistoryPage.tsx")

    assert 'className="historyEventMarker" role="button" tabIndex={0}' in history
    assert 'onClick={() => onEventSelect?.(group)}' in history
    assert 'event.key === "Enter" || event.key === " "' in history
    assert 'aria-label="Velg meldingsgruppe"' in history
    assert 'aria-pressed={activeGroup?.date===group.date}' in history
    assert 'className="historyEventSelection" aria-live="polite"' in history


def test_cash_movement_explanations_are_permanently_visible_in_calculation_column() -> None:
    nav_page = read_frontend("NavPageV2.tsx")
    styles = read_frontend("investor-v2.css")

    assert "<span>Beregning</span>" in nav_page
    assert "displayFormula(item)" in nav_page
    assert 'item.formula.replace("Estimert NAV", "NAV")' in nav_page
    assert 'label: "Bemobi-utbetalinger"' in nav_page
    assert "Rest etter identifiserte kontantbevegelser" in nav_page
    assert "white-space:pre-line" in styles
    assert "accordion" not in nav_page.lower()
    assert 'title={displayFormula(item)}' not in nav_page


def test_news_page_shows_only_official_sources() -> None:
    news = read_frontend("NewsEventsPage.tsx")

    for label in (
        "Siste relevante hendelser for Otello og Bemobi",
        "NESTE DATO",
        "Vis flere",
        "Kun offisielle meldinger fra NewsWeb, CVM og Bemobis hjemmeside",
    ):
        assert label in news

    assert "MEDIAINNHENTING" not in news
    assert "mediaRefreshMetrics" not in news
    assert "feeds</span>" not in news
    assert "Automatisk oversatt" not in news
    assert '"Media"' not in news
    assert 'item.category === "JCP" ? "Renter på egenkapital"' in news
