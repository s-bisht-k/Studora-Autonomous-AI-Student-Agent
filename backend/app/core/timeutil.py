"""School-timezone helpers. "Today" is always today in SCHOOL_TZ (E1)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo


def school_now(tz_name: str) -> datetime:
    return datetime.now(UTC).astimezone(ZoneInfo(tz_name))


def school_today(tz_name: str) -> date:
    return school_now(tz_name).date()


def month_range(day: date) -> tuple[date, date]:
    """First and last day of the month containing ``day``."""
    first = day.replace(day=1)
    nxt = (first + timedelta(days=32)).replace(day=1)
    return first, nxt - timedelta(days=1)


def local_date(moment: datetime, tz_name: str) -> date:
    return moment.astimezone(ZoneInfo(tz_name)).date()


def fmt_ddmmyyyy(day: date) -> str:
    return day.strftime("%d/%m/%Y")
