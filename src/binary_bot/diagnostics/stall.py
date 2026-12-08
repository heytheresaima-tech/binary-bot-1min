"""Measure stalls of ALL Python threads and match them with the MetaTrader 5 call that was running.

The compiled core of the ``MetaTrader5`` package imports no GIL-release function (see
``scripts/inspect_mt5_package.py``), so a long call very probably freezes every Python thread, the window
included. A heartbeat thread that sleeps a few milliseconds and checks how late it woke up sees exactly
that: if the whole process was frozen, the heartbeat is late by the length of the freeze. Stalls are then
matched, after the fact, with the slow calls the gateway logged: evidence from the owner's machine instead
of an assumption.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from binary_bot.infrastructure.mt5.types import CallRecord

#: Stalls shorter than this are noise; a window that is frozen for a tenth of a second is already visible.
DEFAULT_THRESHOLD_MS = 100.0
DEFAULT_INTERVAL_S = 0.05
THREAD_NAME = "bb-stall"


@dataclass(frozen=True, slots=True)
class Stall:
    started_monotonic: float  # when the heartbeat should have woken up
    duration_ms: float  # how late it really woke up

    @property
    def ended_monotonic(self) -> float:
        return self.started_monotonic + self.duration_ms / 1000.0


@dataclass(frozen=True, slots=True)
class StallSummary:
    #: How far back the summary reaches; ``None`` means everything since the monitor started, which is what
    #: a report about one run needs (a freeze at start-up or during a reconnect must not age out of it).
    window_s: float | None
    count: int  # stalls inside the window
    max_ms: float  # the longest stall inside the window (0.0 when there was none)
    max_ever_ms: float  # the longest stall since the monitor started
    worst: Stall | None
    overlapping_calls: tuple[CallRecord, ...]  # MetaTrader 5 calls running during the worst stall
    worst_after_start_s: float | None = None  # when the worst stall began, counted from the start

    def describe(self) -> str:
        scope = (
            "since the engine started"
            if self.window_s is None
            else f"in the last {self.window_s:.0f} s"
        )
        if self.worst is None:
            return f"no stall of all threads {scope}"
        text = f"{self.count} stall(s) {scope}, longest {self.max_ms / 1000:.1f} s"
        if self.worst_after_start_s is not None:
            text += f", {self.worst_after_start_s:.0f} s after the start"
        if self.overlapping_calls:
            calls = ", ".join(
                f"{c.mt5_function} ({c.duration_ms / 1000:.1f} s)" for c in self.overlapping_calls
            )
            return f"{text}; a MetaTrader 5 call was running at the time: {calls}"
        return f"{text}; no MetaTrader 5 call explains it"


class StallMonitor:
    def __init__(
        self,
        *,
        interval_s: float = DEFAULT_INTERVAL_S,
        threshold_ms: float = DEFAULT_THRESHOLD_MS,
        history: int = 200,
        monotonic: Callable[[], float] = time.monotonic,
        correlate: Callable[[float, float], list[CallRecord]] | None = None,
    ) -> None:
        self._interval = interval_s
        self._threshold_ms = threshold_ms
        self._monotonic = monotonic
        self._correlate = correlate
        self._lock = threading.Lock()
        self._stalls: deque[Stall] = deque(maxlen=history)
        self._count_total = (
            0  # every stall since the start, even those the bounded history has dropped
        )
        self._worst_ever: Stall | None = None
        #: The calls that overlapped ``_worst_ever``, kept: the gateway's log of slow calls is bounded, so in a
        #: long session it would otherwise lose them and the report would wrongly say "nothing explains it".
        self._worst_calls: tuple[CallRecord, ...] = ()
        self._to_explain: Stall | None = None  # a new worst stall whose calls are not matched yet
        self._max_ever_ms = 0.0
        self._started: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ measurement
    def observe(self, expected_at: float, woke_at: float) -> None:
        """Record a heartbeat that should have run at ``expected_at`` and ran at ``woke_at``."""
        late_ms = (woke_at - expected_at) * 1000.0
        if late_ms < self._threshold_ms:
            return
        stall = Stall(expected_at, late_ms)
        with self._lock:
            self._stalls.append(stall)
            self._count_total += 1
            if self._worst_ever is None or late_ms > self._worst_ever.duration_ms:
                self._worst_ever = stall
                self._worst_calls = ()
                self._to_explain = stall
            self._max_ever_ms = max(self._max_ever_ms, late_ms)

    def stalls(self) -> tuple[Stall, ...]:
        with self._lock:
            return tuple(self._stalls)

    def match_pending(self) -> None:
        """Match a new worst stall with the calls that ran during it (the heartbeat does this on its next pass).

        Not at the moment of the stall: the call that caused it is written to the gateway's log only after it
        returns, which can be just after the heartbeat woke up.
        """
        with self._lock:
            stall, self._to_explain = self._to_explain, None
        if stall is None or self._correlate is None:
            return
        calls = tuple(self._correlate(stall.started_monotonic, stall.ended_monotonic))
        with self._lock:
            if self._worst_ever is stall:  # a worse stall may have replaced it in the meantime
                self._worst_calls = calls

    def summary(self, window_s: float | None = None) -> StallSummary:
        """The stalls of the last ``window_s`` seconds, or (default) of the whole time since the start."""
        now = self._monotonic()
        with self._lock:
            max_ever = self._max_ever_ms
            started = self._started
            kept: tuple[CallRecord, ...] = ()
            if window_s is None:
                count, worst, kept = self._count_total, self._worst_ever, self._worst_calls
            else:
                inside = [s for s in self._stalls if s.started_monotonic >= now - window_s]
                count = len(inside)
                worst = max(inside, key=lambda s: s.duration_ms, default=None)
        if worst is None or self._correlate is None:
            overlapping: tuple[CallRecord, ...] = ()
        elif kept:
            overlapping = kept  # matched when it happened, before the gateway's log could roll over
        else:
            overlapping = tuple(self._correlate(worst.started_monotonic, worst.ended_monotonic))
        return StallSummary(
            window_s=window_s,
            count=count,
            max_ms=0.0 if worst is None else worst.duration_ms,
            max_ever_ms=max_ever,
            worst=worst,
            overlapping_calls=overlapping,
            worst_after_start_s=(
                None
                if worst is None or started is None
                else max(0.0, worst.started_monotonic - started)
            ),
        )

    # ------------------------------------------------------------------ thread
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        with self._lock:  # a new run starts with a clean record
            self._stalls.clear()
            self._count_total = 0
            self._worst_ever = None
            self._max_ever_ms = 0.0
            self._started = self._monotonic()
        self._thread = threading.Thread(target=self._run, name=THREAD_NAME, daemon=True)
        self._thread.start()

    def stop(self, timeout_s: float = 2.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout_s)
        self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            self.match_pending()
            expected = time.monotonic() + self._interval
            self._stop.wait(self._interval)
            if self._stop.is_set():
                return
            self.observe(expected, time.monotonic())
