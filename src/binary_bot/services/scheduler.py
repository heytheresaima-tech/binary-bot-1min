"""Candle-boundary scheduler.

A new M1 candle starts on every whole UTC minute (broker server offsets are multiples of 15 minutes, so
server and UTC minutes coincide). The scheduler is a small state machine driven by ``step()``, which
returns how long the caller may sleep until the next call - the same pattern as the MT5 connection
supervisor - so tests can drive it deterministically with a manual clock.

Per minute it does exactly this:

1. until the boundary - ``prepare_lead``  : poll ticks only;
2. in the lead window                    : ``prepare()`` every instrument once (warms the higher-timeframe
                                            feature cache, so only the M1 stack remains to be computed);
3. from the boundary on                  : probe each instrument until MT5 shows a NEW candle, then hand
                                            the analysis to the worker pool;
4. when everyone was handled, or the next lead window opens: close the cycle. An instrument that never
   showed a new candle is reported as a missed candle, never analysed on stale data.

What a PC-clock boundary means: the clock only decides *when to look*. The candle that is analysed is
always identified by MT5's own timestamp. Nothing here claims exact-millisecond precision.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol

from binary_bot.core.clock import Clock

_log = logging.getLogger("binary_bot.scheduler")
MINUTE = 60.0
#: Probe quickly for this long after the boundary, then fall back to the slow cadence.
FAST_PROBE_WINDOW_S = 10.0


class MonitorPort(Protocol):
    """What the scheduler needs from an instrument monitor."""

    @property
    def symbol(self) -> str: ...

    def is_ready(self) -> bool: ...

    def poll_tick(self) -> None: ...

    def prepare(self) -> None: ...

    def probe_new_candle(self) -> bool: ...

    def note_missed_candle(self, boundary_utc: datetime) -> None: ...

    def note_dropped(self) -> None: ...

    def run_analysis(self, boundary_utc: datetime, detected_utc: datetime) -> object: ...


#: ``dispatch(symbol, job)`` queues a job on the worker pool; False means "queue full, dropped".
Dispatcher = Callable[[str, Callable[[], object]], bool]
FailureHook = Callable[[str, str, BaseException], None]


def next_boundary(now: datetime) -> datetime:
    """The next whole minute strictly after ``now`` (UTC)."""
    epoch = now.timestamp()
    return datetime.fromtimestamp((epoch // MINUTE + 1) * MINUTE, tz=UTC)


class CycleScheduler:
    def __init__(
        self,
        monitors: Sequence[MonitorPort],
        dispatch: Dispatcher,
        clock: Clock,
        *,
        tick_interval_s: float = 1.0,
        boundary_poll_s: float = 0.2,
        prepare_lead_s: float = 5.0,
        on_failure: FailureHook | None = None,
    ) -> None:
        if not 0 < boundary_poll_s <= tick_interval_s:
            raise ValueError("boundary_poll_s must be in (0, tick_interval_s]")
        if not 0 < prepare_lead_s < MINUTE / 2:
            raise ValueError("prepare_lead_s must be in (0, 30)")
        self._monitors = list(monitors)
        self._dispatch = dispatch
        self._clock = clock
        self._tick = tick_interval_s
        self._fast = boundary_poll_s
        self._lead = prepare_lead_s
        self._on_failure = on_failure
        self._boundary = next_boundary(clock.now_utc())
        self._prepared = False
        self._pending: set[str] | None = None  # symbols still waiting for their new candle
        self.cycles_completed = 0
        self.candles_dispatched = 0
        self.candles_missed = 0

    @property
    def boundary(self) -> datetime:
        """The boundary currently being waited for or processed."""
        return self._boundary

    # ------------------------------------------------------------------ helpers
    def _each(self, action: str, fn: Callable[[MonitorPort], object]) -> None:
        for monitor in self._monitors:
            if not monitor.is_ready():
                continue
            try:
                fn(monitor)
            except Exception as exc:  # one instrument must never stop the others
                _log.warning("%s failed for %s: %s", action, monitor.symbol, exc, exc_info=True)
                if self._on_failure is not None:
                    self._on_failure(monitor.symbol, action, exc)

    def _begin_cycle(self) -> None:
        self._pending = {m.symbol for m in self._monitors if m.is_ready()}

    def _close_cycle(self, now: datetime) -> None:
        missed = sorted(self._pending or ())
        for monitor in self._monitors:
            if monitor.symbol in missed:
                self.candles_missed += 1
                try:
                    monitor.note_missed_candle(self._boundary)
                except Exception as exc:
                    _log.warning("note_missed_candle failed for %s", monitor.symbol, exc_info=True)
                    if self._on_failure is not None:
                        self._on_failure(monitor.symbol, "missed", exc)
        self.cycles_completed += 1
        following = self._boundary + timedelta(seconds=MINUTE)
        # After a long stall (sleep/hibernate, debugger) skip ahead instead of replaying old minutes.
        self._boundary = following if following > now else next_boundary(now)
        self._prepared = False
        self._pending = None

    def _handle_detected(self, monitor: MonitorPort) -> None:
        detected = self._clock.now_utc()
        boundary = self._boundary

        def job() -> object:
            return monitor.run_analysis(boundary, detected)

        if self._dispatch(monitor.symbol, job):
            self.candles_dispatched += 1
        else:
            monitor.note_dropped()

    # ------------------------------------------------------------------ the state machine
    def step(self) -> float:
        """One scheduling iteration; returns the number of seconds to sleep before the next one."""
        now = self._clock.now_utc()
        self._each("tick", lambda m: m.poll_tick())
        until = (self._boundary - now).total_seconds()
        if until > 0:
            if until > self._lead:
                return max(0.05, min(self._tick, until - self._lead))
            if not self._prepared:
                self._each("prepare", lambda m: m.prepare())
                self._prepared = True
            return max(0.05, min(self._tick, until))
        # at or after the boundary: detect the new candle of every instrument
        if self._pending is None:
            self._begin_cycle()
        for monitor in self._monitors:
            if self._pending is None or monitor.symbol not in self._pending:
                continue
            if not monitor.is_ready():
                self._pending.discard(monitor.symbol)
                continue
            try:
                found = monitor.probe_new_candle()
            except Exception as exc:
                _log.warning("probe failed for %s: %s", monitor.symbol, exc, exc_info=True)
                if self._on_failure is not None:
                    self._on_failure(monitor.symbol, "probe", exc)
                continue
            if found:
                self._pending.discard(monitor.symbol)
                self._handle_detected(monitor)
        waited = -until
        window_end = MINUTE - self._lead
        if not self._pending or waited >= window_end:
            self._close_cycle(now)
            return max(0.05, min(self._tick, (self._boundary - now).total_seconds()))
        return self._fast if waited <= FAST_PROBE_WINDOW_S else self._tick
