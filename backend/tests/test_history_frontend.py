from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend" / "src" / "EstimatedHistoryPage.tsx"
STYLES = ROOT / "frontend" / "src" / "history-context.css"
MAIN = ROOT / "frontend" / "src" / "main.tsx"


def test_history_preserves_context_and_adds_separate_value_chart() -> None:
    page = PAGE.read_text(encoding="utf-8")
    styles = STYLES.read_text(encoding="utf-8")
    main = MAIN.read_text(encoding="utf-8")

    for token in (
        "historyPercentileBand",
        "historyMedianLine",
        "historyChartTooltip",
        "Avvik fra median",
        "percentileAssessment(stats?.current_percentile, period.label)",
        "historyPercentileAssessment",
        "Live ·",
        "Siste historiske observasjon",
        "onPointerMove={handlePointerMove}",
    ):
        assert token in page

    for token in (
        ".historyPercentileBand",
        ".historyMedianLine",
        ".historyChartTooltip",
    ):
        assert token in styles

    assert '<span className="label">Gjennomsnitt</span>' not in page
    assert "hovered.nav_per_share" in page
    assert "estimatedNavLine" in page
    assert 'mode="value"' in page
    assert 'mode="discount"' in page
    assert "historyTime" in page
    assert "closestHistoryIndex" in page
    assert "historySegments" in page
    assert "/api/dashboard/nav-periods" in page
    assert "historicalScenario" in page
    assert "Siste historiske persentil" in page
    assert 'import "./history-context.css"' in main
