"""TEST DOUBLE: replays a pre-generated candle series through the Mt5Api interface as if it were live.

The "forming" candle is the series' next bar; the monitor must only ever use its open time (the full
bar is present here so a leak of the unfinished candle into calculations would be visible in tests).
Never imported by production code; passing against it proves our logic, not MT5 compatibility.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

from binary_bot.core.enums import Timeframe
from binary_bot.infrastructure.mt5.types import RawTick, TerminalStatus
from binary_bot.market.candles import CandleArrays
from binary_bot.market.symbols import RawSymbolInfo
from fixtures.backtest_data import ar1_series
from fixtures.clocks import ManualClock
from fixtures.fake_mt5 import FakeMt5Api, make_symbol, make_terminal

OFFSET = 7200  # server = UTC + 2 h (a test input; production measures the offset)
POINT = 0.00001
#: Monday 2027-01-18 00:00 UTC (verified weekday) - well clear of the weekly closure for a test series.
MONDAY = 1_800_230_400


def broker_symbol_info(broker: str) -> RawSymbolInfo:
    """A symbol the way a broker lists it: ``EURUSDm`` / ``GBPUSD.a`` -> currencies from the first 6 letters."""
    pair = broker[:6].upper()
    return make_symbol(broker, base=pair[:3], quote=pair[3:])


class ScriptedFeed:
    def __init__(
        self,
        series: CandleArrays | None = None,
        *,
        broker: str = "EURUSDm",
        forming_index: int = 900,
        offset: int = OFFSET,
        latency_s: float = 0.4,
        api: FakeMt5Api | None = None,
        clock: ManualClock | None = None,
    ) -> None:
        """Pass ``api``/``clock`` of another feed to serve several symbols on one fake terminal."""
        self.series = series if series is not None else ar1_series(1200, 0.0, seed=8, start=MONDAY)
        self.broker = broker
        self.offset = offset
        self.index = forming_index
        if api is None:
            api = FakeMt5Api(symbol_list=[broker_symbol_info(broker)], terminal=make_terminal())
        elif all(info.name != broker for info in api.symbol_list):
            api.symbol_list.append(broker_symbol_info(broker))
        self.api = api
        self.clock = clock or ManualClock(
            datetime.fromtimestamp(self.forming_open - offset, tz=UTC)
        )
        self.sync()
        self.set_tick(latency_s)

    # ----------------------------------------------------------------- state
    @property
    def forming_open(self) -> int:
        return int(self.series.time[self.index])

    @property
    def last_closed_open(self) -> int:
        return int(self.series.time[self.index - 1])

    @property
    def boundary_utc(self) -> datetime:
        return datetime.fromtimestamp(self.forming_open - self.offset, tz=UTC)

    def sync(self) -> None:
        self.api.rates[self.broker] = self.series.slice(0, self.index + 1)

    # ----------------------------------------------------------------- actions
    def set_tick(self, seconds_after_open: float, *, spread_points: float = 3.0) -> None:
        """A tick `seconds_after_open` into the forming candle; also moves the PC clock there."""
        t = self.forming_open + seconds_after_open
        bid = float(self.series.close[self.index - 1])
        self.api.ticks[self.broker] = RawTick(
            int(t), round(t * 1000), bid, bid + spread_points * POINT
        )
        self.clock.set(datetime.fromtimestamp(t - self.offset, tz=UTC))

    def next_candle(self, latency_s: float = 0.4, *, steps: int = 1) -> None:
        """MT5 starts the next minute `latency_s` after the PC clock's boundary."""
        self.index += steps
        self.sync()
        self.set_tick(latency_s)

    def replace_series(self, series: CandleArrays) -> None:
        self.series = series
        self.sync()


class RealtimeFeed:
    """TEST DOUBLE: an ``Mt5Api`` whose forming candle follows the REAL wall clock.

    Used by the one slow end-to-end test that runs every thread of the runtime against real time. The
    candle prices are a seeded synthetic series; only the timing behaves like a live feed.
    """

    def __init__(
        self, broker: str = "EURUSDm", *, offset: int = OFFSET, history: int = 1300
    ) -> None:
        self.broker = broker
        self.offset = offset
        now = int(time.time()) + offset
        self._first_open = (now // 60) * 60 - (
            history - 1
        ) * 60  # the series ends at the current minute
        self.series = ar1_series(history + 12, 0.0, seed=21, start=self._first_open)
        self.shutdowns = 0

    # ----- helpers
    def _forming_index(self) -> int:
        server_now = time.time() + self.offset
        return int((server_now - self._first_open) // 60)

    # ----- Mt5Api
    def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
        return True

    def shutdown(self) -> None:
        self.shutdowns += 1

    def last_error(self) -> tuple[int, str]:
        return (1, "Success")

    def terminal_info(self) -> TerminalStatus | None:
        return make_terminal()

    def symbols(self) -> list[RawSymbolInfo]:
        return [broker_symbol_info(self.broker)]

    def symbol_info(self, name: str) -> RawSymbolInfo | None:
        return broker_symbol_info(self.broker) if name == self.broker else None

    def symbol_select(self, name: str, enable: bool) -> bool:
        return name == self.broker

    def tick(self, name: str) -> RawTick | None:
        if name != self.broker:
            return None
        server_now = time.time() + self.offset
        bid = float(self.series.close[max(0, self._forming_index() - 1)])
        return RawTick(int(server_now), int(server_now * 1000), bid, bid + 3 * POINT)

    def rates_from_pos(
        self, name: str, timeframe: Timeframe, start_pos: int, count: int
    ) -> CandleArrays | None:
        if name != self.broker:
            return None
        end = self._forming_index() + 1 - start_pos
        return self.series.slice(max(0, end - count), end)
