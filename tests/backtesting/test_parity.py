"""Live-window parity (audit finding F10): the backtest's whole-history features against the
application's last-N-candles window.

The classification logic is pinned with a scripted simulator (decisions chosen by the test), the
windowing arithmetic with a spy that records exactly which candles each path was given, and the
whole thing once against the real engine on synthetic candles.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from binary_bot.backtesting.analysis import Evaluator
from binary_bot.backtesting.config import BacktestConfig
from binary_bot.backtesting.parity import (
    MAX_EXAMPLES,
    WindowParity,
    not_run,
    publishable,
    sample_bars,
    verify_window_parity,
)
from binary_bot.backtesting.simulator import BacktestSimulator, SimulationParams
from binary_bot.backtesting.types import SimulatedTrade
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.enums import Direction, OutcomeResult, StrategyId
from binary_bot.core.models import Signal
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import MarketView, compute_market_features
from fixtures.backtest_data import ar1_series
from fixtures.factories import make_signal

SETTINGS = AppSettings()
CALL, PUT = Direction.CALL, Direction.PUT
STRONG, WEAK = 0.99, 0.56  # above and below every configured publication threshold


def signal(direction: Direction, quality: float, n: int = 1) -> Signal:
    ids = (
        StrategyId.TREND_CONTINUATION,
        StrategyId.STRUCTURE_LIQUIDITY,
        StrategyId.STATISTICAL_REVERSION,
    )
    return make_signal(direction=direction, quality=quality, strategies=ids[:n])


# ------------------------------------------------------------------------------ publishable


@pytest.mark.parametrize("n", [1, 2, 3])
@pytest.mark.parametrize("quality", [0.0, 0.55, 0.59999, 0.6, 0.64999, 0.65, 0.70, 0.99999, 1.0])
def test_publishable_follows_the_rule_the_backtest_applies_to_its_own_trades(
    n: int, quality: float
) -> None:
    filters = SETTINGS.filters.model_copy(
        update={"min_quality_single": 0.65, "min_quality_multi": 0.60}
    )
    settings = SETTINGS.model_copy(update={"filters": filters})
    as_trade = SimulatedTrade(
        index=0,
        target_open_server=60,
        direction=CALL,
        quality=quality,
        n_strategies=n,
        strategies=(StrategyId.TREND_CONTINUATION,),
        setups=(),
        trend="SIDEWAYS",
        volatility="NORMAL",
        unstable=False,
        hour_server=0,
        outcome=OutcomeResult.WIN,
        entry=1.1,
        expiry=1.1001,
        net_move_points=1.0,
        signal_id="BB1M-00000000000000000000",
    )
    evaluator = Evaluator(settings, BacktestConfig())
    assert publishable(signal(CALL, quality, n), filters) == bool(evaluator.configured([as_trade]))


def test_publishable_uses_the_single_threshold_for_one_strategy_and_the_multi_one_for_more() -> (
    None
):
    filters = SETTINGS.filters.model_copy(
        update={"min_quality_single": 0.70, "min_quality_multi": 0.60}
    )
    assert not publishable(signal(CALL, 0.65, 1), filters)
    assert publishable(signal(CALL, 0.65, 2), filters)
    assert publishable(signal(CALL, 0.70, 1), filters)  # exactly at the threshold counts


# --------------------------------------------------------------------------------- sampling


def test_sampling_never_goes_before_the_window_or_past_the_last_bar() -> None:
    signals, others = sample_bars(
        [10, 600, 1999, 2000, 2500, 3000, 9000], 600, 3000, window=2000, per_group=50, seed=1
    )
    # 10, 600 and 1999 have no full window; 9000 is past the end; the last bar itself still counts
    assert signals == [2000, 2500, 3000]
    assert others and min(others) >= 2000 and max(others) <= 3000
    first_beyond, _ = sample_bars([100, 800, 1500], 700, 2000, window=500, per_group=5, seed=1)
    assert first_beyond == [800, 1500]  # `first` is the bound when it lies beyond the window


def test_signal_bars_are_spread_evenly_and_the_others_are_a_seeded_random_draw() -> None:
    signal_bars = list(range(2100, 2300))
    signals, others = sample_bars(signal_bars, 600, 4000, window=2000, per_group=5, seed=3)
    assert signals == [2100, 2150, 2200, 2249, 2299]
    assert len(others) == 5 and others == sorted(others)
    assert not set(others) & set(signal_bars)  # "other" means no signal in the backtest path
    assert all(2000 <= i <= 4000 for i in others)
    pool = np.setdiff1d(np.arange(2000, 4001), np.asarray(signal_bars))
    drawn = np.random.default_rng(3).choice(pool, size=5, replace=False)
    assert others == sorted(int(x) for x in drawn)  # seeded with the run's seed, nothing else
    again = sample_bars(signal_bars, 600, 4000, window=2000, per_group=5, seed=3)
    assert again == (signals, others)
    assert sample_bars(signal_bars, 600, 4000, window=2000, per_group=5, seed=4)[1] != others


def test_fewer_candidates_than_the_cap_are_all_used() -> None:
    signals, others = sample_bars([2100, 2200], 600, 2004, window=2000, per_group=50, seed=1)
    assert signals == [2100, 2200][:0] or signals == []  # beyond `last`: none qualify
    assert others == [2000, 2001, 2002, 2003, 2004]  # the whole pool, signal-free bars only
    signals, others = sample_bars([2001, 2003], 600, 2004, window=2000, per_group=50, seed=1)
    assert signals == [2001, 2003] and others == [2000, 2002, 2004]


def test_a_single_bar_beyond_the_window_is_still_sampled() -> None:
    assert sample_bars([], 600, 2000, window=2000, per_group=5, seed=1) == ([], [2000])
    assert sample_bars([2000], 600, 2000, window=2000, per_group=5, seed=1) == ([2000], [])


@pytest.mark.parametrize(
    ("first", "last", "per_group"),
    [(600, 1999, 50), (600, 5000, 0), (600, 5000, -3), (3000, 2500, 5)],
)
def test_nothing_is_sampled_when_nothing_can_be_compared(
    first: int, last: int, per_group: int
) -> None:
    assert sample_bars([2100], first, last, window=2000, per_group=per_group, seed=1) == ([], [])


# ---------------------------------------------------------------------- classification


WINDOW = 700
SERIES = ar1_series(WINDOW + 400, 0.2, seed=5)
FEATURES = compute_market_features(SERIES, SETTINGS.features)


def key(i: int) -> int:
    return int(SERIES.time[i])


@dataclass
class ScriptedSimulator:
    """Decisions come from tables keyed by the analysed candle's open time; every call is recorded."""

    full: Mapping[int, Signal] = field(default_factory=dict)
    live: Mapping[int, Signal] = field(default_factory=dict)
    settings: AppSettings = field(default_factory=AppSettings)
    calls: list[tuple[str, int, CandleArrays, MarketView]] = field(default_factory=list)

    def decide(self, candles: CandleArrays, i: int, view: MarketView) -> Any:
        path = "live" if len(candles) == WINDOW else "full"
        self.calls.append((path, i, candles, view))
        table = self.live if path == "live" else self.full
        return SimpleNamespace(signal=table.get(int(candles.time[i])))


