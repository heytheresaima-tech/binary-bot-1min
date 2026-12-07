"""Plain data types exchanged with the MetaTrader 5 facade (no MetaTrader5 imports here)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TerminalStatus:
    """Subset of MT5 `terminal_info()` the application needs."""

    connected: bool  # terminal currently connected to the broker's trade server
    build: int
    max_bars: int  # "Max. bars in chart" - upper bound of obtainable history
    ping_ms: float | None
    company: str
    name: str
    path: str  # terminal install directory
    data_path: str


@dataclass(frozen=True, slots=True)
class RawSymbolInfo:
    name: str
    path: str
    description: str
    digits: int
    point: float
    base_currency: str
    quote_currency: str
    trade_mode: int
    visible: bool
    custom: bool = False


@dataclass(frozen=True, slots=True)
class RawTick:
    """MT5 tick. Times are broker SERVER time written as epoch seconds - not UTC."""

    time: int
    time_msc: int
    bid: float
    ask: float
    last: float = 0.0
    volume: int = 0

    @property
    def server_time_s(self) -> float:
        return self.time_msc / 1000.0 if self.time_msc else float(self.time)


@dataclass(frozen=True, slots=True)
class CallStats:
    """Observed gateway behaviour for health diagnostics."""

    calls: int
    failures: int
    last_latency_ms: float | None
    ewma_latency_ms: float | None
    last_error: str
