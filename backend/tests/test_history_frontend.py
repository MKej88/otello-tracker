from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "src" / "EstimatedHistoryPage.tsx"
STYLES = ROOT / "frontend" / "src" / "history-context.css"
MAIN = ROOT / "frontend" / "src" / "main.tsx"
CHART = ROOT / "frontend" / "src" / "DataChart.tsx"
CHART_STYLES = ROOT / "frontend" / "src" / "chart.css"


def test_history_preserves_context_and_adds_separate_value_chart() -> None:
    page = PAGE.read_text(encoding="utf-8")
    main = MAIN.read_text(encoding="utf-8")

    for token in (
        "band={band}",
        "stats.median_discount_pct",
        "extraValues={x =>",
        "Avvik fra median",
        "percentileAssessment(stats?.current_percentile, period.label)",
        "historyPercentileAssessment",
        "Live ·",
        "Siste historiske observasjon",
        "observations.get(x)",
    ):
        assert token in page

    assert '<span className="label">Gjennomsnitt</span>' not in page
    assert "p?.nav_per_share" in page
    assert 'label: "NAV per aksje"' in page
    assert 'mode="value"' in page
    assert 'mode="discount"' in page
    assert "historyTime" in page
    assert "historySegments" in page
    assert "/api/dashboard/nav-periods" in page
    assert "historicalScenario" in page
    assert "Siste historiske persentil" in page
    assert 'import "./history-context.css"' in main


def test_history_dashboard_groups_analysis_cards_in_responsive_rows() -> None:
    page = PAGE.read_text(encoding="utf-8")
    styles = STYLES.read_text(encoding="utf-8")
    charts = page.index('className="historyAnalysisGrid historyChartGrid"')
    values = page.index('mode="value"', charts)
    discount = page.index('mode="discount"', values)
    tables = page.index('className="historyAnalysisGrid historyTableGrid"', discount)
    comparison = page.index("<PeriodComparison ", tables)
    scenarios = page.index("<HistoricalScenarios ", comparison)
    details = page.index('className="historyDetailGrid"', scenarios)
    assert charts < values < discount < tables < comparison < scenarios < details
    assert page.count("<PeriodComparison ") == 1
    assert "repeat(auto-fit,minmax(min(100%,520px),1fr))" in styles
    assert "justify-self:center" not in styles
    assert "max-width:1000px" not in styles
    assert "@container (max-width: 440px)" in CHART_STYLES.read_text(encoding="utf-8")


def test_history_overlays_use_daily_lookback_and_optional_official_news() -> None:
    page = PAGE.read_text(encoding="utf-8")
    styles = STYLES.read_text(encoding="utf-8")
    for token in ("rollingHistoryBasis", "rollingDiscountMedian", "median90=", "median365=", "keyHistoryEvents", "groupHistoryEvents", "/api/dashboard/history-events", "Vis programstart/-slutt og Bemobi-rapporter", "publiseringsdato"):
        assert token in page
    for token in (".historyRolling90", ".historyRolling365", ".historyEventMarker", ".historyChartControls"):
        assert token in styles


def test_history_tooltip_uses_available_space_and_does_not_capture_pointer() -> None:
    page = PAGE.read_text(encoding="utf-8")
    chart = CHART.read_text(encoding="utf-8")
    styles = CHART_STYLES.read_text(encoding="utf-8")
    assert "<DataChart" in page
    assert 'data-side={cursor > width / 2 ? "left" : "right"}' in chart
    assert "tooltipBelow = narrow && selectedY < (top + bottom) / 2" in chart
    assert ".dataChartTooltip[data-side=" in styles
    assert "pointer-events: none;" in styles.split(".dataChartTooltip {", 1)[1].split("}", 1)[0]