def run_parity(sim: ScriptedSimulator, signal_bars: list[int], per_group: int = 4) -> WindowParity:
    return verify_window_parity(
        sim,  # type: ignore[arg-type]
        SERIES,
        FEATURES,
        signal_bars,
        first=600,
        last=len(SERIES) - 2,
        window=WINDOW,
        per_group=per_group,
        seed=9,
    )


def test_every_kind_of_disagreement_is_counted_and_only_publishable_ones_are_material() -> None:
    a, b, c, d, e = WINDOW + 10, WINDOW + 20, WINDOW + 30, WINDOW + 40, WINDOW + 50
    sim = ScriptedSimulator(
        full={
            key(a): signal(CALL, 0.70),  # agreed, 0.02 apart
            key(b): signal(CALL, STRONG),  # lost in the window
            key(d): signal(CALL, STRONG),  # flipped
            key(e): signal(CALL, WEAK),  # lost, but never publishable
        },
        live={
            key(a): signal(CALL, 0.68),
            key(c): signal(PUT, STRONG),  # invented
            key(d): signal(PUT, STRONG),
        },
    )
    par = run_parity(sim, [a, b, c, d, e], per_group=5)
    assert (par.signal_bars_checked, par.other_bars_checked, par.checked) == (5, 5, 10)
    assert par.both_signal == 1 and par.both_none == 5
    assert (par.lost_in_window, par.invented_in_window, par.direction_flips) == (2, 1, 1)
    assert par.differences == 4 and par.material_differences == 3  # the WEAK one is not material
    assert par.max_score_difference == pytest.approx(0.02)
    assert not par.passed
    assert par.window_bars == WINDOW
    assert par.note == (
        f"5 bars with a signal and 5 other bars were decided twice: from the features over the whole "
        f"history (as the backtest does) and from the last {WINDOW} candles only (as the application "
        "does). 6 decisions were identical, 4 differed, 3 of them where a signal would have been "
        "published at the configured thresholds. Largest score difference where both paths had a "
        "signal: 0.020."
    )


