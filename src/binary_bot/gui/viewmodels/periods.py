"""Look-back periods offered by the History and Analytics filters.

Combo-box user data goes through ``QVariant``, which round-trips plain numbers and strings reliably
but not arbitrary objects (a ``StrEnum`` comes back as ``str``), so periods are stored as whole hours.
"""

from __future__ import annotations

from datetime import timedelta

HOURS_PER_DAY = 24


def hours_of_days(days: int) -> int:
    return days * HOURS_PER_DAY


def span_from_data(data: object) -> timedelta | None:
    """The look-back span for a combo-box ``currentData()`` (``None`` means all time)."""
    if data is None:
        return None
    if not isinstance(data, int):
        raise TypeError(f"period data must be a whole number of hours, got {data!r}")
    return timedelta(hours=data)
