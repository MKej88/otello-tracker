from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
NAV_PAGE = ROOT / "frontend" / "src" / "NavPageV2.tsx"


def test_nav_headline_prefers_live_economic_nav_over_materialized_period() -> None:
    page = NAV_PAGE.read_text(encoding="utf-8")

    assert """const { data: live } = usePollingResource<EstimatedNav>(
    "/api/dashboard/economic",
    REFRESH_MS,
    true,
  );""" in page
    # All headline metrics must come from the same snapshot. A missing live
    # discount or share count must not silently mix in historical inputs.
    assert "const headlineLive = live?.ready === true && live.nav_per_share != null && Number.isFinite(live.nav_per_share);" in page
    assert "const displayedNavPerShare = headlineLive ? live.nav_per_share : current?.nav_per_share;" in page
    assert "const displayedSharesOutstanding = headlineLive ? live.shares_outstanding : current?.shares_outstanding;" in page
    assert "const displayedDiscountPct = headlineLive ? live.discount_pct : current?.discount_pct;" in page
    assert "navValuation(displayedNavPerShare, displayedDiscountPct, annualStats?.median_discount_pct)" in page

    assert 'const displayedNavPerShare = current?.nav_per_share ??' not in page
    assert 'const displayedSharesOutstanding = current?.shares_outstanding ??' not in page
    assert 'const displayedDiscountPct = current?.discount_pct ??' not in page


def test_nav_headline_keeps_buyback_cap_and_uses_observed_price_range() -> None:
    page = NAV_PAGE.read_text(encoding="utf-8")
    css = (NAV_PAGE.parent / "nav-visuals.css").read_text(encoding="utf-8")

    assert 'className="estimatedHero navHeadline card"' in page
    assert 'className="navHeadlinePrimary"' in page
    assert 'className="navHeadlineMetrics"' in page
    assert 'className="navHeadlineFooter"' in page
    assert 'const headlineCap = buyback?.program?.max_price_nok;' in page
    assert 'headlineCap == null ? "Ikke tilgjengelig"' in page
    assert '{ key: "cap", label: "Tilbakekjøpsgrense", amount: headlineCap }' in page
    assert 'const comparisonScale = navPriceScale(comparisonValues);' in page
    assert 'comparisonScale.ticks.map' in page
    assert 'positionOnScale(point.amount)' in page
    assert '<strong className="numeric">{value(point.amount)} kr</strong>' in page
    assert 'navHeadlineTick' in css
    assert 'grid-template-columns:repeat(3,minmax(0,1fr))' in css
    assert 'grid-template-columns:repeat(2,minmax(0,1fr))' in css
