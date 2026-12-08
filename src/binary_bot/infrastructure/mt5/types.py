"""Plain data types exchanged with the MetaTrader 5 facade (no MetaTrader5 imports here)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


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
class FunctionStats:
    """What the gateway observed for one MetaTrader 5 function."""

    calls: int
    failures: int
    max_ms: float  # the slowest call ever seen, not just the last one
    last_ms: float | None


#: The gateway names its methods after what they do; a person reading a report knows MetaTrader's names.
MT5_FUNCTION_NAMES = {
    "tick": "symbol_info_tick",
    "rates_from_pos": "copy_rates_from_pos",
    "symbols": "symbols_get",
}


def mt5_name(gateway_name: str) -> str:
    """The MetaTrader 5 function behind one of the gateway's method names."""
    return MT5_FUNCTION_NAMES.get(gateway_name, gateway_name)


@dataclass(frozen=True, slots=True)
class CallRecord:
    """One MetaTrader 5 call that took long enough to matter (logged for stall diagnosis)."""

    name: str
    started_monotonic: float  # time.monotonic() at the start: comparable with the stall monitor
    duration_ms: float
    failed: bool

    @property
    def mt5_function(self) -> str:
        return mt5_name(self.name)

    @property
    def ended_monotonic(self) -> float:
        return self.started_monotonic + self.duration_ms / 1000.0


@dataclass(frozen=True, slots=True)
class CallStats:
    """Observed gateway behaviour for health diagnostics."""

    calls: int
    failures: int
    last_latency_ms: float | None
    ewma_latency_ms: float | None
    last_error: str
    by_function: Mapping[str, FunctionStats] = field(default_factory=dict)
    slow_calls: tuple[CallRecord, ...] = ()  # oldest first, bounded
    in_flight: tuple[str, float] | None = None  # (function, running for this many ms) right now
