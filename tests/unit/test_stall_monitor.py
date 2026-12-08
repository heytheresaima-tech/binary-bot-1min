"""The stall monitor: a heartbeat thread that measures how long ALL Python threads were frozen.

A native call that holds the GIL (the MetaTrader5 extension very probably does) freezes every Python
thread, the window included. The monitor notices a heartbeat that woke up late and names the MetaTrader 5
call that was running at the time - direct evidence on the owner's machine instead of a guess.
"""

from __future__ import annotations

import sys
import time

import pytest

from binary_bot.diagnostics.stall import StallMonitor
from binary_bot.infrastructure.mt5.types import CallRecord


def monitor(
    *, threshold_ms: float = 100.0, calls: list[CallRecord] | None = None, now: float = 15.0
) -> StallMonitor:
    def correlate(start: float, end: float) -> list[CallRecord]:
        return [
            c for c in (calls or []) if c.started_monotonic <= end and c.ended_monotonic >= start
        ]

    return StallMonitor(threshold_ms=threshold_ms, correlate=correlate, monotonic=lambda: now)


def test_a_heartbeat_that_wakes_on_time_is_no_stall() -> None:
    m = monitor()
    m.observe(expected_at=10.0, woke_at=10.004)
    assert m.stalls() == () and m.summary().max_ms == 0.0 and m.summary().count == 0


def test_a_late_heartbeat_is_recorded_with_its_start_and_length() -> None:
    m = monitor()
    m.observe(expected_at=10.0, woke_at=12.5)
    (stall,) = m.stalls()
    assert stall.started_monotonic == 10.0 and stall.duration_ms == pytest.approx(2500.0)
    summary = m.summary()
    assert summary.max_ms == pytest.approx(2500.0) and summary.count == 1


def test_the_threshold_decides_what_counts() -> None:
    m = monitor(threshold_ms=250.0, now=30.0)
    m.observe(10.0, 10.2)  # 200 ms: below the threshold
    m.observe(20.0, 20.3)  # 300 ms: a stall
    assert [round(s.duration_ms) for s in m.stalls()] == [300]


def test_the_summary_covers_only_the_requested_window() -> None:
    m = monitor(now=1000.0)
    m.observe(100.0, 103.0)  # 900 s ago: outside a 60 s window
    m.observe(990.0, 990.4)  # 10 s ago
    summary = m.summary(window_s=60.0)
    assert summary.count == 1 and summary.max_ms == pytest.approx(400.0)
    assert summary.max_ever_ms == pytest.approx(3000.0)  # the all-time worst is kept separately


def test_by_default_the_summary_reaches_back_to_the_start_of_the_run() -> None:
    """A freeze at start-up or during a reconnect must not age out of a report made minutes later."""
    m = monitor(now=1000.0)
    m.observe(100.0, 103.0)  # 900 s before the summary: far outside a 60 s window
    summary = m.summary()
    assert summary.window_s is None
    assert summary.count == 1 and summary.max_ms == pytest.approx(3000.0)
    assert "since the engine started" in summary.describe() and "3.0 s" in summary.describe()
    assert m.summary(window_s=60.0).count == 0  # an explicit short window still works


def test_the_count_and_the_worst_stall_survive_the_bounded_history() -> None:
    calls = [CallRecord("initialize", 0.9, 8200.0, False)]
    m = StallMonitor(
        threshold_ms=10.0,
        history=5,
        monotonic=lambda: 1000.0,
        correlate=lambda a, b: [
            c for c in calls if c.started_monotonic <= b and c.ended_monotonic >= a
        ],
    )
    m.observe(1.0, 9.0)  # 8 s, the worst, and the oldest
    for i in range(10):
        m.observe(500.0 + i, 500.0 + i + 0.05)
    assert len(m.stalls()) == 5  # the history is bounded ...
    summary = m.summary()
    assert summary.count == 11  # ... the count is not
    assert summary.worst is not None and summary.worst.started_monotonic == 1.0
    assert summary.max_ms == pytest.approx(8000.0)
    assert [c.name for c in summary.overlapping_calls] == ["initialize"]


def test_the_summary_says_how_long_after_the_start_the_worst_stall_began() -> None:
    now = [100.0]
    m = StallMonitor(interval_s=3600.0, threshold_ms=100.0, monotonic=lambda: now[0])
    m.start()  # the run starts at 100.0 on this clock; the heartbeat sleeps for an hour
    try:
        m.observe(130.0, 132.5)
        now[0] = 400.0
        summary = m.summary()
        assert summary.worst_after_start_s == pytest.approx(30.0)
        assert "30 s after the start" in summary.describe()
    finally:
        m.stop()


