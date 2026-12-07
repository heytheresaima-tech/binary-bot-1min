"""Bounded worker pool, rolling statistics, publish guard and the database ledger adapter."""

from __future__ import annotations

import threading
import time

import pytest

from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import SignalRepository
from binary_bot.services.ledger import DatabaseSignalLedger, PublishGuard
from binary_bot.services.runtime import DataHealthAggregator
from binary_bot.services.workers import BoundedWorkerPool, RollingStats
from fixtures.factories import make_signal


def wait_until(condition, timeout: float = 5.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        time.sleep(0.005)


def test_pool_runs_jobs_and_counts_them() -> None:
    pool = BoundedWorkerPool(2, 10)
    done = threading.Semaphore(0)
    for _ in range(4):
        assert pool.submit(done.release)
    for _ in range(4):
        assert done.acquire(timeout=5)
    assert pool.shutdown(timeout_s=5)
    assert pool.completed == 4 and pool.failed == 0 and pool.outstanding == 0


def test_pool_refuses_work_beyond_its_capacity_instead_of_queueing_it() -> None:
    pool = BoundedWorkerPool(1, 2)
    gate, started = threading.Event(), threading.Event()

    def blocker() -> None:
        started.set()
        gate.wait(5)

    try:
        assert pool.submit(blocker)
        assert started.wait(5)
        assert pool.submit(lambda: None)  # queued behind the blocker: 2 of 2 slots used
        assert pool.outstanding == 2
        assert pool.submit(lambda: None) is False  # full: refused, not queued
        assert pool.rejected == 1
    finally:
        gate.set()
    wait_until(lambda: pool.outstanding == 0)  # both jobs finish once the blocker is released
    assert pool.shutdown(timeout_s=5) and pool.completed == 2


def test_a_job_that_raises_is_contained_and_the_slot_is_released() -> None:
    pool = BoundedWorkerPool(1, 1)
    ran = threading.Event()

    def bad() -> None:
        raise RuntimeError("boom")

    assert pool.submit(bad)
    wait_until(lambda: pool.outstanding == 0)  # the failed job released its slot
    assert pool.submit(ran.set) and ran.wait(5)
    assert pool.shutdown(timeout_s=5) and pool.failed == 1 and pool.completed == 1


def test_shutdown_drops_queued_jobs_waits_for_running_ones_and_closes_the_pool() -> None:
    pool = BoundedWorkerPool(1, 5)
    gate, started = threading.Event(), threading.Event()
    executed: list[str] = []

    def running() -> None:
        started.set()
        gate.wait(5)
        executed.append("running")

    assert pool.submit(running) and started.wait(5)
    assert pool.submit(lambda: executed.append("queued"))
    timer = threading.Timer(0.2, gate.set)
    timer.start()
    assert pool.shutdown(timeout_s=5) is True
    timer.join()
    assert executed == ["running"]  # the queued job was cancelled
    assert pool.submit(lambda: None) is False  # closed


def test_shutdown_reports_when_a_job_is_still_running_at_the_deadline() -> None:
    pool = BoundedWorkerPool(1, 2)
    gate, started = threading.Event(), threading.Event()

    def stuck() -> None:
        started.set()
        gate.wait(5)

    assert pool.submit(stuck) and started.wait(5)
    try:
        assert pool.shutdown(timeout_s=0.1) is False
    finally:
        gate.set()


def test_pool_validates_its_size() -> None:
    with pytest.raises(ValueError, match="positive"):
        BoundedWorkerPool(0, 5)
    with pytest.raises(ValueError, match="positive"):
        BoundedWorkerPool(2, 0)


def test_rolling_stats_report_percentiles_over_a_bounded_window() -> None:
    stats = RollingStats(window=5)
    assert stats.percentile(50) is None and len(stats) == 0
    for v in (1, 2, 3, 4, 5, 100, 200):
        stats.add(v)
    assert len(stats) == 5  # 1 and 2 fell out of the window
    assert stats.percentile(50) == pytest.approx(5.0)
    assert stats.percentile(100) == pytest.approx(200.0)


def test_publish_guard_toggles_with_a_reason() -> None:
    guard = PublishGuard()
    assert guard.allowed and guard.reason is None
    guard.disable("disk full")
    assert not guard.allowed and guard.reason == "disk full"
    guard.enable()
    assert guard.allowed and guard.reason is None


def test_ledger_reflects_stored_signals_per_symbol_and_target(db: Database) -> None:
    ledger = DatabaseSignalLedger(SignalRepository(db))
    signal = make_signal()
    assert not ledger.has_signal(signal.symbol, signal.target_candle_open_server)
    assert SignalRepository(db).insert(signal)
    assert ledger.has_signal(signal.symbol, signal.target_candle_open_server)
    assert not ledger.has_signal("GBPUSD", signal.target_candle_open_server)
    assert not ledger.has_signal(signal.symbol, signal.target_candle_open_server + 60)


class FakeFeedback:
    def __init__(self) -> None:
        self.failure: str | None = None

    def report_data_failure(self, reason: str) -> None:
        self.failure = reason

    def report_data_ok(self) -> None:
        self.failure = None


def test_the_supervisor_hears_about_data_failures_only_when_every_instrument_fails() -> None:
    feedback = FakeFeedback()
    agg = DataHealthAggregator(feedback, lambda: 2)
    agg.report_failure("EURUSD", "no rates")
    assert feedback.failure is None  # one symbol broken: do not reconnect the terminal
    agg.report_failure("GBPUSD", "no rates")
    assert feedback.failure is not None and "no rates" in feedback.failure
    agg.report_ok("EURUSD")
    assert feedback.failure is None  # one recovered: not "all failing" any more
    agg.report_ok("GBPUSD")
    assert feedback.failure is None


def test_the_aggregator_never_reports_failure_without_ready_instruments() -> None:
    feedback = FakeFeedback()
    agg = DataHealthAggregator(feedback, lambda: 0)
    agg.report_failure("EURUSD", "x")
    assert feedback.failure is None


def test_submitting_to_an_executor_that_was_shut_down_underneath_is_refused_cleanly() -> None:
    pool = BoundedWorkerPool(1, 3)
    pool._pool.shutdown(
        wait=True
    )  # e.g. interpreter teardown: the executor is gone, our flag is not
    assert pool.submit(lambda: None) is False
    assert pool.outstanding == 0 and pool.rejected == 1
    assert pool.workers == 1 and pool.capacity == 3
