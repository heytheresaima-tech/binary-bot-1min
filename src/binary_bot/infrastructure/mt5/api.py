"""The narrow MetaTrader 5 facade.

* :class:`Mt5Api` is the Protocol the rest of the application depends on (Dependency Inversion).
* :class:`RealMt5Api` wraps the Windows-only ``MetaTrader5`` package. It is imported lazily, so the
  code base imports and tests cleanly on machines without it.
* :class:`Mt5Gateway` serialises every call (the package keeps one global terminal connection and is
  not documented as thread-safe), bounds lock waits and records latency/failure statistics.

Credentials are never handled: ``initialize`` is only ever given a terminal path, so the terminal
uses whatever account the user already logged into inside MetaTrader 5.
"""

from __future__ import annotations

import importlib
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Protocol, TypeVar

import numpy as np

from binary_bot.core.enums import Timeframe
from binary_bot.core.exceptions import MT5ConnectionError, MT5NotAvailableError
from binary_bot.infrastructure.mt5.types import (
    CallRecord,
    CallStats,
    FunctionStats,
    RawTick,
    TerminalStatus,
)
from binary_bot.market.candles import CandleArrays
from binary_bot.market.symbols import RawSymbolInfo


class Mt5Api(Protocol):
    def initialize(self, path: str | None, *, timeout_ms: int) -> bool: ...

    def shutdown(self) -> None: ...

    def last_error(self) -> tuple[int, str]: ...

    def terminal_info(self) -> TerminalStatus | None: ...

    def symbols(self) -> list[RawSymbolInfo]: ...

    def symbol_info(self, name: str) -> RawSymbolInfo | None: ...

    def symbol_select(self, name: str, enable: bool) -> bool: ...

    def tick(self, name: str) -> RawTick | None: ...

    def rates_from_pos(
        self, name: str, timeframe: Timeframe, start_pos: int, count: int
    ) -> CandleArrays | None: ...


T = TypeVar("T")

_TIMEFRAME_ATTR = {
    Timeframe.M1: "TIMEFRAME_M1",
    Timeframe.M5: "TIMEFRAME_M5",
    Timeframe.M15: "TIMEFRAME_M15",
}


def mt5_package_supported() -> bool:
    """The official package ships Windows x64 wheels only."""
    return sys.platform == "win32" and sys.maxsize > 2**32


def _symbol_from_raw(raw: Any) -> RawSymbolInfo:
    return RawSymbolInfo(
        name=str(raw.name),
        path=str(getattr(raw, "path", "")),
        description=str(getattr(raw, "description", "")),
        digits=int(raw.digits),
        point=float(raw.point),
        base_currency=str(getattr(raw, "currency_base", "")).upper(),
        quote_currency=str(getattr(raw, "currency_profit", "")).upper(),
        trade_mode=int(getattr(raw, "trade_mode", 0)),
        visible=bool(getattr(raw, "visible", False)),
        custom=bool(getattr(raw, "custom", False)),
    )


