"""Validate coherent annual Focus observations without loading source clients."""
from __future__ import annotations

import math

FOCUS_REQUIRED_KEYS = ("selic", "ipca", "gdp", "usd_brl")


def focus_selic_unavailable(values: dict, year: int) -> bool:
    try:
        point = values["selic"][str(year)]
        return point.get("unavailable") is True and point.get("median") is None
    except (AttributeError, KeyError, TypeError):
        return False


def valid_focus_snapshot(values: dict, year: int, ref_date: str) -> bool:
    """Require a single reference date and all medians except explicitly absent current-year Selic."""
    try:
        for key in FOCUS_REQUIRED_KEYS:
            for y in (year, year + 1):
                point = values[key][str(y)]
                if point["survey_date"] != ref_date:
                    return False
                if key == "selic" and y == year and focus_selic_unavailable(values, year):
                    continue
                median = point["median"]
                if point.get("unavailable") is True or type(median) not in (float, int) or not math.isfinite(median):
                    return False
        return True
    except (AttributeError, KeyError, TypeError, OverflowError):
        return False
