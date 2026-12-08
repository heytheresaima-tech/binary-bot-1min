"""The live runtime: symbol binding, isolation, reconnects, health, shutdown and threads.

Most tests step the supervisor/scheduler by hand with a manual clock (deterministic); a few start the
real threads to prove start/stop behave, and one slow test runs everything against the real clock.
"""

from __future__ import annotations

import random
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import (
    AppSettings,
    DataSettings,
    MarketSettings,
    TerminalSettings,
)
from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    EngineState,
    HealthStatus,
    InstrumentPhase,
)
from binary_bot.core.events import (
    AnalysisCompleted,
    ConnectionStateChanged,
    EngineStateChanged,
    ErrorOccurred,
    Event,
    HealthReportUpdated,
    InstrumentStatusUpdated,
    SignalPublished,
    StartupProgress,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    ConnectionEventRepository,
    OperationalEventRepository,
)
from binary_bot.infrastructure.mt5.types import CallRecord
from binary_bot.services.runtime import STARTUP_STEPS, EngineRuntime
from fixtures.backtest_data import ar1_series
from fixtures.clocks import ManualClock
from fixtures.factories import make_signal
from fixtures.fake_mt5 import EXE, FakeDiscovery, FakeMt5Api, make_symbol, make_terminal
from fixtures.live_feed import MONDAY, OFFSET, RealtimeFeed, ScriptedFeed

_created: list[EngineRuntime] = []
OWN_THREADS = ("bb-mt5", "bb-scheduler", "bb-health", "bb-analysis", "bb-stall")


def track(runtime: EngineRuntime) -> EngineRuntime:
    _created.append(runtime)
    return runtime


@pytest.fixture(autouse=True)
def _no_leaked_threads() -> Iterator[None]:
    """Every runtime a test created is stopped afterwards, and none of its threads may linger."""
    yield
    for runtime in _created:
        runtime.stop(timeout_s=5)  # a no-op for runtimes that were never started
        runtime.pool.shutdown(timeout_s=5)
    _created.clear()
    deadline = time.monotonic() + 3.0
    while True:
        leftovers = [t.name for t in threading.enumerate() if t.name.startswith(OWN_THREADS)]
        if not leftovers or time.monotonic() > deadline:
            break
        time.sleep(0.01)
    assert not leftovers, f"threads left running after the test: {leftovers}"


def wait_until(
    condition: Callable[[], bool], timeout: float = 10.0, what: str = "condition"
) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, f"{what} not reached within {timeout} s"
        time.sleep(0.01)


class Setup:
    """A runtime wired to a scripted feed. Nothing is started: tests step it by hand."""

    def __init__(
        self,
        db: Database,
        *,
        symbols: tuple[str, ...] = ("EURUSD",),
        feeds: list[ScriptedFeed] | None = None,
        settings: AppSettings | None = None,
    ) -> None:
        self.feeds = feeds or [
            ScriptedFeed(series=ar1_series(1200, 0.0, seed=8, start=MONDAY), broker="EURUSDm")
        ]
        assert all(
            f.api is self.feeds[0].api for f in self.feeds
        )  # one fake terminal for all symbols
        self.api = self.feeds[0].api
        self.clock = self.feeds[0].clock
        self.settings = settings or AppSettings(market=MarketSettings(instruments=list(symbols)))
        self.bus = EventBus()
        self.events: list[Event] = []
        self.bus.subscribe(Event, self.events.append)
        self.db = db
        self.discovery = FakeDiscovery([EXE])
        self.runtime = track(
            EngineRuntime(
                self.settings, db, self.bus, self.clock, self.api,
                discovery=self.discovery, rng=random.Random(3),
            )
        )  # fmt: skip

    def of(self, kind: type[Event]) -> list[Event]:
        return [e for e in self.events if isinstance(e, kind)]

    def pretend_started(self) -> None:
        """Lets the hand-stepped tests ask for the engine state without launching the threads."""
        self.runtime._started = True

    def connect_and_bind(self) -> None:
        self.runtime._manager.step()
        assert self.runtime._manager.state is ConnectionState.CONNECTED
        self.runtime._sync_bindings()

    def warm_ticks(self) -> None:
        for k in range(6):
            for feed in self.feeds:
                feed.set_tick(-6.0 + k)
            self.runtime.scheduler.step()

    def next_minute(self) -> None:
        for feed in self.feeds:
            feed.next_candle(0.4)

    def drain(self) -> None:
        wait_until(lambda: self.runtime.pool.outstanding == 0, what="analysis workers idle")


def multi_symbol_setup(db: Database, symbols: tuple[str, ...]) -> Setup:
    brokers = {"EURUSD": "EURUSDm", "GBPUSD": "GBPUSDm", "USDJPY": "USDJPYm"}
    first = ScriptedFeed(ar1_series(1200, 0.0, seed=8, start=MONDAY), broker=brokers[symbols[0]])
    feeds = [first] + [
        ScriptedFeed(
            ar1_series(1200, 0.0, seed=9 + i, start=MONDAY),
            broker=brokers[sym],
            api=first.api,
            clock=first.clock,
        )
        for i, sym in enumerate(symbols[1:])
    ]
    return Setup(db, symbols=symbols, feeds=feeds)


