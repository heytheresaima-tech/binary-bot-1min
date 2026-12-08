"""TEST DOUBLE of the `MetaTrader5` MODULE surface whose bars and ticks follow a clock.

It implements the functions the application calls (`initialize`, `terminal_info`, `symbols_get`,
`symbol_info`, `symbol_select`, `symbol_info_tick`, `copy_rates_from_pos`, ...) with the semantics
documented for the real package: bar and tick times are the BROKER SERVER clock written as epoch seconds
(here: UTC + `offset`), `copy_rates_from_pos(name, tf, 0, n)` returns the `n` newest bars oldest first with
the FORMING bar last, and bars exist only up to the current minute.

The clock is injectable, so a test can run minutes of "market" instantly, or a person can run the whole
live-terminal suite against it (`-p fixtures.live_simulation_plugin`) to check the suite itself. Faults can
be switched on to prove that the checks catch a broken feed. Passing against this double proves our logic,
NOT compatibility with a real terminal; prices are a seeded synthetic series.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Any

import numpy as np

from fixtures.backtest_data import ar1_series

RATES_DTYPE = np.dtype(
    [
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("tick_volume", "<u8"),
        ("spread", "<i4"),
        ("real_volume", "<u8"),
    ]
)
FAULTS = (
    "bars_in_utc",  # bar times are UTC although ticks use the server clock (a wrong time convention)
    "stale_history",  # the newest bars are 30 minutes old although ticks flow
    "forming_in_closed",  # the forming bar is returned first, not last
    "unsynchronised",  # one pair's candles lag a minute behind the others
    "no_ticks",  # the market is silent
    "slow_candle",  # a new candle appears 6 s after the minute boundary
    "disconnected",  # the terminal is not connected to its trade server
)


class RealtimeMt5Module:
    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5
    TIMEFRAME_M15 = 15

    def __init__(
        self,
        pairs: Mapping[str, str],
        *,
        offset: int = 7200,
        history: int = 1500,
        now: Callable[[], float] = time.time,
        fault: str | None = None,
    ) -> None:
        if fault is not None and fault not in FAULTS:
            raise ValueError(f"unknown fault {fault!r}")
        self.pairs = dict(pairs)  # logical -> broker symbol name
        self.offset = offset
        self.fault = fault
        self._now = now
        self.history = history
        self.calls: list[str] = []
        self.initialized = False
        first_open = (int(now() + offset) // 60) * 60 - (history - 1) * 60
        self._first_open = first_open
        self._silent_stamp = (
            now() + offset - 3600.0
        )  # when the "no_ticks" fault says the last tick was
        self._series = {
            broker: ar1_series(
                history + 600, 0.0, seed=40 + i, start=first_open, price=1.0 + 0.1 * i
            )
            for i, broker in enumerate(self.pairs.values())
        }

    # ----------------------------------------------------------------------------- time helpers
    def _server_now(self) -> float:
        return self._now() + self.offset

    def _forming_index(self, broker: str) -> int:
        now = self._server_now()
        if self.fault == "slow_candle":
            now -= 6.0  # the new candle appears 6 s after the boundary
        index = int((now - self._first_open) // 60)
        if self.fault == "stale_history":
            index -= 30
        if self.fault == "unsynchronised" and broker == list(self.pairs.values())[-1]:
            index -= 1
        return index

    # --------------------------------------------------------------------------- module API
    def initialize(self, *args: Any, **kwargs: Any) -> bool:
        self.calls.append("initialize")
        self.initialized = True
        return True

    def shutdown(self) -> None:
        self.calls.append("shutdown")
        self.initialized = False

    def last_error(self) -> tuple[int, str]:
        return (1, "Success")

    def terminal_info(self) -> Any:
        self.calls.append("terminal_info")
        return SimpleNamespace(
            connected=self.fault != "disconnected",
            build=5120,
            maxbars=100000,
            ping_last=21000,
            company="Simulated Broker",
            name="MetaTrader 5 (simulation)",
            path="C:\\Simulated\\MT5",
            data_path="C:\\Users\\simulated\\AppData\\Roaming\\MetaQuotes\\Terminal\\SIM",
        )

    def _info(self, broker: str, logical: str) -> Any:
        return SimpleNamespace(
            name=broker,
            path="Forex\\Majors\\" + broker,
            description=logical,
            digits=5,
            point=1e-5,
            currency_base=logical[:3],
            currency_profit=logical[3:],
            trade_mode=4,
            visible=True,
            custom=False,
        )

    def symbols_get(self) -> list[Any]:
        self.calls.append("symbols_get")
        return [self._info(broker, logical) for logical, broker in self.pairs.items()]

    def symbol_info(self, name: str) -> Any:
        self.calls.append("symbol_info")
        for logical, broker in self.pairs.items():
            if broker == name:
                return self._info(broker, logical)
        return None

    def symbol_select(self, name: str, enable: bool = True) -> bool:
        self.calls.append("symbol_select")
        return name in self.pairs.values()

    def symbol_info_tick(self, name: str) -> Any:
        self.calls.append("symbol_info_tick")
        if name not in self._series:
            return None
        series = self._series[name]
        if self.fault == "no_ticks":
            # A silent market returns the SAME last tick on every call: an hour old, never changing.
            stamp = self._silent_stamp
            bid = float(series.close[len(series) - 1000])
        else:
            stamp = self._server_now() - 0.05
            index = max(0, min(len(series) - 1, self._forming_index(name) - 1))
            bid = float(series.close[index]) + 1e-5 * math.sin(stamp * 7.0)  # moves on every call
        return SimpleNamespace(
            time=int(stamp),  # ticks always carry the server clock, whatever the bars do
            time_msc=int(stamp * 1000),
            bid=round(bid, 5),
            ask=round(bid + 12e-5, 5),
            last=0.0,
            volume=0,
        )

    def copy_rates_from_pos(self, name: str, timeframe: int, start_pos: int, count: int) -> Any:
        self.calls.append("copy_rates_from_pos")
        series = self._series.get(name)
        if series is None or timeframe != self.TIMEFRAME_M1:
            return None
        forming = self._forming_index(name)
        end = forming + 1 - start_pos  # exclusive
        start = max(0, end - count)
        if end <= 0:
            return None
        out = np.zeros(end - start, dtype=RATES_DTYPE)
        out["time"] = series.time[start:end]
        if self.fault == "bars_in_utc":
            out["time"] -= self.offset  # times are UTC although the ticks are broker time
        out["open"], out["high"] = series.open[start:end], series.high[start:end]
        out["low"], out["close"] = series.low[start:end], series.close[start:end]
        out["tick_volume"] = series.volume[start:end].astype(np.uint64)
        out["spread"] = 12
        if self.fault == "forming_in_closed":
            out = out[::-1].copy()  # newest first: the forming bar leaks to the front
        return out
