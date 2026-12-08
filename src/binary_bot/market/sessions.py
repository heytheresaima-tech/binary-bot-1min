"""Coarse FX weekly-session knowledge, used only to *explain* a silent feed.

The retail FX week opens on Sunday evening and closes on Friday evening (New York 17:00, i.e. 21:00 or
22:00 UTC depending on US daylight saving). The window below is deliberately a superset of both
variants. It never overrides live data: it is only consulted when ticks have already stopped, to tell
"market closed for the weekend" from "feed interrupted".
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

_FRIDAY, _SATURDAY, _SUNDAY = 4, 5, 6
CLOSE_FRIDAY_UTC = time(21, 0)
OPEN_SUNDAY_UTC = time(22, 0)


def is_weekly_closure(moment: datetime) -> bool:
    """True inside the (superset) weekly FX closure window, evaluated in UTC."""
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    utc = moment.astimezone(UTC)
    wd, t = utc.weekday(), utc.time()
    if wd == _SATURDAY:
        return True
    if wd == _FRIDAY:
        return t >= CLOSE_FRIDAY_UTC
    if wd == _SUNDAY:
        return t < OPEN_SUNDAY_UTC
    return False


def next_weekly_open(moment: datetime) -> datetime:
    """The next Sunday 22:00 UTC at or after `moment` (an upper bound for the reopening time)."""
    if moment.tzinfo is None:
        raise ValueError("moment must be timezone-aware")
    utc = moment.astimezone(UTC)
    days_ahead = (_SUNDAY - utc.weekday()) % 7
    candidate = datetime.combine(
        utc.date() + timedelta(days=days_ahead), OPEN_SUNDAY_UTC, tzinfo=UTC
    )
    if candidate < utc:
        candidate += timedelta(days=7)
    return candidate
