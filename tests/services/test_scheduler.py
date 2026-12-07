"""The candle-boundary state machine, driven deterministically with a manual clock (no sleeping)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from binary_bot.services.scheduler import CycleScheduler, next_boundary
from fixtures.clocks import ManualClock

T = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)  # a whole minute


class FakeMonitor:
    def __init__(
        self, symbol: str, *, ready: bool = True, appears_after: float | None = 0.4
    ) -> None:
        self._symbol = symbol
        self.ready = ready
        self.appears_after = (
            appears_after  # seconds after the boundary at which MT5 shows the candle
        )
        self.boundary: datetime | None = None
        self.clock: ManualClock | None = None
        self.calls: list[str] = []
        self.analyses: list[tuple[datetime, datetime]] = []
        self.missed: list[datetime] = []
        self.dropped = 0
        self.fail_on: set[str] = set()
        self.found = False

    @property
    def symbol(self) -> str:
        return self._symbol

    def is_ready(self) -> bool:
        return self.ready

    def _maybe_fail(self, what: str) -> None:
        if what in self.fail_on:
            raise RuntimeError(f"{self._symbol} {what} exploded")

    def poll_tick(self) -> None:
        self.calls.append("tick")
        self._maybe_fail("tick")

    def prepare(self) -> None:
        self.calls.append("prepare")
        self._maybe_fail("prepare")

    def probe_new_candle(self) -> bool:
        self.calls.append("probe")
        self._maybe_fail("probe")
        assert self.clock is not None and self.boundary is not None
        if self.appears_after is None:
            return False
        return (self.clock.now_utc() - self.boundary).total_seconds() >= self.appears_after

    def note_missed_candle(self, boundary_utc: datetime) -> None:
        self.missed.append(boundary_utc)
        self._maybe_fail("missed")

    def note_dropped(self) -> None:
        self.dropped += 1

    def run_analysis(self, boundary_utc: datetime, detected_utc: datetime) -> object:
        self.analyses.append((boundary_utc, detected_utc))
        return None


class Harness:
    def __init__(
        self, *monitors: FakeMonitor, accept: bool = True, start: datetime = T, **kw: float
    ) -> None:
        self.clock = ManualClock(start)
        self.monitors = list(monitors)
        self.queued: list[tuple[str, object]] = []
        self.accept = accept
        self.failures: list[tuple[str, str]] = []
        self.sched = CycleScheduler(
            self.monitors,
            self._dispatch,
            self.clock,
            on_failure=lambda sym, action, exc: self.failures.append((sym, action)),
            **kw,
        )
        for m in self.monitors:
            m.clock = self.clock
            m.boundary = self.sched.boundary

    def _dispatch(self, symbol: str, job) -> bool:  # type: ignore[no-untyped-def]
        if not self.accept:
            return False
        self.queued.append((symbol, job))
        job()  # run inline: the worker pool is tested separately
        return True

    def at(self, offset_s: float) -> float:
        """Move the clock to boundary + offset_s and step once."""
        self.clock.set(self.sched.boundary + timedelta(seconds=offset_s))
        return self.sched.step()

    def retarget(self) -> None:
        for m in self.monitors:
            m.boundary = self.sched.boundary


def test_next_boundary_is_strictly_after_now() -> None:
    assert next_boundary(T) == T + timedelta(minutes=1)
    assert next_boundary(T + timedelta(seconds=59.999)) == T + timedelta(minutes=1)
    assert next_boundary(T + timedelta(minutes=1)) == T + timedelta(minutes=2)
    assert next_boundary(T - timedelta(microseconds=1)) == T


def test_the_first_boundary_is_the_next_whole_minute() -> None:
    h = Harness(FakeMonitor("EURUSD"), start=T + timedelta(seconds=17.5))
    assert h.sched.boundary == T + timedelta(minutes=1)


def test_far_from_the_boundary_only_ticks_are_polled_and_the_sleep_is_bounded() -> None:
    mon = FakeMonitor("EURUSD")
    h = Harness(mon, tick_interval_s=1.0)
    h.clock.set(T + timedelta(seconds=2))
    delay = h.sched.step()
    assert mon.calls == ["tick"] and 0.05 <= delay <= 1.0
    assert h.sched.cycles_completed == 0


def test_features_are_prepared_once_inside_the_lead_window_before_the_boundary() -> None:
    mon = FakeMonitor("EURUSD")
    h = Harness(mon, prepare_lead_s=5.0)
    h.clock.set(h.sched.boundary - timedelta(seconds=6))
    h.sched.step()
    assert "prepare" not in mon.calls
    for lead in (4.9, 3.0, 1.0, 0.3):
        h.clock.set(h.sched.boundary - timedelta(seconds=lead))
        delay = h.sched.step()
        assert delay <= lead + 1e-9
    assert mon.calls.count("prepare") == 1  # warmed once, ahead of the boundary
    assert "probe" not in mon.calls  # nothing is probed before the boundary


def test_a_new_candle_is_probed_then_dispatched_exactly_once_with_its_timing() -> None:
    mon = FakeMonitor("EURUSD", appears_after=0.45)
    h = Harness(mon, boundary_poll_s=0.2)
    boundary = h.sched.boundary
    delay = h.at(0.0)  # boundary reached, candle not there yet
    assert mon.calls[-1] == "probe" and mon.analyses == [] and delay == 0.2
    h.at(0.2)
    assert mon.analyses == []
    h.at(0.6)  # candle visible now
    assert mon.analyses == [(boundary, boundary + timedelta(seconds=0.6))]
    assert h.sched.candles_dispatched == 1
    assert h.sched.cycles_completed == 1 and h.sched.boundary == boundary + timedelta(minutes=1)
    assert mon.calls.count("probe") == 3  # stops probing once handled


def test_probing_is_fast_for_a_while_and_then_backs_off_to_the_tick_interval() -> None:
    mon = FakeMonitor("EURUSD", appears_after=None)
    h = Harness(mon, boundary_poll_s=0.2, tick_interval_s=1.0)
    assert h.at(1.0) == 0.2
    assert h.at(9.9) == 0.2
    assert h.at(15.0) == 1.0


def test_an_instrument_without_a_new_candle_is_reported_missed_never_analysed() -> None:
    quiet = FakeMonitor("USDCHF", appears_after=None)
    busy = FakeMonitor("EURUSD", appears_after=0.3)
    h = Harness(quiet, busy)
    boundary = h.sched.boundary
    h.at(0.5)
    assert len(busy.analyses) == 1 and quiet.analyses == []
    assert h.sched.cycles_completed == 0  # still waiting for the quiet one
    h.at(30.0)
    assert h.sched.cycles_completed == 0
    h.at(55.0)  # next minute's lead window opens: the cycle is closed
    assert quiet.missed == [boundary] and quiet.analyses == [] and busy.missed == []
    assert h.sched.candles_missed == 1 and h.sched.cycles_completed == 1
    assert h.sched.boundary == boundary + timedelta(minutes=1)


def test_the_next_cycle_prepares_and_detects_again() -> None:
    mon = FakeMonitor("EURUSD", appears_after=0.3)
    h = Harness(mon)
    h.at(0.5)
    first = h.sched.boundary
    h.retarget()
    h.clock.set(first - timedelta(seconds=3))
    h.sched.step()
    assert mon.calls.count("prepare") == 1
    h.at(0.4)
    assert len(mon.analyses) == 2 and mon.analyses[1][0] == first
    assert h.sched.cycles_completed == 2


def test_instruments_are_isolated_from_each_other_failures() -> None:
    broken, healthy = FakeMonitor("GBPUSD"), FakeMonitor("EURUSD")
    broken.fail_on = {"tick", "prepare", "probe"}
    h = Harness(broken, healthy)
    h.clock.set(h.sched.boundary - timedelta(seconds=2))
    h.sched.step()  # tick + prepare fail for one, not the other
    assert healthy.calls == ["tick", "prepare"]
    h.at(0.5)
    assert len(healthy.analyses) == 1 and broken.analyses == []
    assert {a for _, a in h.failures} == {"tick", "prepare", "probe"}
    assert all(sym == "GBPUSD" for sym, _ in h.failures)
    h.at(56.0)  # broken one never answered: reported missed, healthy one unaffected
    assert broken.missed and not healthy.missed


def test_a_failure_while_reporting_a_missed_candle_is_contained() -> None:
    quiet = FakeMonitor("USDJPY", appears_after=None)
    quiet.fail_on = {"missed"}
    h = Harness(quiet)
    h.at(56.0)
    assert h.sched.cycles_completed == 1 and ("USDJPY", "missed") in h.failures


def test_a_full_queue_drops_the_analysis_and_says_so() -> None:
    mon = FakeMonitor("EURUSD", appears_after=0.1)
    h = Harness(mon, accept=False)
    h.at(0.5)
    assert mon.dropped == 1 and mon.analyses == [] and h.sched.candles_dispatched == 0
    assert h.sched.cycles_completed == 1  # the cycle still completes; no retry on stale data


def test_instruments_that_are_not_ready_are_left_alone() -> None:
    idle, live = FakeMonitor("AUDUSD", ready=False), FakeMonitor("EURUSD")
    h = Harness(idle, live)
    h.clock.set(h.sched.boundary - timedelta(seconds=2))
    h.sched.step()
    h.at(0.5)
    assert idle.calls == [] and idle.analyses == [] and idle.missed == []
    assert len(live.analyses) == 1


def test_an_instrument_that_becomes_unready_mid_cycle_is_dropped_from_it() -> None:
    mon = FakeMonitor("EURUSD", appears_after=None)
    h = Harness(mon)
    h.at(0.5)
    mon.ready = False
    h.at(1.0)
    assert h.sched.cycles_completed == 1 and mon.missed == []


def test_with_no_ready_instrument_the_cycle_closes_without_busy_looping() -> None:
    h = Harness(FakeMonitor("EURUSD", ready=False))
    delay = h.at(0.1)
    assert h.sched.cycles_completed == 1 and delay >= 0.05


def test_after_a_long_stall_the_scheduler_skips_ahead_instead_of_replaying_minutes() -> None:
    mon = FakeMonitor("EURUSD", appears_after=None)
    h = Harness(mon)
    h.at(0.1)
    stall_to = h.sched.boundary + timedelta(minutes=7, seconds=12)  # laptop slept
    h.clock.set(stall_to)
    h.sched.step()  # detection window of an old boundary: closes it
    assert h.sched.boundary == next_boundary(stall_to)
    assert h.sched.boundary > stall_to


def test_constructor_validates_its_timing_parameters() -> None:
    clock = ManualClock(T)
    with pytest.raises(ValueError, match="boundary_poll_s"):
        CycleScheduler([], lambda s, j: True, clock, tick_interval_s=0.2, boundary_poll_s=0.5)
    with pytest.raises(ValueError, match="boundary_poll_s"):
        CycleScheduler([], lambda s, j: True, clock, boundary_poll_s=0)
    with pytest.raises(ValueError, match="prepare_lead_s"):
        CycleScheduler([], lambda s, j: True, clock, prepare_lead_s=45)
