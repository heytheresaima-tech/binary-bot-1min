"""The live analysis runtime: wires MT5, the per-instrument monitors, the scheduler and diagnostics.

Threads (all daemon threads, count bounded by configuration):

* ``bb-mt5``        supervises the MT5 connection (``Mt5ConnectionManager.step`` loop), binds instruments
                    once connected and unbinds them when the terminal is lost;
* ``bb-scheduler``  candle-boundary scheduler (ticks, prepare, new-candle detection, dispatch);
* ``bb-health``     periodic health report;
* ``bb-analysis-N`` ``market.worker_threads`` workers that run the analyses.

The GUI thread never calls MT5: it only receives events from the bus. (That alone does not guarantee a
responsive window: the MetaTrader5 package very probably holds the GIL during its calls, see
docs/AUDIT_2026-12-08.md, finding F1.)

Start-up order:   storage and settings (bootstrap) -> engine components -> MT5 supervisor ->
                  symbol resolution -> history load -> scheduler armed.
Shutdown order:   stop accepting boundaries -> drain the workers -> stop diagnostics -> stop the
                  supervisor -> detach from MT5 (the terminal is closed only if configured AND started by
                  us) -> the owner closes the database.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from typing import Protocol

import psutil

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.clock import Clock, ClockDiagnostics, ServerClock
from binary_bot.core.enums import ConnectionState, EngineState, HealthStatus
from binary_bot.core.events import (
    AnalysisCompleted,
    ClockDiagnosticsUpdated,
    ConnectionStateChanged,
    EngineStateChanged,
    ErrorOccurred,
    HealthReport,
    HealthReportUpdated,
    InstrumentSnapshot,
    SignalPublished,
    StartupProgress,
)
from binary_bot.diagnostics.report import DiagnosticsInputs, Percentiles, TimingSummary
from binary_bot.diagnostics.stall import StallMonitor
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    ConnectionEventRepository,
    OperationalEventRepository,
    purge_expired,
)
from binary_bot.infrastructure.mt5.api import Mt5Api, Mt5Gateway
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot, Mt5ConnectionManager
from binary_bot.infrastructure.mt5.discovery import TerminalDiscovery
from binary_bot.infrastructure.mt5.market_data import MarketDataClient
from binary_bot.market.candles import CandleArrays
from binary_bot.services.instrument import InstrumentMonitor
from binary_bot.services.ledger import PublishGuard
from binary_bot.services.scheduler import CycleScheduler
from binary_bot.services.workers import BoundedWorkerPool, RollingStats

_log = logging.getLogger("binary_bot.runtime")

STARTUP_STEPS: tuple[str, ...] = (
    "Loading settings",
    "Starting logging",
    "Opening local database",
    "Preparing the analysis engine",
    "Connecting to MetaTrader 5",
    "Resolving instruments",
    "Loading candle history",
    "Arming the candle scheduler",
)
_STEP_ENGINE, _STEP_MT5, _STEP_SYMBOLS, _STEP_HISTORY, _STEP_SCHEDULER = 4, 5, 6, 7, 8
_REBIND_RETRY_S = 10.0
#: An instrument that could not be bound or could not load its history is tried again after 5 s, then
#: 10 s, 20 s, 40 s and every 60 s from there: right after a terminal start or after Market Watch gains a
#: symbol, the symbol list and the history are often still being synchronised.
_INSTRUMENT_RETRY_INITIAL_S = 5.0
_INSTRUMENT_RETRY_MAX_S = 60.0
_STATUS_INTERVAL_S = 1.0
_HEALTH_INTERVAL_S = 5.0
_MAX_SUPERVISOR_SLEEP_S = 30.0


class _ConnectionFeedback(Protocol):
    def report_data_failure(self, reason: str) -> None: ...

    def report_data_ok(self) -> None: ...


class DataHealthAggregator:
    """Forwards data failures to the connection supervisor only when EVERY instrument is failing.

    One symbol that the broker stopped serving must not make the application reconnect the whole
    terminal; all symbols failing together while the terminal claims to be connected does.
    """

    def __init__(self, feedback: _ConnectionFeedback, expected: Callable[[], int]) -> None:
        self._feedback = feedback
        self._expected = expected
        self._lock = threading.Lock()
        self._failing: dict[str, str] = {}

    def report_ok(self, symbol: str) -> None:
        with self._lock:
            self._failing.pop(symbol, None)
            self._sync()

    def report_failure(self, symbol: str, reason: str) -> None:
        with self._lock:
            self._failing[symbol] = reason
            self._sync()

    def _sync(self) -> None:
        expected = self._expected()
        if expected > 0 and len(self._failing) >= expected:
            self._feedback.report_data_failure(
                "; ".join(f"{symbol}: {reason}" for symbol, reason in sorted(self._failing.items()))
            )
        else:
            self._feedback.report_data_ok()


class EngineRuntime:
    def __init__(
        self,
        settings: AppSettings,
        db: Database,
        bus: EventBus,
        clock: Clock,
        api: Mt5Api,
        *,
        discovery: TerminalDiscovery | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._settings = settings
        self._db = db
        self._bus = bus
        self._clock = clock
        self._lifecycle = threading.Lock()
        self._started = False
        self._started_at: float | None = None  # time.monotonic() of start()
        self._stopping = False
        self._bound = False
        self._ever_connected = False
        self._next_bind_at = 0.0
        self._retry_attempts: dict[str, int] = {}
        self._retry_at: dict[str, float] = {}
        self._state = EngineState.STOPPED
        self._stop = threading.Event()
        self._poke = threading.Event()
        self._threads: dict[str, threading.Thread] = {}
        self._unsubscribe: list[Callable[[], None]] = []
        self._stats = RollingStats()
        self._delay_stats = RollingStats()
        self._latency_stats = RollingStats()
        self._publication_stats = RollingStats()
        self._analyses = 0
        self._signals_published = 0
        self._process = psutil.Process()
        self._process.cpu_percent(interval=None)  # prime the counter
        self.guard = PublishGuard()

        self._gateway = Mt5Gateway(api)
        # Heartbeat that measures how long ALL Python threads were frozen and names the MT5 call running then.
        self._stalls = StallMonitor(correlate=self._gateway.calls_overlapping)
        self.server_clock = ServerClock(clock)
        self._client = MarketDataClient(self._gateway, clock)
        self._manager = Mt5ConnectionManager(
            self._gateway,
            settings.terminal,
            discovery or TerminalDiscovery(),
            clock,
            listener=self._on_connection_change,
            rng=rng,
        )
        self._aggregator = DataHealthAggregator(self._manager, self._ready_count)
        self._monitors: dict[str, InstrumentMonitor] = {
            symbol: InstrumentMonitor(
                symbol,
                settings=settings,
                client=self._client,
                server_clock=self.server_clock,
                clock=clock,
                db=db,
                bus=bus,
                guard=self.guard,
                data_health=self._aggregator,
            )
            for symbol in settings.market.instruments
        }
        self._pool = BoundedWorkerPool(
            settings.market.worker_threads, settings.market.max_analysis_queue
        )
        self._scheduler = CycleScheduler(
            list(self._monitors.values()),
            self._dispatch,
            clock,
            tick_interval_s=settings.market.poll_interval_seconds,
            boundary_poll_s=min(
                settings.market.boundary_poll_interval_ms / 1000.0,
                settings.market.poll_interval_seconds,
            ),
            on_failure=self._on_instrument_failure,
        )
        self._last_status_at = 0.0
        self._connection_events = ConnectionEventRepository(db)
        self._operational_events = OperationalEventRepository(db)
        self._attach_handlers()

    def _attach_handlers(self) -> None:
        """Subscribe the runtime's own bookkeeping (timing statistics, error storage) once."""
        if self._unsubscribe:
            return
        self._unsubscribe = [
            self._bus.subscribe(AnalysisCompleted, self._on_analysis),
            self._bus.subscribe(SignalPublished, self._on_signal),
            self._bus.subscribe(ErrorOccurred, self._on_error),
        ]

    # ------------------------------------------------------------------ public queries
    @property
    def state(self) -> EngineState:
        return self._state

    @property
    def monitors(self) -> dict[str, InstrumentMonitor]:
        return dict(self._monitors)

    @property
    def scheduler(self) -> CycleScheduler:
        return self._scheduler

    @property
    def pool(self) -> BoundedWorkerPool:
        return self._pool

    def connection(self) -> ConnectionSnapshot:
        return self._manager.snapshot()

    def instrument_snapshots(self) -> dict[str, InstrumentSnapshot]:
        return {symbol: m.snapshot() for symbol, m in self._monitors.items()}

    def clock_diagnostics(self) -> ClockDiagnostics:
        return self.server_clock.diagnostics()

    def candles(self, symbol: str) -> CandleArrays:
        """Closed M1 candles of one instrument (an immutable snapshot, safe to read from any thread)."""
        monitor = self._monitors.get(symbol)
        return CandleArrays.empty() if monitor is None else monitor.candles()

    def retry_connection(self) -> None:
        """User action: leave the ERROR state now instead of waiting for the next automatic retry."""
        self._manager.retry_now()
        self._next_bind_at = 0.0
        self._poke.set()

    def _ready_count(self) -> int:
        return sum(1 for m in self._monitors.values() if m.is_ready())

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        with self._lifecycle:
            if self._started:
                return
            self._started = True
            self._started_at = time.monotonic()
            self._stopping = False
            self._stop.clear()
            self._poke.clear()
        self._progress(_STEP_ENGINE, "OK", f"{len(self._monitors)} instrument(s) prepared")
        self._attach_handlers()
        self._stalls.start()
        self._set_state(EngineState.STARTING, "starting")
        self._progress(_STEP_MT5, "RUNNING", "searching for the MetaTrader 5 terminal")
        for name, target in (
            ("bb-mt5", self._supervise),
            ("bb-scheduler", self._run_scheduler),
            ("bb-health", self._run_health),
        ):
            thread = threading.Thread(target=target, name=name, daemon=True)
            self._threads[name] = thread
            thread.start()
        self._refresh_state()

    def stop(self, timeout_s: float = 10.0) -> None:
        with self._lifecycle:
            if not self._started or self._stopping:
                return
            self._stopping = True
        self._set_state(EngineState.STOPPING, "stopping")
        deadline = time.monotonic() + timeout_s
        self._stop.set()
        self._poke.set()
        self._join("bb-scheduler", deadline)  # 1. no new boundaries
        if not self._pool.shutdown(timeout_s=max(0.1, deadline - time.monotonic())):  # 2. drain
            _log.warning("analysis workers still busy at shutdown; abandoning them")
        self._join("bb-health", deadline)  # 3. diagnostics
        self._join("bb-mt5", deadline)  # 4. supervisor
        try:  # 5. detach from MT5 (closes the terminal only if configured and started by us)
            self._manager.shutdown()
        except Exception:
            _log.warning("MT5 shutdown raised", exc_info=True)
        self._stalls.stop()
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        with self._lifecycle:
            self._started = False
            self._bound = False
        self._set_state(EngineState.STOPPED, "stopped")

    def _join(self, name: str, deadline: float) -> None:
        thread = self._threads.get(name)
        if thread is None:
            return
        thread.join(timeout=max(0.1, deadline - time.monotonic()))
        if thread.is_alive():
            _log.warning("thread %s did not stop in time; abandoning it (daemon thread)", name)

    # ------------------------------------------------------------------ MT5 supervision thread
    def _supervise(self) -> None:
        self._housekeeping()
        while not self._stop.is_set():
            try:
                delay = self._manager.step()
                self._sync_bindings()
                self._refresh_state()
            except Exception as exc:  # the supervisor must survive anything
                delay = 5.0
                self._report_crash("mt5 supervisor", exc)
            self._poke.wait(min(max(delay, 0.05), _MAX_SUPERVISOR_SLEEP_S))
            self._poke.clear()

    def _housekeeping(self) -> None:
        try:
            deleted = purge_expired(self._db, self._settings.data)
            if any(deleted.values()):
                _log.info("retention purge removed %s", deleted)
        except Exception:
            _log.warning("retention purge failed", exc_info=True)

    def _sync_bindings(self) -> None:
        state = self._manager.state
        if state is ConnectionState.CONNECTED:
            self._ever_connected = True
            if not self._bound and time.monotonic() >= self._next_bind_at:
                self._bind_instruments()
            elif self._bound:
                self._retry_unready_instruments()
        elif self._bound and state in (
            ConnectionState.RECONNECTING,
            ConnectionState.ERROR,
            ConnectionState.DISCONNECTED,
            ConnectionState.DISCOVERING,
            ConnectionState.STARTING_TERMINAL,
            ConnectionState.CONNECTING,
        ):
            self._unbind(f"MetaTrader 5 connection lost ({state.value}).")

    def _bind_instruments(self) -> None:
        """Resolve broker symbols and download history; one failing instrument never blocks the rest."""
        self._progress(_STEP_SYMBOLS, "RUNNING", "mapping instruments to broker symbols")
        try:
            resolutions = self._client.resolve_symbols(
                list(self._monitors), self._settings.market.symbol_overrides
            )
        except Exception as exc:
            self._progress(_STEP_SYMBOLS, "FAILED", str(exc))
            self._next_bind_at = time.monotonic() + _REBIND_RETRY_S
            return
        for symbol, monitor in self._monitors.items():
            res = resolutions.get(symbol)
            if res is None or not res.ok:
                monitor.mark_unavailable(res.message if res else f"{symbol} could not be resolved.")
            elif res.ambiguous:
                monitor.mark_unavailable(
                    f"{res.message} Several broker symbols match; choose one in Settings."
                )
            else:
                self._bind_one(monitor, res.logical, res.broker_symbol or "")
        self._progress(
            _STEP_SYMBOLS, "OK", f"{self._count_bound()} of {len(self._monitors)} mapped"
        )
        self._progress(_STEP_HISTORY, "RUNNING", "downloading M1 history")
        loaded = 0
        for monitor in self._monitors.values():
            if monitor.broker_symbol is None:
                continue
            try:
                monitor.load_history()
                loaded += 1
            except Exception as exc:  # already recorded by the monitor
                _log.warning("history load failed for %s: %s", monitor.symbol, exc)
        if loaded == 0:
            self._progress(_STEP_HISTORY, "FAILED", "no instrument could load its history")
            self._next_bind_at = time.monotonic() + _REBIND_RETRY_S
            return
        self._progress(_STEP_HISTORY, "OK", f"{loaded} instrument(s) loaded")
        self._bound = True
        self._retry_attempts.clear()
        self._retry_at.clear()
        for monitor in self._monitors.values():
            if not monitor.is_ready():
                self._schedule_retry(monitor.symbol)
        self._progress(_STEP_SCHEDULER, "OK", "waiting for the next candle boundary")

    def _bind_one(self, monitor: InstrumentMonitor, logical: str, broker_symbol: str) -> None:
        try:
            monitor.bind(self._client.symbol_spec(logical, broker_symbol))
        except Exception as exc:
            monitor.mark_unavailable(f"{type(exc).__name__}: {exc}")

    def _count_bound(self) -> int:
        return sum(1 for m in self._monitors.values() if m.broker_symbol is not None)

    def _unbind(self, reason: str) -> None:
        self._bound = False
        self._retry_attempts.clear()  # a full re-bind follows the reconnect
        self._retry_at.clear()
        for monitor in self._monitors.values():
            if monitor.broker_symbol is not None:
                monitor.suspend(reason)

    # ------------------------------------------------------------------ late binding of instruments
    def _schedule_retry(self, symbol: str) -> None:
        attempts = self._retry_attempts.get(symbol, 0)
        delay = min(_INSTRUMENT_RETRY_MAX_S, _INSTRUMENT_RETRY_INITIAL_S * 2.0**attempts)
        self._retry_attempts[symbol] = attempts + 1
        self._retry_at[symbol] = self._clock.monotonic() + delay

    def _retry_unready_instruments(self) -> None:
        """Give instruments that are not usable yet another chance, without touching the working ones.

        A broker symbol can be missing from the first symbol list, and the history of a symbol that was
        just added to Market Watch can still be downloading. Neither is permanent, so waiting for a
        reconnect or a restart (the only other way to bind again) would leave the instrument dead for
        no reason. Each retry resolves all due instruments with ONE symbol-list request.
        """
        now = self._clock.monotonic()
        due = [
            m
            for m in self._monitors.values()
            if not m.is_ready() and self._retry_at.get(m.symbol, 0.0) <= now
        ]
        if not due:
            return
        try:
            resolutions = self._client.resolve_symbols(
                [m.symbol for m in due], self._settings.market.symbol_overrides
            )
        except Exception as exc:
            _log.info("retrying %s: %s", ", ".join(m.symbol for m in due), exc)
            for monitor in due:
                self._schedule_retry(monitor.symbol)
            return
        for monitor in due:
            res = resolutions.get(monitor.symbol)
            if res is None or not res.ok:
                monitor.mark_unavailable(
                    res.message if res else f"{monitor.symbol} could not be resolved."
                )
            elif res.ambiguous:
                monitor.mark_unavailable(
                    f"{res.message} Several broker symbols match; choose one in Settings."
                )
            else:
                self._bind_one(monitor, res.logical, res.broker_symbol or "")
                if monitor.broker_symbol is not None:
                    try:
                        monitor.load_history()
                    except Exception as exc:  # already recorded by the monitor
                        _log.info("history of %s still not available: %s", monitor.symbol, exc)
            if monitor.is_ready():
                _log.info(
                    "%s is now ready (bound on retry %d)",
                    monitor.symbol,
                    self._retry_attempts.get(monitor.symbol, 0),
                )
                self._retry_attempts.pop(monitor.symbol, None)
                self._retry_at.pop(monitor.symbol, None)
            else:
                self._schedule_retry(monitor.symbol)

    # ------------------------------------------------------------------ scheduler thread
    def _run_scheduler(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self._scheduler.step()
                self._publish_statuses_if_due()
            except Exception as exc:
                delay = 1.0
                self._report_crash("scheduler", exc)
            self._stop.wait(delay)

    def _dispatch(self, symbol: str, job: Callable[[], object]) -> bool:
        return self._pool.submit(job)

    def _publish_statuses_if_due(self) -> None:
        now = time.monotonic()
        if now - self._last_status_at < _STATUS_INTERVAL_S:
            return
        self._last_status_at = now
        for monitor in self._monitors.values():
            monitor.publish_status()
        self._bus.publish(ClockDiagnosticsUpdated(diagnostics=self.server_clock.diagnostics()))

    def _on_instrument_failure(self, symbol: str, action: str, exc: BaseException) -> None:
        self._bus.publish(
            ErrorOccurred(
                source=f"instrument.{symbol}",
                message=f"{action} failed: {type(exc).__name__}: {exc}",
                symbol=symbol,
            )
        )

    # ------------------------------------------------------------------ health thread
    def _run_health(self) -> None:
        while not self._stop.is_set():
            try:
                self._refresh_state()
                self._bus.publish(HealthReportUpdated(report=self.health_report()))
            except Exception as exc:
                self._report_crash("health", exc)
            self._stop.wait(_HEALTH_INTERVAL_S)

    def health_report(self) -> HealthReport:
        snaps = self.instrument_snapshots()
        conn = self._manager.snapshot()
        messages: list[str] = []
        overall = HealthStatus.OK
        if conn.state is ConnectionState.ERROR:
            overall = HealthStatus.FAILED
            messages.append(f"MetaTrader 5: {conn.reason} - {conn.detail}")
        elif conn.state is not ConnectionState.CONNECTED:
            overall = HealthStatus.UNKNOWN if not self._ever_connected else HealthStatus.DEGRADED
            messages.append(f"MetaTrader 5 is {conn.state.value} ({conn.reason}).")
        for symbol, snap in snaps.items():
            if snap.health in (HealthStatus.DEGRADED, HealthStatus.FAILED):
                messages.append(f"{symbol}: {snap.health_detail}")
                overall = _worst(overall, HealthStatus.DEGRADED)
        if not self.guard.allowed:
            messages.append(self.guard.reason or "Signal publishing is disabled.")
            overall = _worst(overall, HealthStatus.DEGRADED)
        alive = sum(1 for t in self._threads.values() if t.is_alive())
        expected = len(self._threads) if self._started else 0
        if self._started and alive < expected:
            messages.append("A background thread stopped unexpectedly.")
            overall = HealthStatus.FAILED
        stats = self._gateway.stats()
        return HealthReport(
            overall=overall,
            cpu_percent=self._process.cpu_percent(interval=None),
            rss_mb=self._process.memory_info().rss / (1024 * 1024),
            thread_count=threading.active_count(),
            queue_depth=self._pool.outstanding,
            queue_capacity=self._pool.capacity,
            mt5_response_ms=stats.ewma_latency_ms,
            analysis_ms_p50=self._stats.percentile(50),
            analysis_ms_p95=self._stats.percentile(95),
            instruments={s: snap.health for s, snap in snaps.items()},
            workers_alive=alive,
            workers_expected=expected,
            messages=tuple(messages),
        )

    # ------------------------------------------------------------------ diagnostics
    @staticmethod
    def _percentiles(stats: RollingStats) -> Percentiles:
        return Percentiles(len(stats), stats.percentile(50), stats.percentile(95), stats.maximum())

    def diagnostics_inputs(
        self, *, mode: str, duration_s: float | None = None
    ) -> DiagnosticsInputs:
        """Everything the exportable diagnostics report is built from (plain data, no secrets).

        ``duration_s`` is how long the evidence covers; by default the time since the engine started.
        """
        settings = self._settings
        if duration_s is None and self._started_at is not None:
            duration_s = time.monotonic() - self._started_at
        return DiagnosticsInputs(
            mode=mode,
            duration_s=duration_s,
            connection=self._manager.snapshot(),
            clock=self.server_clock.diagnostics(),
            instruments=tuple(m.diagnostics() for m in self._monitors.values()),
            candles={symbol: m.candles() for symbol, m in self._monitors.items()},
            gateway=self._gateway.stats(),
            timing=TimingSummary(
                analyses=self._analyses,
                published_signals=self._signals_published,
                processing_ms=self._percentiles(self._stats),
                scheduler_delay_ms=self._percentiles(self._delay_stats),
                data_latency_ms=self._percentiles(self._latency_stats),
                publication_latency_ms=self._percentiles(self._publication_stats),
            ),
            # The whole run, not the last minute: a freeze at start-up must not age out of the evidence.
            stalls=self._stalls.summary(window_s=None),
            health=self.health_report(),
            connection_events=tuple(self._connection_events.recent(30)),
            operational_events=tuple(self._operational_events.recent(50)),
            settings={
                "instruments": list(settings.market.instruments),
                "history_bars": settings.market.history_bars,
                "min_history_bars": settings.filters.min_history_bars,
                "tick_limit_s": settings.filters.max_tick_age_seconds,
                "boundary_limit_s": settings.filters.max_publication_latency_ms / 1000.0,
                "auto_launch": settings.terminal.auto_launch,
                "terminal_path_configured": settings.terminal.terminal_path is not None,
                "close_terminal_on_exit": settings.terminal.close_terminal_on_exit,
                "connect_timeout_s": settings.terminal.connect_timeout_seconds,
                "symbol_overrides_for": sorted(settings.market.symbol_overrides),
                "worker_threads": settings.market.worker_threads,
            },
        )

    # ------------------------------------------------------------------ event handlers
    def _on_analysis(self, event: AnalysisCompleted) -> None:
        self._stats.add(event.timing.processing_ms)
        self._delay_stats.add(event.timing.scheduler_delay_ms)
        if event.timing.data_latency_ms is not None:
            self._latency_stats.add(event.timing.data_latency_ms)
        self._analyses += 1

    def _on_signal(self, event: SignalPublished) -> None:
        self._signals_published += 1
        if event.signal.publication_latency_ms is not None:
            self._publication_stats.add(event.signal.publication_latency_ms)

    def _on_error(self, event: ErrorOccurred) -> None:
        try:
            self._operational_events.add(
                "CRITICAL" if event.fatal else "ERROR",
                event.source,
                event.message,
                symbol=event.symbol,
            )
        except Exception:
            _log.warning("could not store operational event", exc_info=True)

    def _on_connection_change(
        self, old: ConnectionState, new: ConnectionState, reason: str, detail: str
    ) -> None:
        try:
            self._connection_events.add(old.value, new.value, reason, detail)
        except Exception:
            _log.warning("could not store connection event", exc_info=True)
        self._bus.publish(ConnectionStateChanged(old=old, new=new, reason=reason, detail=detail))
        if new is ConnectionState.CONNECTED:
            self._progress(_STEP_MT5, "OK", detail or "connected")
        elif new is ConnectionState.ERROR:
            self._progress(_STEP_MT5, "FAILED", f"{reason}: {detail}")
        self._refresh_state()

    # ------------------------------------------------------------------ state
    def _compute_state(self) -> EngineState:
        if self._stopping:
            return EngineState.STOPPING
        if not self._started:
            return EngineState.STOPPED
        conn = self._manager.state
        if conn is ConnectionState.ERROR:
            return EngineState.ERROR
        if not self._bound:
            return EngineState.WAITING_FOR_MT5
        if conn is not ConnectionState.CONNECTED or not self.guard.allowed:
            return EngineState.DEGRADED
        for monitor in self._monitors.values():
            if monitor.snapshot().health in (HealthStatus.DEGRADED, HealthStatus.FAILED):
                return EngineState.DEGRADED
        return EngineState.RUNNING

    def _refresh_state(self) -> None:
        self._set_state(self._compute_state(), "")

    def _set_state(self, new: EngineState, message: str) -> None:
        with self._lifecycle:
            old = self._state
            if old is new:
                return
            self._state = new
        self._bus.publish(EngineStateChanged(old=old, new=new, message=message))

    def _progress(self, step: int, status: str, detail: str = "") -> None:
        self._bus.publish(
            StartupProgress(
                step_index=step,
                step_total=len(STARTUP_STEPS),
                step_name=STARTUP_STEPS[step - 1],
                status=status,
                detail=detail,
            )
        )

    def _report_crash(self, where: str, exc: BaseException) -> None:
        _log.exception("unexpected error in %s", where)
        self._bus.publish(
            ErrorOccurred(source=where, message=f"{type(exc).__name__}: {exc}", fatal=False)
        )


def _worst(a: HealthStatus, b: HealthStatus) -> HealthStatus:
    order = (HealthStatus.OK, HealthStatus.UNKNOWN, HealthStatus.DEGRADED, HealthStatus.FAILED)
    return max(a, b, key=order.index)
