from __future__ import annotations

from datetime import UTC, datetime

import pytest

from binary_bot.core.clock import ServerClock, SystemClock
from binary_bot.core.enums import ClockStatus
from fixtures.clocks import ManualClock


def feed(
    sc: ServerClock,
    clock: ManualClock,
    *,
    offset_s: int,
    pc_skew_s: float = 0.0,
    latency_s: float = 0.15,
    n: int = 8,
) -> None:
    """Simulate n freshly arrived ticks; the PC clock is `pc_skew_s` ahead of true UTC."""
    for _ in range(n):
        true_utc = clock.now_utc().timestamp()
        tick_server = (
            true_utc - latency_s + offset_s
        )  # tick generated `latency_s` ago, in server time
        sc.observe_tick(tick_server, true_utc + pc_skew_s, fresh=True)
        clock.advance(1.0)


@pytest.mark.parametrize("offset_h", [0, 2, 3, -5, 5.5])
def test_offset_is_recovered_for_real_world_zones(
    offset_h: float, manual_clock: ManualClock
) -> None:
    sc = ServerClock(manual_clock)
    feed(sc, manual_clock, offset_s=int(offset_h * 3600))
    diag = sc.diagnostics()
    assert diag.server_offset_seconds == int(offset_h * 3600)
    assert diag.status is ClockStatus.VERIFIED
    assert diag.skew_ms is not None and abs(diag.skew_ms) < 300


def test_server_to_utc_conversion_is_aware_and_roundtrips(manual_clock: ManualClock) -> None:
    sc = ServerClock(manual_clock)
    assert sc.server_to_utc(1_800_000_000) is None  # unknown offset is never guessed
    feed(sc, manual_clock, offset_s=7200)
    moment = sc.server_to_utc(1_800_007_200)
    assert moment == datetime.fromtimestamp(1_800_000_000, tz=UTC)
    assert moment.tzinfo is not None
    assert sc.utc_to_server_epoch(moment) == 1_800_007_200


def test_unverified_until_enough_fresh_samples(manual_clock: ManualClock) -> None:
    sc = ServerClock(manual_clock, min_samples=5)
    feed(sc, manual_clock, offset_s=7200, n=3)
    diag = sc.diagnostics()
    assert diag.status is ClockStatus.UNVERIFIED
    assert diag.server_offset_seconds is None
    assert "cannot be verified" in diag.warnings[0]
    assert not diag.verified


def test_stale_ticks_are_ignored(manual_clock: ManualClock) -> None:
    sc = ServerClock(manual_clock)
    for _ in range(20):
        sc.observe_tick(1_700_000_000.0, manual_clock.now_utc().timestamp(), fresh=False)
    assert sc.diagnostics().status is ClockStatus.UNVERIFIED


@pytest.mark.parametrize(
    ("skew_s", "expected"),
    [
        (0.0, ClockStatus.VERIFIED),
        (1.2, ClockStatus.DRIFT_WARNING),
        (-1.5, ClockStatus.DRIFT_WARNING),
        (4.0, ClockStatus.DRIFT_EXCESSIVE),
        (-6.0, ClockStatus.DRIFT_EXCESSIVE),
    ],
)
def test_pc_clock_skew_is_detected(
    skew_s: float, expected: ClockStatus, manual_clock: ManualClock
) -> None:
    sc = ServerClock(manual_clock)
    feed(sc, manual_clock, offset_s=10800, pc_skew_s=skew_s)
    diag = sc.diagnostics()
    assert diag.status is expected
    assert diag.server_offset_seconds == 10800
    if expected is not ClockStatus.VERIFIED:
        assert diag.warnings


def test_samples_age_out_when_market_goes_quiet(manual_clock: ManualClock) -> None:
    sc = ServerClock(manual_clock, max_sample_age_seconds=60)
    feed(sc, manual_clock, offset_s=7200)
    assert sc.diagnostics().status is ClockStatus.VERIFIED
    manual_clock.advance(120)
    assert sc.diagnostics().status is ClockStatus.UNVERIFIED


def test_dst_change_is_followed_after_window_refills(manual_clock: ManualClock) -> None:
    sc = ServerClock(manual_clock, window=10)
    feed(sc, manual_clock, offset_s=7200, n=10)
    assert sc.offset_seconds == 7200
    feed(sc, manual_clock, offset_s=10800, n=10)  # broker switched GMT+2 -> GMT+3
    assert sc.offset_seconds == 10800


def test_unusual_offset_produces_warning(manual_clock: ManualClock) -> None:
    sc = ServerClock(manual_clock)
    feed(sc, manual_clock, offset_s=900 * 3)  # 45 minutes: legal 15-min grid but unusual
    assert any("Unusual server offset" in w for w in sc.diagnostics().warnings)


def test_min_samples_validation() -> None:
    with pytest.raises(ValueError):
        ServerClock(SystemClock(), min_samples=1)


def test_system_clock_is_aware_and_monotonic() -> None:
    clock = SystemClock()
    assert clock.now_utc().tzinfo is not None
    a = clock.monotonic()
    assert clock.monotonic() >= a