def when(i: int) -> str:
    return datetime.fromtimestamp(int(SERIES.time[i]) + 60, tz=UTC).strftime("%Y-%m-%d %H:%M")


def test_examples_show_both_decisions_in_plain_words() -> None:
    b, c, d = WINDOW + 20, WINDOW + 30, WINDOW + 40
    sim = ScriptedSimulator(
        full={key(b): signal(CALL, STRONG, 2), key(d): signal(CALL, 0.8)},
        live={key(c): signal(PUT, 0.91), key(d): signal(PUT, 0.8, 3)},
    )
    par = run_parity(sim, [b, c, d], per_group=3)
    assert par.examples == (
        f"{when(b)}: whole history CALL 0.990 (2 strategies); live window no signal",
        f"{when(c)}: whole history no signal; live window PUT 0.910 (1 strategy)",
        f"{when(d)}: whole history CALL 0.800 (1 strategy); live window PUT 0.800 (3 strategies)",
    )


def test_at_most_five_examples_are_kept_but_every_difference_is_counted() -> None:
    bars = list(range(WINDOW + 10, WINDOW + 18))
    sim = ScriptedSimulator(full={key(i): signal(CALL, STRONG) for i in bars})
    par = run_parity(sim, bars, per_group=10)
    assert MAX_EXAMPLES == 5 and len(par.examples) == 5
    assert (
        par.lost_in_window == 8 and par.material_differences == 8 and par.signal_bars_checked == 8
    )


def test_differences_that_would_never_have_been_published_do_not_fail_the_check() -> None:
    bars = [WINDOW + 10, WINDOW + 20]
    sim = ScriptedSimulator(
        full={key(bars[0]): signal(CALL, WEAK)}, live={key(bars[1]): signal(PUT, WEAK)}
    )
    par = run_parity(sim, bars)
    assert par.differences == 2 and par.material_differences == 0 and par.passed


def test_a_quiet_series_without_any_signal_is_still_compared_on_other_bars() -> None:
    par = run_parity(ScriptedSimulator(), [], per_group=3)
    assert (par.signal_bars_checked, par.other_bars_checked, par.checked) == (0, 3, 3)
    assert par.passed and "0 bars with a signal and 3 other bars" in par.note


def test_a_series_where_every_decision_bar_had_a_signal_is_still_compared() -> None:
    bars = [WINDOW, WINDOW + 1, WINDOW + 2]
    sim = ScriptedSimulator()
    par = verify_window_parity(
        sim,  # type: ignore[arg-type]
        SERIES,
        FEATURES,
        bars,
        first=600,
        last=WINDOW + 2,
        window=WINDOW,
        per_group=5,
        seed=1,
    )
    assert (par.signal_bars_checked, par.other_bars_checked) == (3, 0)


def test_the_largest_score_gap_is_reported_whatever_the_order_of_the_bars() -> None:
    bars = [WINDOW + 10, WINDOW + 20, WINDOW + 30]
    gaps = (0.05, 0.01, 0.03)
    sim = ScriptedSimulator(
        full={key(b): signal(CALL, 0.90) for b in bars},
        live={key(b): signal(CALL, 0.90 - g) for b, g in zip(bars, gaps, strict=True)},
    )
    par = run_parity(sim, bars, per_group=3)
    assert par.both_signal == 3 and par.max_score_difference == pytest.approx(0.05)


