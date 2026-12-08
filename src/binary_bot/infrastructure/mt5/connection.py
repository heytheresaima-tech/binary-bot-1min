"""MT5 connection supervisor - an explicit, testable state machine.

    DISCONNECTED -> DISCOVERING -> (STARTING_TERMINAL) -> CONNECTING -> CONNECTED
                                                              |            |
                                                         DEGRADED <--------+
                                                              |
                                                        RECONNECTING (bounded exponential backoff)
                                                              |
                                  ERROR (needs the user: terminal missing, bad path, login required)

`step()` performs one supervisory iteration and returns how many seconds to wait before the next
one, so a thread loop is just ``while not stop.wait(manager.step()): pass`` and tests can drive the
machine deterministically with a fake clock/API.

Safety rules implemented here:
  * a running terminal is reused (its own path is passed to ``initialize``) - never a second copy;
  * a terminal is launched only when none is running and ``auto_launch`` is enabled;
  * the user's terminal is never terminated unless ``close_terminal_on_exit`` is set AND this
    application started that very process;
  * credentials are never read, stored or passed (the terminal's own saved login is used).
"""

from __future__ import annotations

import logging
import random
import threading
from collections.abc import Callable
from dataclasses import dataclass

import psutil

from binary_bot.configuration.settings import TerminalSettings
from binary_bot.core.clock import Clock
from binary_bot.core.enums import ConnectionState
from binary_bot.core.exceptions import MT5Error, MT5NotAvailableError
from binary_bot.infrastructure.mt5.api import Mt5Api
from binary_bot.infrastructure.mt5.discovery import TerminalCandidate, TerminalDiscovery
from binary_bot.infrastructure.mt5.types import TerminalStatus

_log = logging.getLogger("binary_bot.mt5.connection")

# MT5 last_error() codes that mean "the user has to act"; retrying cannot fix them.
_FATAL_CODES = {
    -2: "invalid path or parameters",
    -6: "authorization failed - log in inside MetaTrader 5",
}
_RECONNECT_DEGRADED_AFTER_S = 30.0
_RECOVER_CHECKS = 2
_ERROR_RETRY_S = 15.0


@dataclass(frozen=True, slots=True)
class ConnectionSnapshot:
    state: ConnectionState
    reason: str
    detail: str
    terminal_path: str | None
    terminal: TerminalStatus | None
    attempt: int
    launched_by_us: bool
    reused_running_terminal: bool
    #: Something the user should know although the connection works, e.g. the terminal path set in
    #: Settings does not exist and another terminal is used instead (empty when there is nothing to say).
    notice: str = ""


StateListener = Callable[[ConnectionState, ConnectionState, str, str], None]


