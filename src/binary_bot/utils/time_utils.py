"""Timezone-aware time helpers. No timezone is ever hardcoded; local time comes from the OS."""

from __future__ import annotations

from datetime import UTC, datetime


def utc_from_epoch(epoch_seconds: float) -> datetime:
    """Timezone-aware UTC datetime for a (true) UTC epoch timestamp."""
    return datetime.fromtimestamp(epoch_seconds, tz=UTC)


def to_local(moment: datetime) -> datetime:
    """Convert an aware datetime to the operating system's local timezone."""
    if moment.tzinfo is None:
        raise ValueError("naive datetime is not allowed; attach a timezone first")
    return moment.astimezone()


def ensure_aware(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("naive datetime is not allowed")
    return moment


def floor_to_period(epoch_seconds: int, period_seconds: int) -> int:
    """Start of the bucket of length `period_seconds` that contains `epoch_seconds`."""
    return epoch_seconds - (epoch_seconds % period_seconds)


def iso_utc(moment: datetime) -> str:
    """Stable ISO-8601 UTC string with millisecond precision, e.g. 2026-12-07T10:00:00.123Z."""
    return (
        ensure_aware(moment)
        .astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def parse_iso_utc(text: str) -> datetime:
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return ensure_aware(parsed).astimezone(UTC)


def format_local_clock(moment: datetime, *, with_date: bool = False) -> str:
    local = to_local(moment)
    return local.strftime("%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S")