@pytest.mark.parametrize(("full_q", "live_q"), [(STRONG, WEAK), (WEAK, STRONG)])
def test_a_flip_is_material_when_either_side_would_have_been_published(
    full_q: float, live_q: float
) -> None:
    bar = WINDOW + 10
    sim = ScriptedSimulator(
        full={key(bar): signal(CALL, full_q)}, live={key(bar): signal(PUT, live_q)}
    )
    par = run_parity(sim, [bar], per_group=1)
    assert par.direction_flips == 1 and par.material_differences == 1 and not par.passed


def test_identical_decisions_pass_and_report_no_score_gap_when_there_is_no_shared_signal() -> None:
    par = run_parity(ScriptedSimulator(), [WINDOW + 10], per_group=3)
    assert par.checked == 4 and par.both_none == 4 and par.both_signal == 0
    assert par.differences == 0 and par.passed and par.max_score_difference is None
    assert par.note.endswith("4 decisions were identical, 0 differed.")


# ----------------------------------------------------------------------------- windowing


def test_each_path_is_given_exactly_the_candles_it_would_have_live() -> None:
    sim = ScriptedSimulator()
    bars = [WINDOW + 5, WINDOW + 250]
    run_parity(sim, bars, per_group=2)
    full_calls = [c for c in sim.calls if c[0] == "full"]
    live_calls = [c for c in sim.calls if c[0] == "live"]
    assert len(full_calls) == len(live_calls) == len(sim.calls) // 2 >= 4
    for (_, i_full, candles_full, view_full), (_, i_live, candles_live, view_live) in zip(
        full_calls, live_calls, strict=True
    ):
        assert candles_full is SERIES and view_full.index == i_full  # the backtest path
        assert len(view_full.m1) == i_full + 1
        # the live path: the last WINDOW candles ending at the very same bar
        assert i_live == WINDOW - 1 and len(candles_live) == WINDOW
        assert int(candles_live.time[-1]) == int(SERIES.time[i_full])
        assert int(candles_live.time[0]) == int(SERIES.time[i_full - WINDOW + 1])
        assert np.array_equal(candles_live.close, SERIES.close[i_full - WINDOW + 1 : i_full + 1])
        assert len(view_live.m1) == WINDOW and view_live.index == WINDOW - 1


def test_bars_are_judged_in_the_order_signal_bars_then_other_bars() -> None:
    sim = ScriptedSimulator()
    run_parity(sim, [WINDOW + 30, WINDOW + 10], per_group=2)
    full_bars = [i for path, i, *_ in sim.calls if path == "full"]
    assert full_bars[:2] == [WINDOW + 10, WINDOW + 30]  # signal bars first, in time order
    assert full_bars[2:] == sorted(full_bars[2:])


# ------------------------------------------------------------------------- not measurable


def test_switched_off_and_too_short_series_are_reported_as_not_measured() -> None:
    off = run_parity(ScriptedSimulator(), [WINDOW + 10], per_group=0)
    assert off.note == "not measured: switched off (parity_checks = 0)"
    assert off.checked == 0 and not off.passed and off.max_score_difference is None
    short = verify_window_parity(
        ScriptedSimulator(),  # type: ignore[arg-type]
        SERIES,
        FEATURES,
        [],
        first=600,
        last=WINDOW - 50,
        window=WINDOW,
        per_group=5,
        seed=1,
    )
    assert short.note == (
        f"not measured: the evaluated series has no decision bar beyond the live window of {WINDOW} candles"
    )
    assert not_run(123, "why") == WindowParity(
        123, 0, 0, 0, 0, 0, 0, 0, 0, None, (), "not measured: why"
    )


# ----------------------------------------------------------------------- the real engine


@pytest.mark.slow
def test_the_real_engine_decides_the_same_from_the_window_on_synthetic_candles() -> None:
    window = 1100
    m1 = ar1_series(2600, 0.3, seed=11)
    sim = BacktestSimulator(SETTINGS, SimulationParams(1e-5, 300, 0.55, "EURUSD"))
    mf = compute_market_features(m1, SETTINGS.features)
    result = sim.run(m1, features=mf)
    par = verify_window_parity(
        sim,
        m1,
        mf,
        [t.index for t in result.trades],
        first=result.summary.first_index,
        last=result.summary.last_index,
        window=window,
        per_group=20,
        seed=1,
    )
    assert par.signal_bars_checked == 20 and par.other_bars_checked == 20
    assert par.passed and par.differences == 0 and par.both_signal == 20
    assert par.max_score_difference is not None and par.max_score_difference < 0.05
