"""RealMt5Api / Mt5Gateway / MarketDataClient against test doubles.

These prove our mapping, error handling and serialisation logic. They do NOT prove behaviour against
a real MetaTrader 5 terminal (see docs/MT5_INTEGRATION.md and the opt-in mt5_live tests).
"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from binary_bot.core.enums import Timeframe
from binary_bot.core.exceptions import MT5ConnectionError, MT5NotAvailableError, SymbolMappingError
from binary_bot.infrastructure.mt5.api import Mt5Gateway, RealMt5Api, mt5_package_supported
from binary_bot.infrastructure.mt5.market_data import MarketDataClient
from binary_bot.infrastructure.mt5.types import RawTick
from fixtures.clocks import ManualClock
from fixtures.fake_mt5 import FakeMt5Api, FakeMt5Module, make_symbol
from fixtures.synthetic import T0, random_walk

DTYPE = [
    ("time", "<i8"),
    ("open", "<f8"),
    ("high", "<f8"),
    ("low", "<f8"),
    ("close", "<f8"),
    ("tick_volume", "<u8"),
    ("spread", "<i4"),
    ("real_volume", "<u8"),
]


def test_real_api_refuses_unsupported_platforms_without_importing() -> None:
    if mt5_package_supported():
        pytest.skip("running on Windows x64")
    api = RealMt5Api()  # building the adapter is harmless; the first real call reports the problem
    api.shutdown()  # nothing was initialised, so there is nothing to release
    with pytest.raises(MT5NotAvailableError, match="64-bit Windows"):
        api.initialize(None, timeout_ms=1000)
    with pytest.raises(MT5NotAvailableError, match="64-bit Windows"):
        api.terminal_info()  # every other call refuses the same way (not disguised as a link error)


def test_initialize_passes_path_and_timeout_but_never_credentials() -> None:
    mod = FakeMt5Module()
    api = RealMt5Api(mod)
    assert api.initialize("C:\\MT5\\terminal64.exe", timeout_ms=45000)
    assert api.initialize(None, timeout_ms=1000)
    first, second = mod.calls[0], mod.calls[1]
    assert first[1] == ("C:\\MT5\\terminal64.exe",) and first[2] == {"timeout": 45000}
    assert second[1] == () and second[2] == {"timeout": 1000}
    for _, _, kwargs in mod.calls:
        assert not {"login", "password", "server"} & set(kwargs)


def test_wrapped_exceptions_become_mt5_errors() -> None:
    mod = FakeMt5Module()
    api = RealMt5Api(mod)
    mod.raise_in = "initialize"
    with pytest.raises(MT5ConnectionError, match="exploded"):
        api.initialize(None, timeout_ms=1)
    mod.raise_in = "symbol_info_tick"
    with pytest.raises(MT5ConnectionError):
        api.tick("EURUSD")
    mod.raise_in = "shutdown"
    with pytest.raises(MT5ConnectionError):
        api.shutdown()
    assert api.last_error() == (-6, "Authorization failed")


def test_terminal_symbol_and_tick_mapping() -> None:
    api = RealMt5Api(FakeMt5Module())
    term = api.terminal_info()
    assert term is not None and term.connected and term.max_bars == 50000 and term.ping_ms == 45.0
    syms = api.symbols()
    assert (
        syms[0].name == "EURUSD.a"
        and syms[0].base_currency == "EUR"
        and syms[0].quote_currency == "USD"
    )
    assert api.symbol_info("NOPE") is None
    assert api.symbol_select("EURUSD.a", True) and not api.symbol_select("NOPE", True)
    tick = api.tick("EURUSD.a")
    assert tick is not None and tick.server_time_s == pytest.approx(1_800_000_000.25)
    assert api.tick("NOPE") is None


def test_rates_use_the_documented_timeframe_constant_and_convert_to_candles() -> None:
    mod = FakeMt5Module()
    mod.rates_array = np.array(
        [(T0, 1.1, 1.2, 1.0, 1.15, 10, 7, 0), (T0 + 60, 1.15, 1.2, 1.1, 1.12, 11, 8, 0)],
        dtype=DTYPE,
    )
    api = RealMt5Api(mod)
    out = api.rates_from_pos("EURUSD.a", Timeframe.M5, 0, 2)
    assert out is not None and list(out.time) == [T0, T0 + 60]
    assert mod.calls[-1][1] == ("EURUSD.a", 5, 0, 2)
    mod.rates_array = None
    assert api.rates_from_pos("EURUSD.a", Timeframe.M1, 0, 2) is None


def test_gateway_records_statistics_and_failures() -> None:
    gateway = Mt5Gateway(FakeMt5Api())
    gateway.terminal_info()
    gateway.tick("EURUSD")
    stats = gateway.stats()
    assert stats.calls == 2 and stats.failures == 0 and stats.last_latency_ms is not None
    bad = FakeMt5Api(raise_on_terminal_info=RuntimeError("boom"))
    gateway = Mt5Gateway(bad)
    with pytest.raises(RuntimeError):
        gateway.terminal_info()
    assert gateway.stats().failures == 1 and "boom" in gateway.stats().last_error


def test_gateway_serialises_concurrent_calls() -> None:
    state = {"active": 0, "max": 0}
    guard = threading.Lock()

    class Slow(FakeMt5Api):
        def tick(self, name: str) -> RawTick | None:
            with guard:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
            time.sleep(0.01)
            with guard:
                state["active"] -= 1
            return None

    gateway = Mt5Gateway(Slow())
    threads = [
        threading.Thread(target=lambda: [gateway.tick("X") for _ in range(5)]) for _ in range(6)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state["max"] == 1
    assert gateway.stats().calls == 30


def test_gateway_bounds_lock_wait() -> None:
    release = threading.Event()

    class Blocking(FakeMt5Api):
        def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
            release.wait(5)
            return True

    gateway = Mt5Gateway(Blocking(), lock_timeout_seconds=0.05)
    holder = threading.Thread(target=lambda: gateway.initialize(None, timeout_ms=1))
    holder.start()
    time.sleep(0.05)
    with pytest.raises(MT5ConnectionError, match="busy"):
        gateway.tick("EURUSD")
    release.set()
    holder.join()


# ------------------------------------------------------------------ gateway: per-call evidence


class StepClock:
    """A timer for the gateway: every read advances it, and tests can add time by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def slow_gateway(api: FakeMt5Api, clock: StepClock, **kw: object) -> Mt5Gateway:
    return Mt5Gateway(api, timer=clock, stamp=clock, **kw)  # type: ignore[arg-type]


