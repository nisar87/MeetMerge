"""Formatting of times, durations, dates and sizes for the UI. No Qt. OWNER: D."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from .texts import t


def clock(ms: int) -> str:
    """Recorded time as HH:MM:SS (timer, transcript rows, player)."""
    s = max(0, int(ms)) // 1000
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def duration_short(ms: int) -> str:
    """'45 s', '52 min', '1 h 12 min' (UI-SPEC 3.3)."""
    s = max(0, int(ms)) // 1000
    if s < 60:
        return t("DUR_S", n=s)
    m = s // 60
    if m < 60:
        return t("DUR_MIN", n=m)
    return t("DUR_H_MIN", h=m // 60, m=m % 60)


def duration_words(seconds: float) -> str:
    """'40 seconds', '1 minute', '2 minutes', '3 hours' for sentences."""
    s = int(round(seconds))
    if s < 60:
        return t("DUR_WORD_SECOND", n=s)
    if s < 3600:
        return t("DUR_WORD_MINUTE", n=max(1, round(s / 60)))
    return t("DUR_WORD_HOUR", n=max(1, round(s / 3600)))


def parse_utc(iso: str) -> datetime:
    """'2026-12-25T07:30:12Z' -> aware local datetime. A bad value gives 1 Jan 2000 instead of an exception."""
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=UTC)
        return d.astimezone()
    except (ValueError, AttributeError):
        return datetime(2000, 1, 1).astimezone()


def hm(d: datetime) -> str:
    return d.strftime("%H:%M")


def day_month(d: datetime | date) -> str:
    return f"{d.day} {d.strftime('%b')}"


def date_long(d: datetime | date) -> str:
    return f"{d.day} {d.strftime('%b %Y')}"


def datetime_long(d: datetime) -> str:
    """'Fri 25 Dec 2026, 14:30'"""
    return f"{d.strftime('%a')} {date_long(d)}, {hm(d)}"


def datetime_short(d: datetime) -> str:
    """'25 Dec, 15:40'"""
    return f"{day_month(d)}, {hm(d)}"


def default_title(local: datetime) -> str:
    """LIB_DEFAULT_TITLE: 'Meeting, 25 Dec 2026, 14:30'."""
    return t("LIB_DEFAULT_TITLE", date=date_long(local), time=hm(local))


def group_heading(d: datetime, today: date | None = None) -> str:
    """List group: Today, Yesterday, This week, then 'November 2026'."""
    today = today or datetime.now().astimezone().date()
    day = d.date()
    if day == today:
        return t("LIB_GROUP_TODAY")
    if day == today - timedelta(days=1):
        return t("LIB_GROUP_YESTERDAY")
    if today - timedelta(days=today.weekday()) <= day <= today:
        return t("LIB_GROUP_WEEK")
    return d.strftime("%B %Y")


def row_time(d: datetime, today: date | None = None) -> str:
    """Time for Today and Yesterday, the date for older rows."""
    today = today or datetime.now().astimezone().date()
    if d.date() >= today - timedelta(days=1):
        return hm(d)
    return day_month(d) if d.year == today.year else date_long(d)


def size(n: float) -> str:
    """'480 MB', '12.4 GB'."""
    n = float(max(0, n))
    for unit, div in (("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if n >= div:
            v = n / div
            return f"{v:.1f} {unit}" if v < 100 and unit == "GB" else f"{v:.0f} {unit}"
    return f"{n:.0f} B"


def pages(chars: int) -> int:
    """Rough number of printed pages of a text (about 3,000 characters each)."""
    return max(1, round(chars / 3000))
