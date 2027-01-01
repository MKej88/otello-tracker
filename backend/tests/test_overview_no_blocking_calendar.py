from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
OVERVIEW = ROOT / "frontend" / "src" / "OverviewPage.tsx"


def test_case_calendar_is_independent_of_live_nav_rendering() -> None:
    page = OVERVIEW.read_text(encoding="utf-8")

    assert 'const { data: nav, refreshFailed: navRefreshFailed } = usePollingResource<EstimatedNav>(' in page
    assert 'const { data: overviewEvents } = usePollingResource<OverviewEventsPayload>(' in page
    assert '"/api/overview/events"' in page
    assert 'import LoadingPlaceholder from "./LoadingPlaceholder";' in page
    assert "nav?.ready ? `${formatNumber(nav.nav_per_share, 2)} kr`" in page
    assert 'label="Laster estimert NAV"' in page
    assert 'const events = useMemo(() => upcomingEvents(overviewEvents, today, now), [overviewEvents, today, now]);' in page