def test_a_stall_recorded_without_a_start_has_no_time_after_start() -> None:
    m = monitor()
    m.observe(10.0, 12.5)
    assert m.summary().worst_after_start_s is None
    assert "after the start" not in m.summary().describe()


def test_a_new_run_starts_with_a_clean_record() -> None:
    m = StallMonitor(interval_s=3600.0, threshold_ms=100.0, monotonic=lambda: 50.0)
    m.start()
    m.observe(10.0, 12.5)
    m.stop()
    assert m.summary().count == 1
    m.start()
    try:
        summary = m.summary()
        assert summary.count == 0 and summary.max_ever_ms == 0.0 and summary.worst is None
        assert m.stalls() == ()
    finally:
        m.stop()


def test_the_calls_of_the_worst_stall_are_kept_after_the_gateways_log_rolls_over() -> None:
    """The gateway keeps only the last 200 slow calls; in a long session the cause would be forgotten."""
    calls: list[CallRecord] = []
    m = monitor(calls=calls, now=5000.0)
    m.observe(
        10.0, 12.5
    )  # the call that froze everything is written to the log only when it returns
    calls.append(CallRecord("initialize", 9.9, 2600.0, False))
    m.match_pending()  # the heartbeat's next pass: the call is in the log by now
    calls.clear()  # hours later the log has rolled over
    summary = m.summary()
    assert [c.name for c in summary.overlapping_calls] == ["initialize"]
    assert "initialize" in summary.describe()


def test_a_worse_stall_replaces_the_one_that_was_waiting_for_its_calls() -> None:
    calls = [
        CallRecord("tick", 9.9, 600.0, False),
        CallRecord("initialize", 19.0, 6200.0, False),
    ]
    m = monitor(calls=calls, now=5000.0)
    m.observe(10.0, 10.5)
    m.observe(20.0, 25.0)  # worse, before the first one was matched
    m.match_pending()
    calls.clear()
    assert [c.name for c in m.summary().overlapping_calls] == ["initialize"]


def test_the_kept_calls_belong_to_the_worst_stall_and_to_no_other() -> None:
    first = CallRecord("initialize", 19.0, 6200.0, False)
    calls = [first]
    m = monitor(calls=calls, now=5000.0)
    m.observe(20.0, 25.0)
    m.match_pending()  # the calls of the first worst stall are kept
    calls[:] = [CallRecord("symbols", 39.0, 10200.0, False)]  # what ran during a still worse stall
    m.observe(40.0, 50.0)  # a worse stall, not matched yet
    summary = m.summary()
    assert summary.worst is not None and summary.worst.started_monotonic == 40.0
    assert [c.mt5_function for c in summary.overlapping_calls] == [
        "symbols_get"
    ]  # not the first one's


def test_calls_matched_for_a_stall_that_was_beaten_meanwhile_are_not_attributed_to_the_new_worst() -> (
    None
):
    calls = [
        CallRecord("initialize", 9.9, 2600.0, False)
    ]  # overlaps only the first stall (10.0 - 12.5)
    holder: list[StallMonitor] = []
    hooked: list[bool] = []

    def correlate(start: float, end: float) -> list[CallRecord]:
        if not hooked:  # while the first stall is being matched, a much worse one arrives
            hooked.append(True)
            holder[0].observe(30.0, 40.0)
        return [c for c in calls if c.started_monotonic <= end and c.ended_monotonic >= start]

    m = StallMonitor(threshold_ms=100.0, monotonic=lambda: 5000.0, correlate=correlate)
    holder.append(m)
    m.observe(10.0, 12.5)
    m.match_pending()
    summary = m.summary()
    assert summary.worst is not None and summary.worst.started_monotonic == 30.0
    assert summary.overlapping_calls == ()  # nothing ran during the 10 s stall: not "initialize"
    assert "no MetaTrader 5 call" in summary.describe()


def test_the_time_after_the_start_is_never_negative() -> None:
    now = [100.0]
    m = StallMonitor(interval_s=3600.0, threshold_ms=100.0, monotonic=lambda: now[0])
    m.start()
    try:
        m.observe(
            90.0, 92.0
        )  # a stall whose heartbeat was due before the run started (clock oddity)
        assert m.summary().worst_after_start_s == 0.0
    finally:
        m.stop()


def test_a_stall_that_is_not_the_worst_any_more_does_not_overwrite_the_kept_calls() -> None:
    calls = [CallRecord("initialize", 19.0, 6200.0, False)]
    m = monitor(calls=calls, now=5000.0)
    m.observe(20.0, 25.0)
    m.match_pending()
    m.observe(40.0, 40.4)  # smaller: not the worst, nothing to match
    m.match_pending()
    calls.clear()
    assert [c.name for c in m.summary().overlapping_calls] == ["initialize"]


