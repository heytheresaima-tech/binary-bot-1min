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
from collections.abc import Callable
from types import ModuleType
from typing import Any, Protocol, TypeVar

import numpy as np

from binary_bot.core.enums import Timeframe
from binary_bot.core.exceptions import MT5ConnectionError, MT5NotAvailableError
from binary_bot.infrastructure.mt5.types import (
    CallStats,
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


class Mt5Gateway:
    """Serialises access to an :class:`Mt5Api` and keeps call statistics."""

    def __init__(self, api: Mt5Api, *, lock_timeout_seconds: float = 8.0) -> None:
        self._api = api
        self._lock = threading.RLock()
        self._lock_timeout = lock_timeout_seconds
        self._stats_lock = threading.Lock()
        self._calls = 0
        self._failures = 0
        self._last_latency_ms: float | None = None
        self._ewma_ms: float | None = None
        self._last_error = ""

    # -- bookkeeping -----------------------------------------------------------
    def stats(self) -> CallStats:
        with self._stats_lock:
            return CallStats(
                self._calls, self._failures, self._last_latency_ms, self._ewma_ms, self._last_error
            )

    def _record(self, started: float, error: str | None) -> None:
        latency = (time.perf_counter() - started) * 1000.0
        with self._stats_lock:
            self._calls += 1
            self._last_latency_ms = latency
            self._ewma_ms = (
                latency if self._ewma_ms is None else 0.8 * self._ewma_ms + 0.2 * latency
            )
            if error:
                self._failures += 1
                self._last_error = error

    def _run(self, name: str, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if not self._lock.acquire(timeout=self._lock_timeout):
            with self._stats_lock:
                self._failures += 1
                self._last_error = f"{name}: MT5 busy (lock wait exceeded)"
            raise MT5ConnectionError(f"MT5 is busy; {name} timed out waiting for the gateway")
        started = time.perf_counter()
        try:
            result: T = fn(*args, **kwargs)
        except Exception as exc:
            self._record(started, f"{name}: {exc}")
            raise
        else:
            self._record(started, None)
            return result
        finally:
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