class RealMt5Api:
    """Adapter over the ``MetaTrader5`` module (or an API-compatible object for tests)."""

    def __init__(self, module: ModuleType | Any | None = None) -> None:
        # The module is resolved on first use, so building the adapter never fails: an unsupported
        # system shows up as a clear connection error from ``initialize`` instead of a crash.
        self._module: Any = module

    @property
    def _mt5(self) -> Any:
        if self._module is None:
            if not mt5_package_supported():
                raise MT5NotAvailableError(
                    "The MetaTrader5 Python package only supports 64-bit Windows; "
                    f"this system is {sys.platform}."
                )
            try:
                self._module = importlib.import_module("MetaTrader5")
            except ImportError as exc:  # pragma: no cover - depends on the host
                raise MT5NotAvailableError(
                    "The 'MetaTrader5' package is not installed. Reinstall the application."
                ) from exc
        return self._module

    def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
        mt5 = self._mt5  # may raise MT5NotAvailableError, which must not be disguised below
        try:
            if path:
                return bool(mt5.initialize(path, timeout=timeout_ms))
            return bool(mt5.initialize(timeout=timeout_ms))
        except Exception as exc:
            raise MT5ConnectionError(f"MT5 initialize raised {type(exc).__name__}: {exc}") from exc

    def shutdown(self) -> None:
        if self._module is None:
            return  # never initialised: nothing to release
        try:
            self._module.shutdown()
        except Exception as exc:
            raise MT5ConnectionError(f"MT5 shutdown raised {type(exc).__name__}: {exc}") from exc

    def last_error(self) -> tuple[int, str]:
        try:
            code, text = self._mt5.last_error()
            return int(code), str(text)
        except Exception as exc:  # pragma: no cover - defensive
            return -10000, f"last_error unavailable: {exc}"

    def terminal_info(self) -> TerminalStatus | None:
        info = self._call("terminal_info")
        if info is None:
            return None
        ping = getattr(info, "ping_last", None)
        return TerminalStatus(
            connected=bool(info.connected),
            build=int(getattr(info, "build", 0)),
            max_bars=int(getattr(info, "maxbars", 0)),
            ping_ms=None if not ping else float(ping) / 1000.0,
            company=str(getattr(info, "company", "")),
            name=str(getattr(info, "name", "")),
            path=str(getattr(info, "path", "")),
            data_path=str(getattr(info, "data_path", "")),
        )

    def symbols(self) -> list[RawSymbolInfo]:
        raw = self._call("symbols_get")
        return [] if raw is None else [_symbol_from_raw(r) for r in raw]

    def symbol_info(self, name: str) -> RawSymbolInfo | None:
        raw = self._call("symbol_info", name)
        return None if raw is None else _symbol_from_raw(raw)

    def symbol_select(self, name: str, enable: bool) -> bool:
        return bool(self._call("symbol_select", name, enable))

    def tick(self, name: str) -> RawTick | None:
        raw = self._call("symbol_info_tick", name)
        if raw is None:
            return None
        return RawTick(
            time=int(raw.time),
            time_msc=int(getattr(raw, "time_msc", 0)),
            bid=float(raw.bid),
            ask=float(raw.ask),
            last=float(getattr(raw, "last", 0.0)),
            volume=int(getattr(raw, "volume", 0)),
        )

    def rates_from_pos(
        self, name: str, timeframe: Timeframe, start_pos: int, count: int
    ) -> CandleArrays | None:
        tf = getattr(self._mt5, _TIMEFRAME_ATTR[timeframe])
        raw = self._call("copy_rates_from_pos", name, tf, start_pos, count)
        if raw is None or len(raw) == 0:
            return None
        return CandleArrays.from_records(np.asarray(raw))

    def _call(self, func: str, *args: Any) -> Any:
        mt5 = self._mt5  # may raise MT5NotAvailableError, which must not be disguised below
        try:
            return getattr(mt5, func)(*args)
        except Exception as exc:
            raise MT5ConnectionError(f"MT5 {func} raised {type(exc).__name__}: {exc}") from exc


@dataclass(slots=True)
class _FunctionTally:
    calls: int = 0
    failures: int = 0
    max_ms: float = 0.0
    last_ms: float | None = None


#: A call at least this long is logged with its start time, so a stall of the whole application can be
#: matched with the MetaTrader 5 call that was running (the extension very probably holds the GIL).
SLOW_CALL_MS = 100.0
SLOW_CALL_HISTORY = 200