def test_the_gateway_keeps_statistics_per_function() -> None:
    clock = StepClock()

    class Timed(FakeMt5Api):
        def tick(self, name: str) -> RawTick | None:
            clock.now += 0.004
            return None

        def terminal_info(self):  # type: ignore[no-untyped-def]
            clock.now += 0.020
            return super().terminal_info()

    gateway = slow_gateway(Timed(), clock)
    for _ in range(3):
        gateway.tick("EURUSD")
    gateway.terminal_info()
    by_function = gateway.stats().by_function
    assert set(by_function) == {"tick", "terminal_info"}
    assert by_function["tick"].calls == 3 and by_function["tick"].failures == 0
    assert by_function["tick"].max_ms == pytest.approx(4.0) and by_function[
        "tick"
    ].last_ms == pytest.approx(4.0)
    assert by_function["terminal_info"].max_ms == pytest.approx(20.0)


def test_the_slowest_call_per_function_is_remembered_not_just_the_last_one() -> None:
    clock = StepClock()
    durations = iter([0.010, 0.400, 0.005])

    class Varying(FakeMt5Api):
        def tick(self, name: str) -> RawTick | None:
            clock.now += next(durations)
            return None

    gateway = slow_gateway(Varying(), clock)
    for _ in range(3):
        gateway.tick("EURUSD")
    stat = gateway.stats().by_function["tick"]
    assert stat.max_ms == pytest.approx(400.0) and stat.last_ms == pytest.approx(5.0)


def test_only_slow_calls_enter_the_slow_call_log_with_their_start_and_duration() -> None:
    clock = StepClock()

    class Mixed(FakeMt5Api):
        def tick(self, name: str) -> RawTick | None:
            clock.now += 0.002
            return None

        def terminal_info(self):  # type: ignore[no-untyped-def]
            clock.now += 0.350
            return super().terminal_info()

    gateway = slow_gateway(Mixed(), clock, slow_call_ms=100.0)
    gateway.tick("EURUSD")
    clock.now += 5.0
    gateway.terminal_info()
    (record,) = gateway.stats().slow_calls
    assert record.name == "terminal_info" and record.duration_ms == pytest.approx(350.0)
    assert record.started_monotonic == pytest.approx(1005.002) and not record.failed


def test_a_failed_call_is_counted_per_function_and_logged_when_slow() -> None:
    clock = StepClock()

    class Failing(FakeMt5Api):
        def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
            clock.now += 2.5
            raise RuntimeError("IPC failed")

    gateway = slow_gateway(Failing(), clock)
    with pytest.raises(RuntimeError):
        gateway.initialize(None, timeout_ms=1)
    stats = gateway.stats()
    assert stats.by_function["initialize"].failures == 1
    assert stats.slow_calls[0].failed and stats.slow_calls[0].duration_ms == pytest.approx(2500.0)


def test_the_call_in_flight_is_visible_while_it_runs_and_gone_afterwards() -> None:
    seen: list[tuple[str, float] | None] = []
    clock = StepClock()
    holder: list[Mt5Gateway] = []

    class Probe(FakeMt5Api):
        def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
            clock.now += 1.5
            seen.append(holder[0].stats().in_flight)
            return True

    gateway = slow_gateway(Probe(), clock)
    holder.append(gateway)
    assert gateway.stats().in_flight is None
    gateway.initialize(None, timeout_ms=1)
    assert seen == [("initialize", pytest.approx(1500.0))] and gateway.stats().in_flight is None


