"""TEST DOUBLES for the MetaTrader 5 layer.

`FakeMt5Api` implements the `Mt5Api` Protocol with scripted behaviour. `FakeMt5Module` mimics the
documented surface of the `MetaTrader5` package (namedtuple-like objects, numpy structured arrays) so
`RealMt5Api` mapping can be tested without Windows. Neither is ever used outside tests; passing a
test against them proves our logic, NOT compatibility with a real terminal.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import numpy as np

from binary_bot.core.enums import Timeframe
from binary_bot.infrastructure.mt5.discovery import (
    DiscoveryResult,
    TerminalCandidate,
    TerminalDiscovery,
)
from binary_bot.infrastructure.mt5.types import RawTick, TerminalStatus
from binary_bot.market.candles import CandleArrays
from binary_bot.market.symbols import RawSymbolInfo


def make_symbol(
    name: str,
    *,
    base: str = "EUR",
    quote: str = "USD",
    trade_mode: int = 4,
    visible: bool = True,
    custom: bool = False,
    path: str = "Forex\\Majors",
) -> RawSymbolInfo:
    return RawSymbolInfo(name, path, name, 5, 0.00001, base, quote, trade_mode, visible, custom)


def make_terminal(*, connected: bool = True, max_bars: int = 100000) -> TerminalStatus:
    return TerminalStatus(
        connected,
        5000,
        max_bars,
        12.0,
        "Test Broker",
        "MetaTrader 5",
        "C:\\MT5",
        "C:\\Users\\u\\AppData\\Roaming\\MetaQuotes\\Terminal\\X",
    )


EXE = "C:\\MT5\\terminal64.exe"


class FakeDiscovery(TerminalDiscovery):
    """Scripted discovery: `installed` paths and a mutable list of running (pid, exe)."""

    def __init__(self, installed: list[str], running: list[tuple[int, str]] | None = None) -> None:
        self.installed = installed
        self.running = running or []
        self.unreadable: list[int] = []  # terminal64.exe processes whose path cannot be read
        self.manual_seen: list[str | None] = []

    def running_terminals(self) -> list[TerminalCandidate]:
        return [TerminalCandidate(p, "running", pid) for pid, p in self.running]

    def discover(self, manual_path: str | None = None) -> DiscoveryResult:
        self.manual_seen.append(manual_path)
        cands: list[TerminalCandidate] = []
        manual_error = None
        if manual_path:
            if manual_path.endswith("missing.exe"):
                manual_error = f"Configured MT5 path does not exist: {manual_path}"
            else:
                cands.append(
                    TerminalCandidate(
                        manual_path,
                        "manual",
                        next((pid for pid, p in self.running if p == manual_path), None),
                    )
                )
        cands += [TerminalCandidate(p, "running", pid) for pid, p in self.running]
        cands += [
            TerminalCandidate(p, "common_path")
            for p in self.installed
            if all(p != c.path for c in cands)
        ]
        running = tuple(c for c in cands if c.running_pid is not None)
        return DiscoveryResult(tuple(cands), running, manual_error, tuple(self.unreadable))


@dataclass
class FakeMt5Api:
    init_results: deque[bool] = field(default_factory=lambda: deque([True]))
    last_error_value: tuple[int, str] = (1, "Success")
    terminal: TerminalStatus | None = field(default_factory=make_terminal)
    symbol_list: list[RawSymbolInfo] = field(default_factory=list)
    ticks: dict[str, RawTick | None] = field(default_factory=dict)
    rates: dict[str, CandleArrays | None] = field(default_factory=dict)
    selectable: bool = True
    init_calls: list[tuple[str | None, int]] = field(default_factory=list)
    shutdowns: int = 0
    raise_on_terminal_info: Exception | None = None

    def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
        self.init_calls.append((path, timeout_ms))
        return self.init_results.popleft() if len(self.init_results) > 1 else self.init_results[0]

    def shutdown(self) -> None:
        self.shutdowns += 1

    def last_error(self) -> tuple[int, str]:
        return self.last_error_value

    def terminal_info(self) -> TerminalStatus | None:
        if self.raise_on_terminal_info is not None:
            raise self.raise_on_terminal_info
        return self.terminal

    def symbols(self) -> list[RawSymbolInfo]:
        return list(self.symbol_list)

    def symbol_info(self, name: str) -> RawSymbolInfo | None:
        return next((s for s in self.symbol_list if s.name == name), None)

    def symbol_select(self, name: str, enable: bool) -> bool:
        return self.selectable and self.symbol_info(name) is not None

    def tick(self, name: str) -> RawTick | None:
        return self.ticks.get(name)

    def rates_from_pos(
        self, name: str, timeframe: Timeframe, start_pos: int, count: int
    ) -> CandleArrays | None:
        arr = self.rates.get(name)
        if arr is None:
            return None
        end = len(arr) - start_pos
        return arr.slice(max(0, end - count), end)


class FakeMt5Module:
    """Duck-typed stand-in for the `MetaTrader5` package."""

    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.init_ok = True
        self.raise_in: str | None = None
        self.rates_array: np.ndarray | None = None

    def _maybe_raise(self, name: str) -> None:
        if self.raise_in == name:
            raise RuntimeError(f"{name} exploded")

    def initialize(self, *args: Any, **kwargs: Any) -> bool:
        self.calls.append(("initialize", args, kwargs))
        self._maybe_raise("initialize")
        return self.init_ok

    def shutdown(self) -> None:
        self.calls.append(("shutdown", (), {}))
        self._maybe_raise("shutdown")

    def last_error(self) -> tuple[int, str]:
        return (-6, "Authorization failed")

    def terminal_info(self) -> Any:
        return SimpleNamespace(
            connected=True,
            build=5100,
            maxbars=50000,
            ping_last=45000,
            company="Broker",
            name="MetaTrader 5",
            path="C:\\MT5",
            data_path="C:\\D",
        )

    def symbols_get(self) -> list[Any]:
        return [
            SimpleNamespace(
                name="EURUSD.a",
                path="Forex\\EURUSD.a",
                description="Euro vs USD",
                digits=5,
                point=1e-5,
                currency_base="eur",
                currency_profit="usd",
                trade_mode=4,
                visible=True,
                custom=False,
            )
        ]

    def symbol_info(self, name: str) -> Any:
        return None if name == "NOPE" else self.symbols_get()[0]

    def symbol_select(self, name: str, enable: bool) -> bool:
        return name != "NOPE"

    def symbol_info_tick(self, name: str) -> Any:
        self._maybe_raise("symbol_info_tick")
        if name == "NOPE":
            return None
        return SimpleNamespace(
            time=1_800_000_000, bid=1.1, ask=1.10002, last=0.0, volume=0, time_msc=1_800_000_000_250
        )

    def copy_rates_from_pos(self, name: str, tf: int, pos: int, count: int) -> Any:
        self.calls.append(("copy_rates_from_pos", (name, tf, pos, count), {}))
        return self.rates_array
