"""Read-only checks against a REAL MetaTrader 5 terminal. Never run in CI.

Run them yourself on the Windows PC that has the terminal, with the terminal started and logged in:

    pytest tests/mt5_live --run-mt5-live -s

They check what docs/MT5_INTEGRATION.md lists as not verified: the connection, the symbol mapping, the
history, and the server-time offset. They read data only: nothing here trades, and nothing changes the
terminal's settings (the only write is adding a pair to Market Watch, which the application does too).
The author has not been able to run them, because no terminal was available.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import numpy as np
import pytest

from binary_bot.configuration.defaults import SUPPORTED_INSTRUMENTS
from binary_bot.core.clock import ServerClock, SystemClock
from binary_bot.infrastructure.mt5.api import Mt5Gateway, RealMt5Api
from binary_bot.infrastructure.mt5.market_data import MarketDataClient, TickSnapshot

pytestmark = pytest.mark.mt5_live

TICK_WAIT_SECONDS = 40.0
MAX_OFFSET_SECONDS = 14 * 3600


@pytest.fixture(scope="module")
def gateway() -> Iterator[Mt5Gateway]:
    pytest.importorskip(
        "MetaTrader5", reason="the MetaTrader5 package exists for 64-bit Windows only"
    )
    api = Mt5Gateway(RealMt5Api())
    if not api.initialize(None, timeout_ms=30_000):
        pytest.skip(f"no terminal could be initialised: {api.last_error()}")
    yield api
    api.shutdown()


@pytest.fixture(scope="module")
def market(gateway: Mt5Gateway) -> MarketDataClient:
    return MarketDataClient(gateway, SystemClock())


@pytest.fixture(scope="module")
def broker_symbol(market: MarketDataClient) -> str:
    """The broker's name for the first of the five pairs that this account offers."""
    for resolution in market.resolve_symbols(SUPPORTED_INSTRUMENTS).values():
        if resolution.ok and resolution.broker_symbol:
            return resolution.broker_symbol
    pytest.skip("none of the five pairs is offered by this account")


def test_the_terminal_is_connected_to_a_trade_server(gateway: Mt5Gateway) -> None:
    info = gateway.terminal_info()
    assert info is not None, gateway.last_error()
    print(f"\nterminal: {info.name} build {info.build}, company {info.company}, path {info.path}")
    print(f"max bars in chart: {info.max_bars}, ping: {info.ping_ms} ms")
    assert info.connected, "the terminal is not connected to its trade server: log in first"


def test_the_five_pairs_resolve_to_this_brokers_symbol_names(market: MarketDataClient) -> None:
    resolutions = market.resolve_symbols(SUPPORTED_INSTRUMENTS)
    for logical, resolution in resolutions.items():
        print(
            f"\n{logical:7s} -> {resolution.broker_symbol} ({resolution.kind}) {resolution.message}"
        )
    resolved = [r for r in resolutions.values() if r.ok]
    assert resolved, "no pair could be mapped; pin names under market.symbol_overrides"
    assert not [r for r in resolved if r.ambiguous], "ambiguous names: pin one per pair in Settings"


def test_history_is_ordered_and_never_contains_the_forming_candle(
    market: MarketDataClient, broker_symbol: str
) -> None:
    market.symbol_spec("PAIR", broker_symbol)  # adds it to Market Watch so data flows
    snapshot = market.snapshot(broker_symbol, 500)
    assert snapshot is not None, "the terminal returned no candles"
    closed = snapshot.closed
    print(
        f"\n{broker_symbol}: {len(closed)} closed M1 candles, fetched in {snapshot.fetch_ms:.0f} ms"
    )
    assert len(closed) >= 100
    steps = np.diff(closed.time)
    assert (steps > 0).all(), "bar times are not strictly increasing"
    assert (steps % 60 == 0).all(), "bar times are not on whole minutes"
    assert snapshot.forming.time > closed.time[-1], (
        "the forming candle must come after the closed ones"
    )


def test_the_server_offset_is_measured_from_fresh_ticks(
    market: MarketDataClient, broker_symbol: str
) -> None:
    clock = SystemClock()
    server_clock = ServerClock(clock)
    previous: TickSnapshot | None = None
    deadline = time.monotonic() + TICK_WAIT_SECONDS
    while time.monotonic() < deadline and not server_clock.diagnostics().verified:
        tick = market.poll_tick(broker_symbol, previous)
        if tick is not None:
            server_clock.observe_tick(
                tick.server_time_s, tick.received_utc.timestamp(), fresh=tick.changed
            )
            previous = tick
        time.sleep(0.25)
    diagnostics = server_clock.diagnostics()
    print(f"\nclock status: {diagnostics.status.value}")
    print(f"server offset from UTC: {diagnostics.server_offset_seconds} s")
    print(f"estimated skew: {diagnostics.skew_ms} ms from {diagnostics.sample_count} fresh ticks")
    if diagnostics.sample_count == 0:
        pytest.skip("no fresh ticks arrived (market closed?): the offset cannot be measured now")
    assert diagnostics.verified, f"the offset stayed {diagnostics.status.value}"
    offset = diagnostics.server_offset_seconds
    assert offset is not None and offset % 900 == 0 and abs(offset) <= MAX_OFFSET_SECONDS