def test_calls_overlapping_a_period_include_the_one_still_running() -> None:
    clock = StepClock()
    holder: list[Mt5Gateway] = []
    inside: list[list[str]] = []

    class Slow(FakeMt5Api):
        def terminal_info(self):  # type: ignore[no-untyped-def]
            clock.now += 0.5
            return super().terminal_info()

        def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
            clock.now += 3.0
            inside.append([r.name for r in holder[0].calls_overlapping(1001.0, 1002.0)])
            return True

    gateway = slow_gateway(Slow(), clock)
    holder.append(gateway)
    gateway.terminal_info()  # 1000.0 .. 1000.5
    gateway.initialize(None, timeout_ms=1)  # 1000.5 .. 1003.5 (still running when asked)
    assert [r.name for r in gateway.calls_overlapping(1000.2, 1000.3)] == ["terminal_info"]
    assert [r.name for r in gateway.calls_overlapping(1010.0, 1011.0)] == []
    assert inside == [["initialize"]]  # at that moment it was the call in flight
    assert [r.name for r in gateway.calls_overlapping(1001.0, 1002.0)] == ["initialize"]


def test_the_slow_call_log_is_bounded() -> None:
    clock = StepClock()

    class Slow(FakeMt5Api):
        def tick(self, name: str) -> RawTick | None:
            clock.now += 0.2
            return None

    gateway = slow_gateway(Slow(), clock, slow_call_history=5)
    for _ in range(12):
        gateway.tick("EURUSD")
    records = gateway.stats().slow_calls
    assert len(records) == 5 and records[-1].started_monotonic > records[0].started_monotonic


def test_a_busy_gateway_counts_as_a_failure_of_that_function_too() -> None:
    release = threading.Event()

    class Blocking(FakeMt5Api):
        def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
            release.wait(5)
            return True

    gateway = Mt5Gateway(Blocking(), lock_timeout_seconds=0.05)
    holder = threading.Thread(target=lambda: gateway.initialize(None, timeout_ms=1))
    holder.start()
    time.sleep(0.05)
    with pytest.raises(MT5ConnectionError, match="busy"):
        gateway.tick("EURUSD")
    assert gateway.stats().by_function["tick"].failures == 1
    release.set()
    holder.join()


def test_market_data_snapshot_separates_forming_candle() -> None:
    api = FakeMt5Api()
    api.rates["EURUSD"] = random_walk(100)
    client = MarketDataClient(api, ManualClock())
    snap = client.snapshot("EURUSD", 50)
    assert snap is not None
    assert len(snap.closed) == 50
    assert snap.forming.time == T0 + 99 * 60
    assert int(snap.closed.time[-1]) == snap.forming.time - 60
    api.rates["EURUSD"] = random_walk(1)
    assert client.snapshot("EURUSD", 50) is None  # nothing closed yet
    assert client.snapshot("MISSING", 5) is None


def test_poll_tick_flags_changes_only() -> None:
    api = FakeMt5Api()
    clock = ManualClock()
    client = MarketDataClient(api, clock)
    assert client.poll_tick("EURUSD", None) is None
    api.ticks["EURUSD"] = RawTick(1_800_000_000, 1_800_000_000_100, 1.1, 1.10002)
    first = client.poll_tick("EURUSD", None)
    assert first is not None and first.changed
    again = client.poll_tick("EURUSD", first)
    assert again is not None and not again.changed
    api.ticks["EURUSD"] = RawTick(1_800_000_000, 1_800_000_000_900, 1.1, 1.10002)
    assert client.poll_tick("EURUSD", again).changed  # type: ignore[union-attr]
    api.ticks["EURUSD"] = RawTick(1_800_000_000, 1_800_000_000_900, 1.10001, 1.10002)
    assert client.poll_tick("EURUSD", again).changed  # type: ignore[union-attr]


def test_symbol_spec_and_resolution() -> None:
    api = FakeMt5Api(symbol_list=[make_symbol("EURUSDm"), make_symbol("GBPUSDm", base="GBP")])
    client = MarketDataClient(api, ManualClock())
    res = client.resolve_symbols(["EURUSD", "GBPUSD", "USDJPY"])
    assert res["EURUSD"].broker_symbol == "EURUSDm" and not res["USDJPY"].ok
    spec = client.symbol_spec("EURUSD", "EURUSDm")
    assert spec.broker_symbol == "EURUSDm" and spec.pip_size == pytest.approx(0.0001)
    api.selectable = False
    with pytest.raises(SymbolMappingError, match="Market Watch"):
        client.symbol_spec("EURUSD", "EURUSDm")
    api.symbol_list = []
    with pytest.raises(MT5ConnectionError, match="no symbols"):
        client.resolve_symbols(["EURUSD"])
