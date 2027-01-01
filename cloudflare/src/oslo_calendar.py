from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def _easter_sunday(year: int) -> date:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    weekday_offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * weekday_offset) // 451
    month = (h + weekday_offset - 7 * m + 114) // 31
    day = ((h + weekday_offset - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def oslo_bors_closed_days(year: int) -> set[date]:
    easter = _easter_sunday(year)
    return {
        date(year, 1, 1),
        easter - timedelta(days=3),
        easter - timedelta(days=2),
        easter + timedelta(days=1),
        date(year, 5, 1),
        date(year, 5, 17),
        easter + timedelta(days=39),
        easter + timedelta(days=50),
        date(year, 12, 24),
        date(year, 12, 25),
        date(year, 12, 26),
        date(year, 12, 31),
    }


def is_oslo_bors_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in oslo_bors_closed_days(day.year)


def oslo_bors_trading_days(start: date, end: date) -> list[date]:
    if end < start:
        return []
    return [
        start + timedelta(days=offset)
        for offset in range((end - start).days + 1)
        if is_oslo_bors_trading_day(start + timedelta(days=offset))
    ]


def is_oslo_shortened_day(day: date) -> bool:
    return day == _easter_sunday(day.year) - timedelta(days=4)


def closing_auction(day: date) -> datetime:
    return datetime.combine(
        day,
        time(13, 5) if is_oslo_shortened_day(day) else time(16, 25),
        ZoneInfo("Europe/Oslo"),
    )


def oslo_equity_session(day: date) -> tuple[datetime, datetime]:
    """OTEC from opening uncrossing through Trading at Last (Euronext cash)."""
    auction = closing_auction(day)
    return auction.replace(hour=9, minute=0), auction + timedelta(minutes=5)


def next_oslo_open_after(close: datetime) -> datetime:
    """First regular Oslo opening after a close (weekends/holidays/DST aware)."""
    tz = ZoneInfo("Europe/Oslo")
    day = close.astimezone(tz).date() + timedelta(days=1)
    for _ in range(20):
        if is_oslo_bors_trading_day(day):
            return oslo_equity_session(day)[0]
        day += timedelta(days=1)
    raise ValueError("No next Oslo trading day")
