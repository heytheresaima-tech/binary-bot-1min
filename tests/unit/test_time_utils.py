from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from binary_bot.utils.time_utils import (
    ensure_aware,
    floor_to_period,
    format_local_clock,
    iso_utc,
    parse_iso_utc,
    to_local,
    utc_from_epoch,
)


def test_epoch_conversion_is_aware_utc() -> None:
    moment = utc_from_epoch(0)
    assert moment == datetime(1970, 1, 1, tzinfo=UTC)


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValueError):
        to_local(datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        ensure_aware(datetime(2026, 1, 1))


def test_floor_to_period_aligns_to_bucket_start() -> None:
    assert floor_to_period(1_800_000_119, 60) == 1_800_000_060
    assert floor_to_period(1_800_000_000, 300) % 300 == 0
    assert floor_to_period(1_800_000_000 + 299, 300) == floor_to_period(1_800_000_000, 300)


def test_iso_roundtrip_and_offset_normalisation() -> None:
    plus3 = datetime(2026, 12, 7, 13, 0, 0, 123000, tzinfo=timezone(timedelta(hours=3)))
    text = iso_utc(plus3)
    assert text == "2026-12-07T10:00:00.123Z"
    assert parse_iso_utc(text) == plus3


def test_local_formatting_uses_system_zone() -> None:
    moment = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    assert format_local_clock(moment) == moment.astimezone().strftime("%H:%M:%S")