# ---------------------------------------------------------------------------- binding and start-up order


def test_connecting_binds_the_instrument_and_reports_the_startup_steps_in_order(
    db: Database,
) -> None:
    s = Setup(db)
    s.runtime._progress(4, "OK", "")  # as start() does
    s.connect_and_bind()
    progress = [e for e in s.of(StartupProgress) if isinstance(e, StartupProgress)]
    names = [(p.step_index, p.status) for p in progress]
    assert names == [
        (4, "OK"),
        (5, "OK"),
        (6, "RUNNING"),
        (6, "OK"),
        (7, "RUNNING"),
        (7, "OK"),
        (8, "OK"),
    ]
    assert all(p.step_total == len(STARTUP_STEPS) == 8 for p in progress)
    assert progress[3].detail == "1 of 1 mapped" and progress[5].detail == "1 instrument(s) loaded"
    monitor = s.runtime.monitors["EURUSD"]
    assert (
        monitor.is_ready() and monitor.broker_symbol == "EURUSDm" and monitor.stored_candles == 900
    )
    assert s.runtime._bound


def test_a_full_boundary_cycle_runs_through_the_scheduler_and_the_worker_pool(db: Database) -> None:
    s = Setup(db)
    s.connect_and_bind()
    s.warm_ticks()
    s.next_minute()
    delay = s.runtime.scheduler.step()  # probe finds the new candle, dispatches to the pool
    s.drain()
    assert delay >= 0.05
    (done,) = s.of(AnalysisCompleted)
    assert isinstance(done, AnalysisCompleted) and done.symbol == "EURUSD"
    assert done.timing.scheduler_delay_ms == pytest.approx(400.0, abs=1.0)
    assert done.timing.data_latency_ms == pytest.approx(400.0, abs=1.0)
    assert s.runtime.scheduler.candles_dispatched == 1 and s.runtime.pool.completed == 1
    assert s.runtime.monitors["EURUSD"].snapshot().analysis_state in (
        InstrumentPhase.NO_SIGNAL,
        InstrumentPhase.SIGNAL,
    )


def test_the_runtime_exposes_clock_diagnostics_for_the_diagnostics_page(db: Database) -> None:
    s = Setup(db)
    before = s.runtime.clock_diagnostics()
    assert before.status is ClockStatus.UNVERIFIED and before.server_offset_seconds is None
    assert before.sample_count == 0 and not before.verified  # nothing measured yet
    s.connect_and_bind()
    s.warm_ticks()  # fresh ticks are what the offset is measured from
    after = s.runtime.clock_diagnostics()
    assert after.verified and after.status in {ClockStatus.VERIFIED, ClockStatus.DRIFT_WARNING}
    assert after.server_offset_seconds == OFFSET and after.sample_count >= 5
    assert after.local_utc.tzinfo is not None  # every timestamp is timezone-aware


def test_candles_are_served_per_instrument_as_an_immutable_snapshot(db: Database) -> None:
    s = Setup(db)
    assert len(s.runtime.candles("EURUSD")) == 0  # nothing loaded before the first connection
    assert len(s.runtime.candles("NOT-MONITORED")) == 0  # unknown symbols are empty, not an error
    s.connect_and_bind()
    shown = s.runtime.candles("EURUSD")
    count = len(shown)
    assert count > 600  # the closed history loaded for analysis
    assert int(shown.time[-1]) < s.feeds[0].forming_open  # the forming candle is never exposed
    s.warm_ticks()
    s.next_minute()
    s.runtime.scheduler.step()
    s.drain()
    grown = s.runtime.candles("EURUSD")
    assert len(grown) == count + 1 and int(grown.time[-1]) == int(shown.time[-1]) + 60
    assert (
        len(shown) == count
    )  # the snapshot handed out earlier did not change underneath its reader


def test_one_unavailable_symbol_does_not_stop_the_others(db: Database) -> None:
    s = multi_symbol_setup(db, ("EURUSD", "GBPUSD"))
    s.pretend_started()
    s.api.symbol_list = [
        x for x in s.api.symbol_list if x.name != "GBPUSDm"
    ]  # the broker lacks GBPUSD
    s.connect_and_bind()
    monitors = s.runtime.monitors
    assert monitors["EURUSD"].is_ready() and not monitors["GBPUSD"].is_ready()
    gbp = monitors["GBPUSD"].snapshot()
    assert gbp.health is HealthStatus.FAILED and "GBPUSD" in gbp.health_detail
    s.warm_ticks()
    s.next_minute()
    s.runtime.scheduler.step()
    s.drain()
    done = [e for e in s.of(AnalysisCompleted) if isinstance(e, AnalysisCompleted)]
    assert [d.symbol for d in done] == ["EURUSD"]
    assert s.runtime._compute_state() is EngineState.DEGRADED  # honest: not everything is healthy


def test_every_instrument_gets_its_own_analysis_in_parallel(db: Database) -> None:
    s = multi_symbol_setup(db, ("EURUSD", "GBPUSD", "USDJPY"))
    s.pretend_started()
    s.connect_and_bind()
    s.warm_ticks()
    s.next_minute()
    s.runtime.scheduler.step()
    s.drain()
    done = {e.symbol for e in s.of(AnalysisCompleted) if isinstance(e, AnalysisCompleted)}
    assert done == {"EURUSD", "GBPUSD", "USDJPY"}
    assert s.runtime._compute_state() is EngineState.RUNNING
    assert s.runtime.scheduler.cycles_completed == 1


