"""The live-terminal suite, rehearsed end to end against a clock-driven double of the MetaTrader5 module.

A healthy simulated market must pass every check; each injected fault must be caught by the check that is
meant to catch it. This validates the suite's own logic before anyone spends time running it on a real
terminal. (Passing proves our logic, not compatibility with a real terminal.)
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from binary_bot.core.clock import ServerClock
from binary_bot.diagnostics.checks import (
    CheckResult,
    CheckStatus,
    check_boundary_detection,
)
from binary_bot.infrastructure.mt5.api import Mt5Gateway, RealMt5Api
from binary_bot.infrastructure.mt5.market_data import MarketDataClient
from fixtures.clocks import ManualClock
from fixtures.live_observations import (
    Observation,
    judge_current_minute,
    judge_observation,
    observe,
    watch_boundary,
)
from fixtures.realtime_mt5_module import FAULTS, RealtimeMt5Module

PASS, WARN, FAIL, SKIP = CheckStatus.PASS, CheckStatus.WARN, CheckStatus.FAIL, CheckStatus.SKIP
FIVE = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")
BROKERS = {pair: pair + "m" for pair in FIVE}
MONDAY_10_00_20 = datetime(2027, 1, 18, 10, 0, 20, tzinfo=UTC)  # the market is open


class Sim:
    """The module double, the real adapter over it, and a manual clock that `sleep` advances."""

    def __init__(self, fault: str | None = None) -> None:
        self.clock = ManualClock(MONDAY_10_00_20)
        self.module = RealtimeMt5Module(
            BROKERS, now=lambda: self.clock.now_utc().timestamp(), fault=fault
        )
        self.gateway = Mt5Gateway(RealMt5Api(self.module))
        self.market = MarketDataClient(self.gateway, self.clock)

    def sleep(self, seconds: float) -> None:
        self.clock.advance(seconds)

    def observe(self) -> Observation:
        return observe(self.market, FIVE, self.clock, sleep=self.sleep, closed_bars=500)

    def judge(self, observation: Observation) -> dict[str, CheckResult]:
        results = judge_observation(
            observation,
            expected=FIVE,
            terminal=self.gateway.terminal_info(),
            weekly_closure=False,
        )
        results.update(judge_current_minute(self.market, observation, self.clock, sleep=self.sleep))
        return results

    def boundary(self) -> CheckResult:
        def forming(pair: str) -> int | None:
            snapshot = self.market.snapshot(BROKERS[pair], 1)
            return None if snapshot is None else snapshot.forming.time

        delays, _ = watch_boundary(
            forming,
            FIVE,
            now=lambda: self.clock.now_utc().timestamp(),
            sleep=self.sleep,
        )
        return check_boundary_detection(delays, limit_s=3.0)


@pytest.fixture
def healthy() -> tuple[Sim, dict[str, CheckResult]]:
    sim = Sim()
    results = sim.judge(sim.observe())
    results["boundary"] = sim.boundary()
    return sim, results


def test_a_healthy_simulated_market_passes_every_check(
    healthy: tuple[Sim, dict[str, CheckResult]],
) -> None:
    _, results = healthy
    not_passed = {k: (r.status.value, r.detail) for k, r in results.items() if r.status is not PASS}
    assert not_passed == {}
    expected = {"terminal", "symbols", "offset", "ticks", "sync", "boundary"}
    expected |= {f"{kind}:{pair}" for kind in ("history", "minute") for pair in FIVE}
    assert set(results) == expected


def test_the_measured_offset_equals_the_simulated_brokers_offset(
    healthy: tuple[Sim, dict[str, CheckResult]],
) -> None:
    _, results = healthy
    assert results["offset"].data["offset_seconds"] == 7200
    assert results["offset"].data["offset_hours"] == 2.0


def test_the_observation_adds_the_pairs_to_market_watch_and_nothing_else(
    healthy: tuple[Sim, dict[str, CheckResult]],
) -> None:
    sim, _ = healthy
    assert set(sim.module.calls) <= {
        "symbols_get",
        "symbol_select",
        "symbol_info",
        "symbol_info_tick",
        "copy_rates_from_pos",
        "terminal_info",
    }


def failing(results: dict[str, CheckResult]) -> dict[str, CheckStatus]:
    return {k: r.status for k, r in results.items() if r.status in (WARN, FAIL)}


def test_bar_times_in_utc_while_ticks_use_the_server_clock_are_caught() -> None:
    sim = Sim("bars_in_utc")
    results = sim.judge(sim.observe())
    assert all(results[f"minute:{p}"].status is FAIL for p in FIVE)
    assert "old" in results["minute:EURUSD"].detail  # two hours behind the measured server time


def test_stale_history_with_flowing_ticks_is_caught() -> None:
    sim = Sim("stale_history")
    results = sim.judge(sim.observe())
    assert all(results[f"minute:{p}"].status is FAIL for p in FIVE)
    assert "30 minutes old" in results["minute:EURUSD"].detail


def test_a_forming_candle_that_leaks_into_the_closed_series_is_caught() -> None:
    sim = Sim("forming_in_closed")
    results = sim.judge(sim.observe())
    assert all(results[f"history:{p}"].status is FAIL for p in FIVE)


def test_one_pair_a_minute_behind_the_others_is_caught_even_after_the_retries() -> None:
    sim = Sim("unsynchronised")
    results = sim.judge(sim.observe())
    assert results["sync"].status is WARN and "USDJPY" not in results["sync"].detail
    assert "AUDUSD" in results["sync"].detail  # the persistent WARN survives 3 spaced attempts


def test_a_silent_market_is_not_mistaken_for_a_working_one() -> None:
    sim = Sim("no_ticks")
    results = sim.judge(sim.observe())
    assert results["ticks"].status is FAIL
    assert results["offset"].status is SKIP  # nothing fresh to measure it from
    assert all(results[f"minute:{p}"].status is SKIP for p in FIVE)


def test_slow_candle_creation_is_reported_as_a_slow_boundary() -> None:
    sim = Sim("slow_candle")
    sim.judge(sim.observe())
    result = sim.boundary()
    assert result.status is WARN and result.data["worst_seconds"] >= 6.0


def test_a_terminal_that_is_not_connected_to_its_trade_server_is_caught() -> None:
    sim = Sim("disconnected")
    results = sim.judge(sim.observe())
    assert results["terminal"].status is FAIL


def test_every_fault_the_double_offers_is_exercised_by_a_test_here() -> None:
    exercised = {
        "bars_in_utc",
        "stale_history",
        "forming_in_closed",
        "unsynchronised",
        "no_ticks",
        "slow_candle",
        "disconnected",
    }
    assert set(FAULTS) == exercised


def test_the_double_refuses_an_unknown_fault_name() -> None:
    with pytest.raises(ValueError, match="unknown fault"):
        RealtimeMt5Module(BROKERS, fault="typo")


def test_watch_boundary_waits_out_a_boundary_that_is_too_close() -> None:
    clock = ManualClock(datetime(2027, 1, 18, 10, 0, 57, tzinfo=UTC))  # 3 s before the boundary
    seen: list[float] = []
    state = {"open": 600}

    def forming(pair: str) -> int:
        seen.append(clock.now_utc().timestamp() % 60)
        return state["open"]

    def sleep(seconds: float) -> None:
        clock.advance(seconds)
        if clock.now_utc().timestamp() % 60 >= 1.0 and clock.now_utc().second >= 1:
            state["open"] = 660

    delays, undetected = watch_boundary(
        forming, ("EURUSD",), now=lambda: clock.now_utc().timestamp(), sleep=sleep, timeout_s=70
    )
    assert seen[0] >= 1.0, "the baseline must be taken after the too-close boundary has passed"
    assert delays or undetected == ["EURUSD"]  # either seen moving, or reported as never moving


def test_watch_boundary_reports_pairs_that_never_move() -> None:
    clock = ManualClock(datetime(2027, 1, 18, 10, 0, 10, tzinfo=UTC))
    delays, undetected = watch_boundary(
        lambda pair: 600,
        ("EURUSD", "GBPUSD"),
        now=lambda: clock.now_utc().timestamp(),
        sleep=clock.advance,
        timeout_s=5.0,
    )
    assert delays == {} and undetected == ["EURUSD", "GBPUSD"]


def test_the_server_clock_inside_the_observation_is_a_fresh_instance_per_observation() -> None:
    sim = Sim()
    first, second = sim.observe(), sim.observe()
    assert (
        isinstance(first.server_clock, ServerClock)
        and first.server_clock is not second.server_clock
    )