class Mt5ConnectionManager:
    def __init__(
        self,
        api: Mt5Api,
        settings: TerminalSettings,
        discovery: TerminalDiscovery,
        clock: Clock,
        *,
        listener: StateListener | None = None,
        rng: random.Random | None = None,
        wait_for_broker_s: float | None = None,
    ) -> None:
        self._api = api
        self._cfg = settings
        self._discovery = discovery
        self._clock = clock
        self._listener = listener
        self._rng = rng or random.Random()  # noqa: S311 - jitter only, not security-relevant
        self._wait_broker_s = (
            float(settings.connect_timeout_seconds)
            if wait_for_broker_s is None
            else wait_for_broker_s
        )
        self._lock = threading.RLock()
        self._state = ConnectionState.DISCONNECTED
        self._reason = "not started"
        self._detail = ""
        self._path: str | None = None
        self._terminal: TerminalStatus | None = None
        self._attempt = 0
        self._launched_by_us = False
        self._launched_pids: set[int] = set()
        self._reused = False
        self._degraded_since: float | None = None
        self._healthy_streak = 0
        self._stopped = False
        self._data_failure: str | None = None
        self._broker_wait_started: float | None = None
        self._initialized = False
        self._notice = ""

    # ------------------------------------------------------------------ queries
    @property
    def state(self) -> ConnectionState:
        with self._lock:
            return self._state

    @property
    def usable(self) -> bool:
        """Data calls are allowed (CONNECTED, or DEGRADED while the terminal still answers)."""
        return self.state in (ConnectionState.CONNECTED, ConnectionState.DEGRADED)

    def snapshot(self) -> ConnectionSnapshot:
        with self._lock:
            return ConnectionSnapshot(
                self._state, self._reason, self._detail, self._path, self._terminal,
                self._attempt, self._launched_by_us, self._reused, self._notice,
            )  # fmt: skip

    def backoff_delay(self, attempt: int) -> float:
        """Bounded exponential backoff with +-20 % jitter: initial * 2^(attempt-1), capped."""
        base = min(
            self._cfg.reconnect_max_seconds,
            self._cfg.reconnect_initial_seconds * 2 ** max(0, attempt - 1),
        )
        return float(
            min(self._cfg.reconnect_max_seconds, base * (1.0 + self._rng.uniform(-0.2, 0.2)))
        )

    # ------------------------------------------------------------------ feedback from data layer
    def report_data_failure(self, reason: str) -> None:
        """Called when data requests keep failing although the terminal looked healthy."""
        with self._lock:
            self._data_failure = reason

    def report_data_ok(self) -> None:
        with self._lock:
            self._data_failure = None

    # ------------------------------------------------------------------ state machine
    def _set(self, new: ConnectionState, reason: str, detail: str = "") -> None:
        with self._lock:
            old = self._state
            self._reason, self._detail = reason, detail
            if new is old:
                return
            self._state = new
        _log.info("MT5 state %s -> %s (%s) %s", old.value, new.value, reason, detail)
        if self._listener is not None:
            try:
                self._listener(old, new, reason, detail)
            except Exception:
                _log.exception("connection listener failed")

    def step(self) -> float:
        """One supervisory iteration; returns seconds until the next call."""
        with self._lock:
            if self._stopped:
                return 3600.0
            state = self._state
            initialized = self._initialized
        try:
            if state in (ConnectionState.CONNECTED, ConnectionState.DEGRADED):
                return self._monitor()
            if state is ConnectionState.CONNECTING and initialized:
                return self._after_initialize()  # initialize() succeeded; waiting for the broker
            return self._attempt_connect()
        except MT5NotAvailableError as exc:
            self._set(ConnectionState.ERROR, "mt5_package_unavailable", str(exc))
            return 3600.0  # nothing a retry can fix
        except MT5Error as exc:
            return self._failed(f"{exc}", fatal=False)
        except Exception as exc:
            _log.exception("unexpected error in MT5 supervisor")
            return self._failed(f"unexpected {type(exc).__name__}: {exc}", fatal=False)

    def retry_now(self) -> None:
        """User-triggered retry from ERROR."""
        with self._lock:
            self._attempt = 0
            if self._state is ConnectionState.ERROR:
                self._state = ConnectionState.DISCONNECTED

    # -- connecting
    def _attempt_connect(self) -> float:
        with self._lock:
            state, attempt = self._state, self._attempt
            self._initialized = False
            self._notice = ""  # each attempt decides afresh whether there is something to say
        if state is ConnectionState.DISCONNECTED:
            self._set(ConnectionState.DISCOVERING, "discovering terminal")
        elif state is not ConnectionState.ERROR:  # ERROR stays ERROR until something changes
            self._set(ConnectionState.RECONNECTING, f"reconnect attempt {attempt + 1}")
        result = self._discovery.discover(self._cfg.terminal_path)
        if result.manual_error and not result.candidates:
            return self._to_error("terminal_not_found", result.manual_error)
        manual = next((c for c in result.candidates if c.source == "manual"), None)
        if result.unreadable_pids and not result.running and manual is None:
            # A terminal IS running, but we cannot tell which installation it is. Guessing one and
            # launching it would start a second copy next to the user's own terminal.
            return self._to_error(
                "terminal_path_unreadable",
                "A MetaTrader 5 terminal is running, but Windows does not let this application read "
                "where it is installed (it was probably started as administrator). Nothing was "
                "launched, to avoid a second copy. Start both programs at the same privilege level "
                "(both normal, or both as administrator), or set the terminal path in Settings.",
            )
        chosen: TerminalCandidate | None = manual or (
            result.running[0] if result.running else result.best
        )
        if chosen is None:
            return self._to_error(
                "terminal_not_found",
                "No MetaTrader 5 terminal found. Install MetaTrader 5 or set its path in Settings.",
            )
        if result.manual_error:
            _log.warning("%s - using %s instead", result.manual_error, chosen.path)
            # The fallback is deliberate (an invalid override must not leave the user without data), but
            # the user chose a path and is using a different terminal: say so where they will see it.
            with self._lock:
                self._notice = (
                    f"{result.manual_error}. Using {chosen.path} instead. "
                    "Fix or clear the terminal path in Settings."
                )
        running = chosen.running_pid is not None
        if not running and not self._cfg.auto_launch:
            return self._to_error(
                "terminal_not_running",
                "MetaTrader 5 is not running and auto-launch is disabled. Start the terminal "
                "or enable auto-launch in Settings.",
            )
        before = {c.running_pid for c in self._discovery.running_terminals() if c.running_pid}
        with self._lock:
            self._path = chosen.path
            self._reused = running
        if running:
            self._set(ConnectionState.CONNECTING, "attaching to running terminal", chosen.path)
        else:
            self._set(ConnectionState.STARTING_TERMINAL, "launching terminal", chosen.path)
        ok = self._api.initialize(
            chosen.path, timeout_ms=int(self._cfg.connect_timeout_seconds * 1000)
        )
        if not ok:
            code, text = self._api.last_error()
            fatal_reason = _FATAL_CODES.get(code)
            if fatal_reason:
                return self._to_error(
                    "initialize_failed", f"{fatal_reason} (MT5 error {code}: {text})"
                )
            return self._failed(f"initialize failed (MT5 error {code}: {text})", fatal=False)
        with self._lock:
            self._initialized = True
        if not running:
            after = {c.running_pid for c in self._discovery.running_terminals() if c.running_pid}
            with self._lock:
                self._launched_pids = {p for p in after if p not in before}
                self._launched_by_us = bool(self._launched_pids)
        self._set(ConnectionState.CONNECTING, "waiting for broker connection", chosen.path)
        return self._after_initialize()

    def _after_initialize(self) -> float:
        info = self._api.terminal_info()
        if info is None:
            return self._failed("terminal_info unavailable after initialize", fatal=False)
        with self._lock:
            self._terminal = info
        if info.connected:
            return self._connected()
        now = self._clock.monotonic()
        with self._lock:
            if self._broker_wait_started is None:
                self._broker_wait_started = now
            waited = now - self._broker_wait_started
        if waited >= self._wait_broker_s:
            self._set(
                ConnectionState.DEGRADED,
                "broker_disconnected",
                "The terminal is running but not connected to the broker. Log in inside MetaTrader 5.",
            )
            with self._lock:
                self._degraded_since = now
            return self._cfg.health_check_interval_seconds
        return 1.0

    def _connected(self) -> float:
        with self._lock:
            self._attempt = 0
            self._degraded_since = None
            self._healthy_streak = 0
            self._broker_wait_started = None
        self._set(ConnectionState.CONNECTED, "connected", self._path or "")
        return self._cfg.health_check_interval_seconds

    # -- monitoring
    def _monitor(self) -> float:
        info = self._api.terminal_info()
        problem: str | None = None
        if info is None:
            problem = "terminal_info unavailable"
        elif not info.connected:
            problem = "terminal disconnected from broker"
        else:
            with self._lock:
                self._terminal = info
                problem = self._data_failure
        now = self._clock.monotonic()
        if problem is None:
            with self._lock:
                self._healthy_streak += 1
                streak = self._healthy_streak
                state = self._state
            if state is ConnectionState.DEGRADED and streak >= _RECOVER_CHECKS:
                self._connected()
            return self._cfg.health_check_interval_seconds
        with self._lock:
            self._healthy_streak = 0
            if self._degraded_since is None:
                self._degraded_since = now
            degraded_for = now - self._degraded_since
        if degraded_for >= _RECONNECT_DEGRADED_AFTER_S:
            return self._start_reconnect(problem)
        self._set(ConnectionState.DEGRADED, "degraded", problem)
        return min(self._cfg.health_check_interval_seconds, 2.0)

    def _start_reconnect(self, problem: str) -> float:
        try:
            self._api.shutdown()
        except MT5Error:
            _log.warning("shutdown before reconnect failed", exc_info=True)
        with self._lock:
            self._attempt += 1
            attempt = self._attempt
            self._degraded_since = None
            self._data_failure = None
            self._initialized = False
        self._set(ConnectionState.RECONNECTING, "reconnecting", problem)
        return self.backoff_delay(attempt)

    def _failed(self, detail: str, *, fatal: bool) -> float:
        with self._lock:
            self._attempt += 1
            attempt = self._attempt
            self._initialized = False
        if fatal:
            return self._to_error("failed", detail)
        self._set(ConnectionState.RECONNECTING, "retrying", detail)
        return self.backoff_delay(attempt)

    def _to_error(self, reason: str, detail: str) -> float:
        self._set(ConnectionState.ERROR, reason, detail)
        retry_soon = {"terminal_not_found", "terminal_not_running", "terminal_path_unreadable"}
        return _ERROR_RETRY_S if reason in retry_soon else 60.0

    # ------------------------------------------------------------------ shutdown
    def shutdown(self) -> None:
        """Detach from the terminal; close it only if explicitly configured AND we started it."""
        with self._lock:
            self._stopped = True
        try:
            self._api.shutdown()
        except MT5Error:
            _log.warning("MT5 shutdown failed", exc_info=True)
        if self._cfg.close_terminal_on_exit and self._launched_by_us:
            for pid in sorted(self._launched_pids):
                try:
                    proc = psutil.Process(pid)
                    if proc.name().lower() == "terminal64.exe":
                        _log.info("closing terminal pid %s that this application launched", pid)
                        proc.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        self._set(ConnectionState.DISCONNECTED, "shutdown")
