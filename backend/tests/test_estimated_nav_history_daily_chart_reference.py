from app.estimated_nav_history_cash_display import _restore_daily_chart_points


def test_reference_history_exposes_all_daily_points():
    points = [{"date": f"2026-01-{i:02d}", "nav_per_share": 20.0} for i in range(1, 21)]
    result = _restore_daily_chart_points({"ready": True, "points": points[::4], "_statistics_points": points})
    assert result["points"] == points
    assert result["point_count"] == result["chart_point_count"] == 20