def test_a_failing_instrument_cannot_break_the_other_instruments_cycle(db: Database) -> None:
    s = multi_symbol_setup(db, ("EURUSD", "GBPUSD"))
    s.connect_and_bind()
    s.warm_ticks()
    s.next_minute()
    real_rates = s.api.rates_from_pos

    def flaky(name, timeframe, start_pos, count):  # type: ignore[no-untyped-def]
        if name == "GBPUSDm":
            raise RuntimeError("GBPUSD feed exploded")
        return real_rates(name, timeframe, start_pos, count)

    s.api.rates_from_pos = flaky  # type: ignore[method-assign]
    s.runtime.scheduler.step()
    s.drain()
    done = [e.symbol for e in s.of(AnalysisCompleted) if isinstance(e, AnalysisCompleted)]
    assert done == ["EURUSD"]
    assert s.runtime.monitors["EURUSD"].snapshot().health is HealthStatus.OK


def test_ambiguous_broker_symbols_are_refused_until_the_user_picks_one(db: Database) -> None:
    feed = ScriptedFeed(broker="EURUSD.a")
    feed.api.symbol_list.append(make_symbol("EURUSD.b"))
    s = Setup(db, feeds=[feed])
    s.connect_and_bind()
    snap = s.runtime.monitors["EURUSD"].snapshot()
    assert snap.health is HealthStatus.FAILED and "choose one in Settings" in snap.health_detail
    assert not s.runtime._bound  # nothing usable: stays waiting and retries later

    settings = AppSettings(
        market=MarketSettings(instruments=["EURUSD"], symbol_overrides={"EURUSD": "EURUSD.a"})
    )
    pinned = Setup(db, feeds=[feed], settings=settings)
    pinned.connect_and_bind()
    assert pinned.runtime.monitors["EURUSD"].broker_symbol == "EURUSD.a" and pinned.runtime._bound