def test_the_heartbeat_thread_matches_the_calls_of_a_new_worst_stall_by_itself() -> None:
    calls: list[CallRecord] = []

    def correlate(start: float, end: float) -> list[CallRecord]:
        return [c for c in calls if c.started_monotonic <= end and c.ended_monotonic >= start]

    m = StallMonitor(interval_s=0.01, threshold_ms=100.0, correlate=correlate)
    m.start()
    try:
        now = time.monotonic()
        m.observe(now - 1.0, now)  # a one-second freeze that ended just now ...
        calls.append(
            CallRecord("initialize", now - 1.0, 950.0, False)
        )  # ... and its call, logged a moment later
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            time.sleep(0.02)
            with m._lock:
                if m._worst_calls:
                    break
        calls.clear()
        assert [c.name for c in m.summary().overlapping_calls] == ["initialize"]
    finally:
        m.stop()


def test_the_description_names_metatraders_functions_not_the_gateways_methods() -> None:
    m = monitor(calls=[CallRecord("rates_from_pos", 9.9, 2600.0, False)])
    m.observe(10.0, 12.5)
    assert "copy_rates_from_pos" in m.summary().describe()


def test_the_worst_stall_of_several_is_the_one_reported() -> None:
    m = monitor(now=30.0)
    m.observe(10.0, 10.3)
    m.observe(11.0, 13.0)  # the longest, neither first nor last
    m.observe(14.0, 14.2)
    summary = m.summary()
    assert summary.count == 3 and summary.max_ms == pytest.approx(2000.0)
    assert summary.worst is not None and summary.worst.started_monotonic == 11.0


def test_a_stall_is_matched_with_the_metatrader_call_that_was_running() -> None:
    calls = [
        CallRecord("tick", 5.0, 120.0, False),
        CallRecord("initialize", 9.9, 2600.0, False),  # 9.9 .. 12.5 overlaps the stall
    ]
    m = monitor(calls=calls)
    m.observe(expected_at=10.0, woke_at=12.5)
    summary = m.summary()
    assert [c.name for c in summary.overlapping_calls] == ["initialize"]
    assert "initialize" in summary.describe() and "2.6 s" in summary.describe()


def test_a_stall_without_a_metatrader_call_is_reported_as_unexplained() -> None:
    m = monitor(calls=[CallRecord("tick", 1.0, 150.0, False)])
    m.observe(expected_at=10.0, woke_at=11.0)
    summary = m.summary()
    assert summary.overlapping_calls == ()
    assert "no MetaTrader 5 call" in summary.describe()


def test_the_history_is_bounded_but_the_worst_ever_is_not_lost() -> None:
    m = StallMonitor(threshold_ms=10.0, history=5, monotonic=lambda: 1000.0)
    m.observe(1.0, 9.0)  # 8 s, the worst
    for i in range(10):
        m.observe(500.0 + i, 500.0 + i + 0.05)
    assert len(m.stalls()) == 5
    assert m.summary(window_s=10_000).max_ever_ms == pytest.approx(8000.0)


def test_with_no_stalls_the_description_says_so() -> None:
    assert "no stall" in monitor().summary().describe()


def test_a_real_gil_hold_is_measured_by_the_heartbeat_thread() -> None:
    """Simulates a native call that never releases the GIL: with a long thread-switch interval a busy loop
    keeps every other thread (the heartbeat included) from running."""
    m = StallMonitor(interval_s=0.01, threshold_ms=100.0)
    previous = sys.getswitchinterval()
    m.start()
    try:
        time.sleep(0.15)  # the heartbeat is running and healthy
        assert m.summary().count == 0
        sys.setswitchinterval(0.6)
        end = time.monotonic() + 0.7
        while time.monotonic() < end:  # holds the GIL, as a blocking native call would
            pass
    finally:
        sys.setswitchinterval(previous)
        time.sleep(0.2)
        m.stop()
    assert m.summary().max_ms >= 250.0, "the frozen interval was not noticed"


def test_start_and_stop_are_idempotent_and_leave_no_thread_behind() -> None:
    import threading

    m = StallMonitor(interval_s=0.01)
    m.stop()  # never started: harmless
    m.start()
    m.start()
    assert sum(1 for t in threading.enumerate() if t.name == "bb-stall") == 1
    m.stop()
    m.stop()
    deadline = time.monotonic() + 2.0
    while any(t.name == "bb-stall" for t in threading.enumerate()) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not any(t.name == "bb-stall" for t in threading.enumerate())
