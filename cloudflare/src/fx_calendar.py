"""Exchangerate.dev interbank week and separate Brazilian banking restrictions."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

try:
    from .b3_calendar import easter_sunday
except ImportError:
    from b3_calendar import easter_sunday

NEW_YORK = ZoneInfo("America/New_York")
BRAZIL = ZoneInfo("America/Sao_Paulo")
WEEK_BOUNDARY = time(17)


def fx_week(now: datetime) -> tuple[datetime, datetime]:
    """Most recent Sunday 17:00 through Friday 17:00, New York local time."""
    local = now.astimezone(NEW_YORK)
    sunday = local.date() - timedelta(days=(local.weekday() + 1) % 7)
    opening = datetime.combine(sunday, WEEK_BOUNDARY, NEW_YORK)
    if local < opening:
        opening -= timedelta(days=7)
    return opening, opening + timedelta(days=5)


def brazilian_fx_restricted(now: datetime) -> bool:
    """Domestic banking/PTAX constraints can affect liquidity in a BRL cross."""
    local = now.astimezone(BRAZIL)
    day = local.date()
    easter = easter_sunday(day.year)
    last_working_day = date(day.year, 12, 31)
    while last_working_day.weekday() >= 5:
        last_working_day -= timedelta(days=1)
    # CMN 4.880: banking holidays, no public service on the last business
    # day of the year, and special hours on Christmas Eve/Ash Wednesday.
    return (
        (day.month, day.day) in {
            (1, 1), (4, 21), (5, 1), (9, 7), (10, 12),
            (11, 2), (11, 15), (11, 20), (12, 24), (12, 25),
        }
        or day == last_working_day
        or (day - easter).days in {-48, -47, -2, 60}
        or (day - easter).days == -46 and local.time() < time(12)
    )
