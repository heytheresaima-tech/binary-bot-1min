"""Typed market-data access on top of the MT5 gateway (symbols, ticks, candles)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from binary_bot.core.clock import Clock
from binary_bot.core.enums import Timeframe
from binary_bot.core.exceptions import MT5ConnectionError, SymbolMappingError
from binary_bot.core.models import Candle, SymbolSpec, TickSnapshot
from binary_bot.infrastructure.mt5.api import Mt5Api
from binary_bot.market.candles import CandleArrays
from binary_bot.market.symbols import SymbolResolution, map_symbols


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    """Closed candles plus the forming one, fetched in a single call so they are consistent."""

    closed: CandleArrays
    forming: Candle
    fetched_utc: datetime
    fetched_monotonic: float
    fetch_ms: float


class MarketDataClient:
    def __init__(self, api: Mt5Api, clock: Clock) -> None:
        self._api = api
        self._clock = clock

    # ------------------------------------------------------------------ symbols
    def resolve_symbols(
        self, logicals: Sequence[str], overrides: Mapping[str, str] | None = None
    ) -> dict[str, SymbolResolution]:
        available = self._api.symbols()
        if not available:
            raise MT5ConnectionError(
                "The terminal returned no symbols (not logged in, or Market Watch unavailable)."
            )
        return map_symbols(logicals, available, overrides)

    def symbol_spec(self, logical: str, broker_symbol: str) -> SymbolSpec:
        """Verified spec for a broker symbol; also adds it to Market Watch so data flows."""
        if not self._api.symbol_select(broker_symbol, True):
            raise SymbolMappingError(
                f"Could not add {broker_symbol} to Market Watch; is it enabled for this account?"
            )
        info = self._api.symbol_info(broker_symbol)
        if info is None:
            raise SymbolMappingError(f"Symbol information for {broker_symbol} is unavailable.")
        return SymbolSpec(
            logical=logical,
            broker_symbol=info.name,
            digits=info.digits,
            point=info.point,
            base_currency=info.base_currency,
            quote_currency=info.quote_currency,
            trade_mode=info.trade_mode,
            visible=info.visible,
            path=info.path,
        )

    # ------------------------------------------------------------------ ticks
    def poll_tick(self, broker_symbol: str, previous: TickSnapshot | None) -> TickSnapshot | None:
        raw = self._api.tick(broker_symbol)
        if raw is None:
            return None
        changed = (
            previous is None
            or raw.server_time_s != previous.server_time_s
            or raw.bid != previous.bid
            or raw.ask != previous.ask
        )
        return TickSnapshot(
            server_time_s=raw.server_time_s,
            bid=raw.bid,
            ask=raw.ask,
            received_utc=self._clock.now_utc(),
            received_monotonic=self._clock.monotonic(),
            changed=changed,
        )

    # ------------------------------------------------------------------ candles
    def snapshot(self, broker_symbol: str, closed_bars: int) -> MarketSnapshot | None:
        """The last `closed_bars` closed M1 candles plus the forming candle.

        ``copy_rates_from_pos(start_pos=0)`` returns the forming bar last, so everything before it is
        closed. No unfinished bar can therefore enter the closed series.
        """
        started = self._clock.monotonic()
        raw = self._api.rates_from_pos(broker_symbol, Timeframe.M1, 0, closed_bars + 1)
        elapsed_ms = (self._clock.monotonic() - started) * 1000.0
        if raw is None or len(raw) < 2:
            return None
        return MarketSnapshot(
            closed=raw.slice(0, len(raw) - 1),
            forming=raw.candle_at(len(raw) - 1),
            fetched_utc=self._clock.now_utc(),
            fetched_monotonic=self._clock.monotonic(),
            fetch_ms=elapsed_ms,
        )