class Mt5Gateway:
    """Serialises access to an :class:`Mt5Api` and keeps call statistics."""

    def __init__(
        self,
        api: Mt5Api,
        *,
        lock_timeout_seconds: float = 8.0,
        slow_call_ms: float = SLOW_CALL_MS,
        slow_call_history: int = SLOW_CALL_HISTORY,
        timer: Callable[[], float] = time.perf_counter,
        stamp: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api = api
        self._lock = threading.RLock()
        self._lock_timeout = lock_timeout_seconds
        self._slow_ms = slow_call_ms
        self._timer = timer
        self._stamp = stamp
        self._stats_lock = threading.Lock()
        self._calls = 0
        self._failures = 0
        self._last_latency_ms: float | None = None
        self._ewma_ms: float | None = None
        self._last_error = ""
        self._functions: dict[str, _FunctionTally] = {}
        self._slow: deque[CallRecord] = deque(maxlen=slow_call_history)
        self._in_flight: tuple[str, float, float] | None = (
            None  # (name, started stamp, started timer)
        )

    # -- bookkeeping -----------------------------------------------------------
    def stats(self) -> CallStats:
        with self._stats_lock:
            running = self._in_flight
            in_flight = (
                None if running is None else (running[0], (self._timer() - running[2]) * 1000.0)
            )
            return CallStats(
                self._calls,
                self._failures,
                self._last_latency_ms,
                self._ewma_ms,
                self._last_error,
                by_function={
                    name: FunctionStats(t.calls, t.failures, t.max_ms, t.last_ms)
                    for name, t in self._functions.items()
                },
                slow_calls=tuple(self._slow),
                in_flight=in_flight,
            )

    def calls_overlapping(self, start: float, end: float) -> list[CallRecord]:
        """Logged slow calls (and the one still running) that overlap [start, end] in monotonic time."""
        with self._stats_lock:
            found = [
                r for r in self._slow if r.started_monotonic <= end and r.ended_monotonic >= start
            ]
            running = self._in_flight
            if running is not None and running[1] <= end:
                elapsed_ms = (self._timer() - running[2]) * 1000.0
                found.append(CallRecord(running[0], running[1], elapsed_ms, False))
        return found

    def _record(self, name: str, started: float, stamp: float, error: str | None) -> None:
        latency = (self._timer() - started) * 1000.0
        with self._stats_lock:
            self._calls += 1
            self._last_latency_ms = latency
            self._ewma_ms = (
                latency if self._ewma_ms is None else 0.8 * self._ewma_ms + 0.2 * latency
            )
            tally = self._functions.setdefault(name, _FunctionTally())
            tally.calls += 1
            tally.last_ms = latency
            tally.max_ms = max(tally.max_ms, latency)
            if error:
                self._failures += 1
                self._last_error = error
                tally.failures += 1
            if latency >= self._slow_ms:
                self._slow.append(CallRecord(name, stamp, latency, error is not None))

    def _run(self, name: str, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if not self._lock.acquire(timeout=self._lock_timeout):
            with self._stats_lock:
                self._failures += 1
                self._last_error = f"{name}: MT5 busy (lock wait exceeded)"
                self._functions.setdefault(name, _FunctionTally()).failures += 1
            raise MT5ConnectionError(f"MT5 is busy; {name} timed out waiting for the gateway")
        started, stamp = self._timer(), self._stamp()
        with self._stats_lock:
            self._in_flight = (name, stamp, started)
        try:
            result: T = fn(*args, **kwargs)
        except Exception as exc:
            self._record(name, started, stamp, f"{name}: {exc}")
            raise
        else:
            self._record(name, started, stamp, None)
            return result
        finally:
            with self._stats_lock:
                self._in_flight = None
            self._lock.release()

    # -- Mt5Api ---------------------------------------------------------------
    def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
        return bool(self._run("initialize", self._api.initialize, path, timeout_ms=timeout_ms))

    def shutdown(self) -> None:
        self._run("shutdown", self._api.shutdown)

    def last_error(self) -> tuple[int, str]:
        with self._lock:
            return self._api.last_error()

    def terminal_info(self) -> TerminalStatus | None:
        return self._run("terminal_info", self._api.terminal_info)

    def symbols(self) -> list[RawSymbolInfo]:
        return self._run("symbols", self._api.symbols)

    def symbol_info(self, name: str) -> RawSymbolInfo | None:
        return self._run("symbol_info", self._api.symbol_info, name)

    def symbol_select(self, name: str, enable: bool) -> bool:
        return bool(self._run("symbol_select", self._api.symbol_select, name, enable))

    def tick(self, name: str) -> RawTick | None:
        return self._run("tick", self._api.tick, name)

    def rates_from_pos(
        self, name: str, timeframe: Timeframe, start_pos: int, count: int
    ) -> CandleArrays | None:
        return self._run(
            "rates_from_pos", self._api.rates_from_pos, name, timeframe, start_pos, count
        )
