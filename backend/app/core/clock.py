"""Clock. "Today" is a per-organisation question, not a UTC one.

A customer in Kolkata applying at 00:30 IST must not be told their leave starts in the
past, and a customer in Los Angeles on the same deployment must not be told their leave
starts tomorrow. So the timezone is always passed in - it comes from the organisation row -
and the no-argument form exists only for platform-level work with no tenant in context.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.logging import log

UTC_TZ = ZoneInfo("UTC")


def _zone(tz: str | None) -> ZoneInfo:
    if not tz:
        return UTC_TZ
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        # A bad timezone must not take leave submission down; UTC is a safe fallback and
        # the misconfiguration is worth a log line rather than a 500.
        log.warning("unknown_timezone_falling_back_to_utc", timezone=tz)
        return UTC_TZ


def now(tz: str | None = None) -> datetime:
    return datetime.now(_zone(tz))


def today(tz: str | None = None) -> date:
    return now(tz).date()


def is_valid_timezone(tz: str) -> bool:
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True