def test_symbols_the_terminal_cannot_select_are_reported_per_instrument(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    s.api.selectable = False
    s.connect_and_bind()
    snap = s.runtime.monitors["EURUSD"].snapshot()
    assert snap.health is HealthStatus.FAILED and "Market Watch" in snap.health_detail
    assert not s.runtime._bound and s.runtime._compute_state() is EngineState.WAITING_FOR_MT5


def test_when_no_symbol_is_listed_binding_is_retried_later(db: Database) -> None:
    s = Setup(db)
    s.api.symbol_list = []
    s.runtime._manager.step()
    s.runtime._sync_bindings()
    failed = [
        e for e in s.of(StartupProgress) if isinstance(e, StartupProgress) and e.status == "FAILED"
    ]
    assert failed and failed[0].step_index == 6 and "no symbols" in failed[0].detail.lower()
    assert not s.runtime._bound
    s.api.symbol_list = [make_symbol("EURUSDm")]
    s.runtime._next_bind_at = 0.0  # the retry timer elapsed
    s.runtime._sync_bindings()
    assert s.runtime._bound


# ---------------------------------------------------------------------------- diagnostics inputs


def test_the_runtime_assembles_everything_the_diagnostics_report_needs(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    s.connect_and_bind()
    s.warm_ticks()
    s.next_minute()
    s.runtime.scheduler.step()
    s.drain()
    inputs = s.runtime.diagnostics_inputs(mode="test run", duration_s=12.0)
    assert inputs.mode == "test run" and inputs.duration_s == 12.0
    assert inputs.connection.state is ConnectionState.CONNECTED
    (row,) = inputs.instruments
    assert row.symbol == "EURUSD" and row.broker_symbol == "EURUSDm" and row.analyses_run == 1
    assert row.scheduler_delay_ms == pytest.approx(400.0, abs=1.0)
    assert row.scheduler_delay_max_ms == pytest.approx(400.0, abs=1.0)
    assert set(inputs.candles) == {"EURUSD"} and len(inputs.candles["EURUSD"]) > 0
    assert "rates_from_pos" in inputs.gateway.by_function  # the gateway kept per-function evidence
    assert inputs.timing.analyses == 1
    assert inputs.timing.scheduler_delay_ms.n == 1
    assert inputs.timing.scheduler_delay_ms.p50 == pytest.approx(400.0, abs=1.0)
    assert inputs.timing.data_latency_ms.n == 1 and inputs.timing.processing_ms.n == 1
    assert inputs.timing.published_signals == 0 and inputs.timing.publication_latency_ms.n == 0
    assert inputs.health.workers_expected >= 0
    assert inputs.settings["instruments"] == ["EURUSD"]
    assert inputs.settings["auto_launch"] is True  # a plain description of the settings that matter
    assert "password" not in str(inputs.settings).lower()


def test_a_configured_terminal_path_reaches_the_report_inputs_only_as_a_yes(db: Database) -> None:
    """The path contains the Windows user name; the report needs to know only that a path is set."""
    settings = AppSettings(
        terminal=TerminalSettings(terminal_path=r"C:\Users\Alice\MT5\terminal64.exe"),
        market=MarketSettings(instruments=["EURUSD"]),
    )
    s = Setup(db, settings=settings)
    shown = s.runtime.diagnostics_inputs(mode="m", duration_s=None).settings
    assert shown["terminal_path_configured"] is True
    assert "Alice" not in str(shown) and "terminal64" not in str(shown)
    unset = Setup(db).runtime.diagnostics_inputs(mode="m", duration_s=None).settings
    assert unset["terminal_path_configured"] is False


def test_recent_connection_events_travel_with_the_inputs(db: Database) -> None:
    s = Setup(db)
    s.connect_and_bind()
    events = s.runtime.diagnostics_inputs(mode="m", duration_s=None).connection_events
    assert events and {"occurred_at_utc", "old_state", "new_state", "reason"} <= set(events[0])
    assert any(e["new_state"] == "CONNECTED" for e in events)


def test_a_published_signal_adds_to_the_publication_latency_statistics(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    s.runtime._bus.publish(
        SignalPublished(signal=make_signal())
    )  # carries publication_latency_ms=350
    timing = s.runtime.diagnostics_inputs(mode="m", duration_s=None).timing
    assert timing.published_signals == 1
    assert timing.publication_latency_ms.n == 1 and timing.publication_latency_ms.max == 350.0


def test_the_stall_monitor_runs_with_the_engine_and_is_gone_afterwards(db: Database) -> None:
    s = Setup(db)
    s.runtime.start()
    try:
        wait_until(
            lambda: any(t.name == "bb-stall" and t.is_alive() for t in threading.enumerate()),
            what="the stall monitor thread",
        )
        assert s.runtime.diagnostics_inputs(mode="m", duration_s=None).stalls.count == 0
    finally:
        s.runtime.stop(timeout_s=5)
    assert not any(t.name == "bb-stall" for t in threading.enumerate())


def test_the_stall_evidence_covers_the_whole_run_not_just_the_last_minute(db: Database) -> None:
    """A freeze at start-up must still be in the evidence when the report is made minutes later."""
    s = Setup(db)
    s.runtime.start()
    try:
        now = time.monotonic()
        s.runtime._stalls.observe(now - 300.0, now - 297.0)  # a 3 s freeze, five minutes ago
        stalls = s.runtime.diagnostics_inputs(mode="m", duration_s=None).stalls
        assert stalls.window_s is None
        assert stalls.count == 1 and stalls.max_ms == pytest.approx(3000.0)
    finally:
        s.runtime.stop(timeout_s=5)


def test_the_inputs_say_how_long_the_engine_has_been_running(db: Database) -> None:
    """For a report exported from the open window: the evidence covers the time since the start."""
    s = Setup(db)
    assert s.runtime.diagnostics_inputs(mode="m").duration_s is None  # never started: no claim
    s.runtime._started_at = time.monotonic() - 90.0
    assert s.runtime.diagnostics_inputs(mode="m").duration_s == pytest.approx(90.0, abs=2.0)
    assert (
        s.runtime.diagnostics_inputs(mode="m", duration_s=12.0).duration_s == 12.0
    )  # explicit wins


def test_starting_the_engine_starts_the_clock_the_report_measures_from(db: Database) -> None:
    s = Setup(db)
    before = time.monotonic()
    s.runtime.start()
    try:
        started_at = s.runtime._started_at
        assert started_at is not None and before <= started_at <= time.monotonic()
        duration = s.runtime.diagnostics_inputs(mode="m").duration_s
        assert duration is not None and 0.0 <= duration < 30.0
    finally:
        s.runtime.stop(timeout_s=5)


def test_a_call_stalled_by_metatrader_is_named_in_the_inputs(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    # a slow call is in the gateway's log, and the heartbeat saw all threads freeze at that moment
    gateway = s.runtime._gateway
    now = time.monotonic()
    gateway._slow.append(CallRecord("initialize", now - 4.0, 3000.0, False))
    s.runtime._stalls.observe(expected_at=now - 3.5, woke_at=now - 1.5)
    summary = s.runtime.diagnostics_inputs(mode="m", duration_s=None).stalls
    assert summary.max_ms == pytest.approx(2000.0) and [
        c.name for c in summary.overlapping_calls
    ] == ["initialize"]


# ---------------------------------------------------------------------------- late binding / retries


def _gbp_setup(db: Database) -> Setup:
    return multi_symbol_setup(db, ("EURUSD", "GBPUSD"))


def test_an_instrument_whose_first_history_download_fails_recovers_without_a_reconnect(
    db: Database,
) -> None:
    """Right after Market Watch gains a symbol the terminal may still be syncing its history."""
    s = _gbp_setup(db)
    s.pretend_started()
    gbp_history = s.api.rates["GBPUSDm"]
    s.api.rates["GBPUSDm"] = None  # no candles yet
    s.connect_and_bind()
    monitors = s.runtime.monitors
    assert monitors["EURUSD"].is_ready() and not monitors["GBPUSD"].is_ready()
    assert s.runtime._bound  # EURUSD works, so the engine runs
    s.api.rates["GBPUSDm"] = gbp_history  # the terminal finished syncing

    s.runtime._sync_bindings()  # too early: the first retry is not due yet
    assert not monitors["GBPUSD"].is_ready()
    s.clock.advance(6.0)
    s.runtime._sync_bindings()
    assert monitors["GBPUSD"].is_ready() and monitors["GBPUSD"].stored_candles == 900
    assert monitors["GBPUSD"].snapshot().health is HealthStatus.OK
    assert s.runtime._compute_state() is EngineState.RUNNING  # nothing degraded any more
    assert "GBPUSD" not in s.runtime._retry_at and "GBPUSD" not in s.runtime._retry_attempts


def test_losing_the_terminal_forgets_the_retry_schedule_because_a_full_rebind_follows(
    db: Database,
) -> None:
    s = _gbp_setup(db)
    s.pretend_started()
    s.api.rates["GBPUSDm"] = None
    s.connect_and_bind()
    for _ in range(12):  # a few failed retries build up the back-off
        s.clock.advance(1.0)
        s.runtime._sync_bindings()
    assert s.runtime._retry_attempts.get("GBPUSD", 0) >= 2
    s.runtime._unbind("test: connection lost")
    assert s.runtime._retry_attempts == {} and s.runtime._retry_at == {}


def test_a_symbol_missing_from_an_incomplete_symbol_list_is_bound_when_it_appears(
    db: Database,
) -> None:
    s = _gbp_setup(db)
    s.pretend_started()
    complete = list(s.api.symbol_list)
    s.api.symbol_list = [x for x in complete if x.name != "GBPUSDm"]  # list still loading
    s.connect_and_bind()
    assert not s.runtime.monitors["GBPUSD"].is_ready()
    s.api.symbol_list = complete
    s.clock.advance(6.0)
    s.runtime._sync_bindings()
    gbp = s.runtime.monitors["GBPUSD"]
    assert gbp.is_ready() and gbp.broker_symbol == "GBPUSDm"


def test_retries_back_off_and_stay_bounded(db: Database) -> None:
    s = _gbp_setup(db)
    s.pretend_started()
    attempts: list[float] = []
    real = s.api.rates_from_pos

    def failing(name, timeframe, start_pos, count):  # type: ignore[no-untyped-def]
        if name == "GBPUSDm":
            attempts.append(s.clock.monotonic() - start)
            return None
        return real(name, timeframe, start_pos, count)

    s.api.rates_from_pos = failing  # type: ignore[method-assign]
    start = s.clock.monotonic()
    s.connect_and_bind()
    for _ in range(300):
        s.clock.advance(1.0)
        s.runtime._sync_bindings()
    # initial attempt, then +5, +10, +20, +40 and from there every 60 s (never faster, never stops)
    assert [round(t) for t in attempts] == [0, 5, 15, 35, 75, 135, 195, 255]


def test_the_retry_never_disturbs_instruments_that_already_work(db: Database) -> None:
    s = _gbp_setup(db)
    s.pretend_started()
    s.api.rates["GBPUSDm"] = None
    s.connect_and_bind()
    eur = s.runtime.monitors["EURUSD"]
    loads: list[str] = []
    real_load = eur.load_history
    eur.load_history = lambda: (loads.append("EURUSD"), real_load())[1]  # type: ignore[method-assign]
    before = eur.stored_candles
    for _ in range(40):
        s.clock.advance(1.0)
        s.runtime._sync_bindings()
    assert loads == [] and eur.stored_candles == before and eur.is_ready()


def test_a_recovered_instrument_takes_part_in_the_next_boundary(db: Database) -> None:
    s = _gbp_setup(db)
    s.pretend_started()
    gbp_history = s.api.rates["GBPUSDm"]
    s.api.rates["GBPUSDm"] = None
    s.connect_and_bind()
    s.api.rates["GBPUSDm"] = gbp_history
    s.clock.advance(6.0)
    s.runtime._sync_bindings()
    assert s.runtime.monitors["GBPUSD"].is_ready()
    s.warm_ticks()
    s.next_minute()
    s.runtime.scheduler.step()
    s.drain()
    done = {e.symbol for e in s.of(AnalysisCompleted) if isinstance(e, AnalysisCompleted)}
    assert done == {"EURUSD", "GBPUSD"}


# ---------------------------------------------------------------------------- reconnects


def test_losing_the_terminal_suspends_analysis_and_reconnecting_reloads_history(
    db: Database,
) -> None:
    s = Setup(db)
    s.connect_and_bind()
    monitor = s.runtime.monitors["EURUSD"]
    assert monitor.is_ready()
    s.api.terminal = make_terminal(connected=False)  # the broker link drops
    s.runtime._manager.step()
    assert s.runtime._manager.state is ConnectionState.DEGRADED
    s.runtime._sync_bindings()
    assert s.runtime._bound  # DEGRADED keeps going: data calls decide
    s.clock.advance(40)  # still down after 30 s: the supervisor restarts the connection
    s.runtime._manager.step()
    assert s.runtime._manager.state is ConnectionState.RECONNECTING
    s.runtime._sync_bindings()
    assert not s.runtime._bound and not monitor.is_ready()
    assert monitor.snapshot().analysis_state == InstrumentPhase.INACTIVE
    assert monitor.stored_candles == 900  # history is kept while we wait

    s.api.terminal = make_terminal(connected=True)
    s.api.init_results.clear()
    s.api.init_results.append(True)
    s.feeds[0].next_candle(steps=2)  # two candles passed while we were away
    s.clock.advance(5)
    for _ in range(6):
        s.runtime._manager.step()
        s.runtime._sync_bindings()
        if s.runtime._bound:
            break
        s.clock.advance(2)
    assert s.runtime._bound and monitor.is_ready()
    assert monitor.stored_candles == 902  # caught up through a fresh download
    states = [
        (e.old, e.new)
        for e in s.of(ConnectionStateChanged)
        if isinstance(e, ConnectionStateChanged)
    ]
    assert (ConnectionState.DEGRADED, ConnectionState.RECONNECTING) in states


def test_data_failures_on_every_instrument_make_the_supervisor_degrade_the_connection(
    db: Database,
) -> None:
    s = Setup(db)
    s.connect_and_bind()
    s.api.rates[s.feeds[0].broker] = None  # the terminal says "connected" but serves no data
    monitor = s.runtime.monitors["EURUSD"]
    for _ in range(3):
        monitor.probe_new_candle()
    s.runtime._manager.step()
    snap = s.runtime._manager.snapshot()
    assert snap.state is ConnectionState.DEGRADED and "EURUSD" in snap.detail


# ---------------------------------------------------------------------------- health and state


def test_health_report_describes_the_running_system(db: Database) -> None:
    s = multi_symbol_setup(db, ("EURUSD", "GBPUSD"))
    s.connect_and_bind()
    s.warm_ticks()
    s.next_minute()
    s.runtime.scheduler.step()
    s.drain()
    report = s.runtime.health_report()
    assert report.overall is HealthStatus.OK and report.messages == ()
    assert report.queue_capacity == s.settings.market.max_analysis_queue and report.queue_depth == 0
    assert report.thread_count >= 1 and report.rss_mb > 10 and report.cpu_percent >= 0
    assert report.instruments == {"EURUSD": HealthStatus.OK, "GBPUSD": HealthStatus.OK}
    assert report.analysis_ms_p50 is not None and report.analysis_ms_p95 is not None
    assert report.analysis_ms_p95 >= report.analysis_ms_p50 > 0
    assert report.mt5_response_ms is not None and report.workers_expected == 0  # not started yet


def test_health_report_names_every_problem(db: Database) -> None:
    s = multi_symbol_setup(db, ("EURUSD", "GBPUSD"))
    s.pretend_started()
    s.api.symbol_list = [x for x in s.api.symbol_list if x.name != "GBPUSDm"]
    s.connect_and_bind()
    s.runtime.guard.disable("Storage failure (disk full); signal publishing is disabled.")
    report = s.runtime.health_report()
    assert report.overall is HealthStatus.DEGRADED
    assert any(m.startswith("GBPUSD:") for m in report.messages)
    assert any("disk full" in m for m in report.messages)
    assert s.runtime._compute_state() is EngineState.DEGRADED


def test_health_is_failed_when_the_connection_needs_the_user(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    s.runtime._manager._discovery = FakeDiscovery([])  # no terminal installed
    s.runtime._manager.step()
    assert s.runtime._manager.state is ConnectionState.ERROR
    report = s.runtime.health_report()
    assert report.overall is HealthStatus.FAILED and "MetaTrader 5" in report.messages[0]
    assert s.runtime._compute_state() is EngineState.ERROR


def test_before_the_first_connection_health_is_unknown_not_degraded(db: Database) -> None:
    s = Setup(db)
    report = s.runtime.health_report()
    assert report.overall is HealthStatus.UNKNOWN and "DISCONNECTED" in report.messages[0]


def test_storage_and_connection_events_are_persisted(db: Database) -> None:
    s = Setup(db)
    s.connect_and_bind()
    conn = ConnectionEventRepository(db).recent()
    assert [c["new_state"] for c in reversed(conn)][-1] == "CONNECTED"
    s.bus.publish(
        ErrorOccurred(source="instrument.EURUSD", message="analysis failed", symbol="EURUSD")
    )
    s.bus.publish(ErrorOccurred(source="storage", message="disk full", fatal=True))
    rows = OperationalEventRepository(db).recent()
    assert {(r["severity"], r["source"]) for r in rows} == {
        ("ERROR", "instrument.EURUSD"),
        ("CRITICAL", "storage"),
    }


def test_state_changes_are_announced_once_each(db: Database) -> None:
    s = Setup(db)
    s.runtime._started = True
    s.runtime._refresh_state()
    s.runtime._refresh_state()
    s.connect_and_bind()
    s.runtime._refresh_state()
    changes = [
        (e.old, e.new) for e in s.of(EngineStateChanged) if isinstance(e, EngineStateChanged)
    ]
    assert changes == [
        (EngineState.STOPPED, EngineState.WAITING_FOR_MT5),
        (EngineState.WAITING_FOR_MT5, EngineState.RUNNING),
    ]


# ---------------------------------------------------------------------------- real threads: start / stop


def threads_named(prefix: str) -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith(prefix)]


def test_start_and_stop_manage_the_threads_and_are_idempotent(db: Database) -> None:
    api = FakeMt5Api(init_results=deque([False]))  # MT5 never comes up
    clock = ManualClock(datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC))
    bus = EventBus()
    events: list[Event] = []
    bus.subscribe(Event, events.append)
    runtime = track(
        EngineRuntime(
            AppSettings(), db, bus, clock, api, discovery=FakeDiscovery([EXE]), rng=random.Random(1)
        )
    )
    runtime.stop()  # never started: harmless
    runtime.start()
    runtime.start()  # second start is a no-op
    wait_until(lambda: runtime.state is EngineState.WAITING_FOR_MT5, what="waiting state")
    assert {t.name for t in threading.enumerate()} >= {"bb-mt5", "bb-scheduler", "bb-health"}
    wait_until(
        lambda: any(isinstance(e, HealthReportUpdated) for e in events), what="first health report"
    )
    began = time.monotonic()
    runtime.stop(timeout_s=5)
    runtime.stop(timeout_s=5)  # idempotent
    assert time.monotonic() - began < 3.0  # the supervisor's backoff sleep was interrupted
    assert runtime.state is EngineState.STOPPED
    assert not [
        t for t in threading.enumerate() if t.name in {"bb-mt5", "bb-scheduler", "bb-health"}
    ]
    assert api.shutdowns >= 1  # we detached from MT5
    states = [e.new for e in events if isinstance(e, EngineStateChanged)]
    assert (
        states[0] is EngineState.STARTING
        and EngineState.STOPPING in states
        and states[-1] is EngineState.STOPPED
    )


def test_stop_detaches_without_closing_a_terminal_we_did_not_start(db: Database) -> None:
    s = Setup(db)
    s.discovery.running = [(777, EXE)]  # the user's own, already running terminal
    s.runtime.start()
    wait_until(lambda: s.runtime._bound, what="bound instruments")
    s.runtime.stop(timeout_s=5)
    snap = s.runtime.connection()
    assert not snap.launched_by_us  # we reused it, so we never close it
    assert s.api.shutdowns >= 1 and s.runtime.state is EngineState.STOPPED


def test_start_purges_data_past_its_retention_period(db: Database) -> None:
    OperationalEventRepository(db).add("ERROR", "old", "ancient problem")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE operational_events SET occurred_at_utc = ?",
            ((datetime.now(UTC) - timedelta(days=60)).isoformat(),),
        )
    settings = AppSettings(data=DataSettings(diagnostics_retention_days=14))
    s = Setup(db, settings=settings)
    s.runtime.start()
    try:
        wait_until(
            lambda: not any(r["source"] == "old" for r in OperationalEventRepository(db).recent()),
            what="retention purge",
        )
    finally:
        s.runtime.stop(timeout_s=5)


def test_threads_stay_bounded_by_configuration(db: Database) -> None:
    s = Setup(
        db, settings=AppSettings(market=MarketSettings(instruments=["EURUSD"], worker_threads=2))
    )
    s.runtime.start()
    try:
        wait_until(lambda: s.runtime._bound, what="bound")
        for _ in range(3):
            s.warm_ticks()  # drives scheduler.step() from the test thread too; must not spawn threads
        assert len(threads_named("bb-analysis")) <= 2
        assert len(threads_named("bb-")) <= 3 + 2
    finally:
        s.runtime.stop(timeout_s=5)


# ---------------------------------------------------------------------------- everything real except MT5


@pytest.mark.slow
def test_end_to_end_in_real_time_with_every_thread_running(db: Database) -> None:
    """Start the runtime on the real clock against a wall-clock-driven feed and wait for a real boundary."""
    from binary_bot.core.clock import SystemClock

    feed = RealtimeFeed()
    bus = EventBus()
    events: list[Event] = []
    bus.subscribe(Event, events.append)
    runtime = track(
        EngineRuntime(
            AppSettings(market=MarketSettings(instruments=["EURUSD"])),
            db,
            bus,
            SystemClock(),
            feed,
            discovery=FakeDiscovery([EXE]),
        )
    )
    runtime.start()
    try:
        wait_until(lambda: runtime.state is EngineState.RUNNING, timeout=30, what="RUNNING state")
        wait_until(
            lambda: any(isinstance(e, AnalysisCompleted) for e in events),
            timeout=95,
            what="first analysis at a real minute boundary",
        )
        done = next(e for e in events if isinstance(e, AnalysisCompleted))
        assert isinstance(done, AnalysisCompleted)
        t = done.timing
        # measured, not assumed: detection happens shortly after the boundary (poll interval 0.2 s)
        assert 0.0 <= t.scheduler_delay_ms < 1500.0, t
        assert 0.0 < t.processing_ms < 1000.0, t
        assert t.finished_utc >= t.started_utc >= t.candle_detected_utc
        assert any(isinstance(e, InstrumentStatusUpdated) for e in events)
        snap = runtime.instrument_snapshots()["EURUSD"]
        assert snap.last_closed_candle_server is not None and snap.bid is not None
    finally:
        runtime.stop(timeout_s=10)
    assert runtime.state is EngineState.STOPPED


# ---------------------------------------------------------------------------- survival of unexpected errors


def test_the_supervisor_thread_survives_an_unexpected_error(db: Database) -> None:
    s = Setup(db)
    real_step = s.runtime._manager.step
    calls = {"n": 0}

    def flaky_step() -> float:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("supervisor bug")
        return real_step()

    s.runtime._manager.step = flaky_step  # type: ignore[method-assign]
    s.runtime.start()
    wait_until(
        lambda: any(
            isinstance(e, ErrorOccurred) and e.source == "mt5 supervisor" for e in s.events
        ),
        what="crash report",
    )
    s.runtime.retry_connection()  # wakes the supervisor out of its 5 s pause
    wait_until(lambda: s.runtime._bound, what="recovery after the crash")
    assert s.runtime.state is EngineState.RUNNING or s.runtime.state is EngineState.DEGRADED


def test_the_scheduler_thread_survives_an_unexpected_error(db: Database) -> None:
    s = Setup(db)
    real_step = s.runtime.scheduler.step
    calls = {"n": 0}

    def flaky_step() -> float:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("scheduler bug")
        return real_step()

    s.runtime.scheduler.step = flaky_step  # type: ignore[method-assign]
    s.runtime.start()
    try:
        wait_until(
            lambda: any(isinstance(e, ErrorOccurred) and e.source == "scheduler" for e in s.events),
            what="scheduler crash report",
        )
        wait_until(lambda: calls["n"] >= 2, timeout=5, what="scheduler to keep stepping")
    finally:
        s.runtime.stop(timeout_s=5)


def test_a_failing_health_report_is_reported_and_the_thread_continues(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = Setup(db)

    def broken() -> object:
        raise RuntimeError("psutil exploded")

    monkeypatch.setattr(s.runtime, "health_report", broken)
    s.runtime.start()
    try:
        wait_until(
            lambda: any(isinstance(e, ErrorOccurred) and e.source == "health" for e in s.events),
            what="health crash report",
        )
        assert s.runtime._threads["bb-health"].is_alive()
    finally:
        s.runtime.stop(timeout_s=5)


def test_a_failing_retention_purge_does_not_stop_the_supervisor(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    import binary_bot.services.runtime as module

    def broken(*args: object, **kwargs: object) -> dict[str, int]:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(module, "purge_expired", broken)
    s = Setup(db)
    s.runtime.start()
    wait_until(lambda: s.runtime._bound, what="binding after a failed purge")


def test_retry_connection_leaves_the_error_state_as_soon_as_the_problem_is_fixed(
    db: Database,
) -> None:
    s = Setup(db)
    s.discovery.installed = []  # MetaTrader 5 is not installed yet
    s.runtime.start()
    wait_until(lambda: s.runtime.state is EngineState.ERROR, what="ERROR state")
    assert "MetaTrader 5" in s.runtime.health_report().messages[0]
    s.discovery.installed = [EXE]  # the user installs it and presses "Retry"
    s.runtime.retry_connection()
    wait_until(lambda: s.runtime._bound, what="connected after retry")
    assert s.runtime.connection().state is ConnectionState.CONNECTED


def test_no_instrument_loading_its_history_keeps_the_engine_waiting(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    s.api.rates[s.feeds[0].broker] = None  # symbol resolves, but the terminal returns no candles
    s.connect_and_bind()
    failed = [
        e for e in s.of(StartupProgress) if isinstance(e, StartupProgress) and e.status == "FAILED"
    ]
    assert failed and failed[-1].step_index == 7 and "history" in failed[-1].detail
    assert not s.runtime._bound and s.runtime.state is not EngineState.RUNNING
    assert s.runtime._compute_state() is EngineState.WAITING_FOR_MT5
    snap = s.runtime.monitors["EURUSD"].snapshot()
    assert snap.health is HealthStatus.DEGRADED and "history load failed" in snap.health_detail


def test_a_dead_background_thread_is_a_failed_health_status(db: Database) -> None:
    s = Setup(db)
    s.pretend_started()
    s.runtime._threads["bb-fake"] = threading.Thread(
        target=lambda: None
    )  # never started => not alive
    report = s.runtime.health_report()
    assert report.overall is HealthStatus.FAILED
    assert "thread stopped unexpectedly" in " ".join(report.messages)
    assert report.workers_alive == 0 and report.workers_expected == 1


def test_stop_completes_even_if_detaching_from_mt5_raises(db: Database) -> None:
    s = Setup(db)
    s.runtime.start()
    wait_until(lambda: s.runtime._bound, what="bound")

    def boom() -> None:
        raise RuntimeError("shutdown exploded")

    s.runtime._manager.shutdown = boom  # type: ignore[method-assign]
    s.runtime.stop(timeout_s=5)
    assert s.runtime.state is EngineState.STOPPED


def test_a_storage_error_while_recording_an_event_never_reaches_the_publisher(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = Setup(db)

    def broken(self: OperationalEventRepository, *args: object, **kwargs: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(OperationalEventRepository, "add", broken)
    delivered = s.bus.publish(ErrorOccurred(source="x", message="y"))
    assert (
        delivered >= 1
    )  # both the recorder (which swallowed its own failure) and the test sink ran
