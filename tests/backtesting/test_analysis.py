"""Partitioning, threshold selection, walk-forward, segmentation and diagnostics, driven by hand-built
trades so every expected number is known by construction."""

from __future__ import annotations

import dataclasses
import itertools

import numpy as np
import pytest

from binary_bot.backtesting.analysis import (
    Evaluator,
    Partition,
    make_partitions,
    partition_decay,
    run_walk_forward,
    score_calibration,
    segment_trades,
    select_on_development,
    settlement_sensitivity,
    walk_forward_folds,
)
from binary_bot.backtesting.config import BacktestConfig, SplitConfig, WalkForwardConfig
from binary_bot.backtesting.types import SimulatedTrade
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.enums import Direction, OutcomeResult, StrategyId
from fixtures.backtest_data import ar1_series

W, L = OutcomeResult.WIN, OutcomeResult.LOSS
SETTINGS = AppSettings()


def trade(
    index: int,
    outcome: OutcomeResult,
    quality: float = 0.7,
    *,
    strategy: StrategyId = StrategyId.TREND_CONTINUATION,
    direction: Direction = Direction.CALL,
    n: int = 1,
    trend: str = "SIDEWAYS",
) -> SimulatedTrade:
    return SimulatedTrade(
        index=index,
        target_open_server=1_800_000_000 + 60 * (index + 1),
        direction=direction,
        quality=quality,
        n_strategies=n,
        strategies=(strategy,),
        setups=("pullback_resume_up",),
        trend=trend,
        volatility="NORMAL",
        unstable=False,
        hour_server=(index // 60) % 24,
        outcome=outcome,
        entry=1.1,
        expiry=1.1001,
        net_move_points=10.0,
        signal_id=f"BB1M-{index:020d}",
    )


def outcomes(rate: float, n: int, start: int = 0, *, seed: int = 0, **kw) -> list[SimulatedTrade]:  # type: ignore[no-untyped-def]
    """n trades whose win share is exactly `rate`, in a seeded random order, at consecutive indices."""
    wins = round(rate * n)
    flags = np.array([True] * wins + [False] * (n - wins))
    np.random.default_rng(seed).shuffle(flags)
    return [trade(start + k, W if flags[k] else L, **kw) for k in range(n)]


def evaluator(**overrides) -> Evaluator:  # type: ignore[no-untyped-def]
    cfg = BacktestConfig(
        min_trades_conclusive=100, min_trades_selection=40, min_segment_trades=30, **overrides
    )
    return Evaluator(SETTINGS, cfg)


# ---------------------------------------------------------------------------- partitions


def test_partitions_are_chronological_disjoint_and_separated_by_the_embargo() -> None:
    p = make_partitions(
        1000, 10999, SplitConfig(train_fraction=0.5, validation_fraction=0.25, embargo_bars=60)
    )
    tr, va, oos = p["train"], p["validation"], p["oos"]
    assert tr.start == 1000 and tr.size == 5000 and va.size == 2500
    assert va.start - tr.stop == 60 and oos.start - va.stop == 60
    assert oos.stop == 11000 and oos.size == 11000 - oos.start
    assert not any(tr.contains(i) and va.contains(i) for i in range(1000, 11000))
    assert (
        tr.stop <= va.start < va.stop <= oos.start < oos.stop
    )  # strictly increasing: no shuffling


def test_partition_helpers_and_empty_range() -> None:
    p = Partition("x", 10, 20)
    assert (
        p.size == 10
        and p.contains(10)
        and p.contains(19)
        and not p.contains(20)
        and not p.contains(9)
    )
    assert Partition("e", 5, 3).size == 0
    empty = make_partitions(10, 5, SplitConfig())
    assert all(part.size == 0 for part in empty.values())


def test_split_must_leave_an_out_of_sample_share() -> None:
    with pytest.raises(ValueError, match="out-of-sample"):
        SplitConfig(train_fraction=0.7, validation_fraction=0.3)


def test_walk_forward_windows_roll_without_overlap_and_never_look_ahead() -> None:
    cfg = WalkForwardConfig(train_bars=1000, test_bars=500, embargo_bars=50)
    folds = walk_forward_folds(0, 5999, cfg)
    assert len(folds) >= 5
    for f in folds:
        assert f.train.stop + 50 == f.test.start  # embargo between training and test
        assert f.train.stop <= f.test.start and f.test.stop <= 6000
        assert f.train.size == 1000 and f.test.size == 500
    assert all(a.test.stop == b.test.start for a, b in itertools.pairwise(folds))  # tests tile
    anchored = walk_forward_folds(
        0, 5999, WalkForwardConfig(train_bars=1000, test_bars=500, anchored=True)
    )
    assert (
        all(f.train.start == 0 for f in anchored)
        and anchored[-1].train.size > anchored[0].train.size
    )
    assert walk_forward_folds(0, 900, cfg) == []


# ---------------------------------------------------------------------------- evaluator


def test_configured_thresholds_depend_on_agreement() -> None:
    ev = evaluator()
    f = SETTINGS.filters
    trades = [
        trade(0, W, f.min_quality_single - 0.01),
        trade(1, W, f.min_quality_single),
        trade(2, W, f.min_quality_multi - 0.01, n=2),
        trade(3, W, f.min_quality_multi, n=2),
    ]
    assert [t.index for t in ev.configured(trades)] == [1, 3]
    assert [t.index for t in Evaluator.at_threshold(trades, 0.62)] == [1]


def test_stats_use_the_assumed_break_even() -> None:
    ev = evaluator()
    s = ev.stats(outcomes(0.5, 200))
    assert s.break_even == pytest.approx(1 / 1.8) and s.win_rate == 0.5


# ---------------------------------------------------------------------------- selection


def test_selection_picks_the_threshold_that_is_good_in_both_partitions() -> None:
    ev = evaluator()
    train: list[SimulatedTrade] = []
    val: list[SimulatedTrade] = []
    # quality >= 0.8 trades win 70% in both partitions; lower-quality trades win 50%
    for part, offset in ((train, 0), (val, 10_000)):
        part += outcomes(0.5, 120, offset, quality=0.60, seed=1)
        part += outcomes(0.7, 80, offset + 200, quality=0.82, seed=2)
    sel = select_on_development(train, val, ev)
    # 0.65 ... 0.80 keep exactly the same (strong) trades and tie; the lowest wins: the largest sample
    assert sel.threshold == 0.65 and "worse-partition" in sel.reason
    by_threshold = {r.threshold: r for r in sel.sweep}
    assert (
        by_threshold[0.55].train.win_rate is not None and by_threshold[0.55].train.win_rate < 0.65
    )
    assert by_threshold[0.65].train.win_rate == pytest.approx(0.7)
    assert by_threshold[0.65].train.decided == by_threshold[0.80].train.decided == 80
    assert [r.threshold for r in sel.sweep] == list(ev.cfg.threshold_grid)
    assert all(
        not hasattr(r, "oos") for r in sel.sweep
    )  # no out-of-sample column to cherry-pick from


def test_selection_abstains_when_nothing_beats_break_even() -> None:
    ev = evaluator()
    train = outcomes(0.50, 200, 0, quality=0.7, seed=3)
    val = outcomes(0.52, 200, 10_000, quality=0.7, seed=4)
    sel = select_on_development(train, val, ev)
    assert sel.threshold is None and "abstain" in sel.reason


def test_selection_requires_the_edge_in_both_partitions_maximin() -> None:
    ev = evaluator()
    train = outcomes(0.80, 200, 0, quality=0.7, seed=5)  # great in training...
    val = outcomes(0.40, 200, 10_000, quality=0.7, seed=6)  # ...terrible in validation
    assert select_on_development(train, val, ev).threshold is None


def test_selection_ignores_thresholds_with_too_few_trades() -> None:
    ev = evaluator()
    train = outcomes(0.55, 200, 0, quality=0.6, seed=7) + outcomes(
        1.0, 10, 500, quality=0.9, seed=8
    )
    val = outcomes(0.55, 200, 10_000, quality=0.6, seed=9) + outcomes(
        1.0, 10, 10_500, quality=0.9, seed=10
    )
    sel = select_on_development(train, val, ev)
    assert sel.threshold not in (0.8, 0.85)  # 10 perfect trades are not enough to earn a threshold
    assert select_on_development([], [], ev).threshold is None


def test_selection_never_touches_trades_outside_the_arguments() -> None:
    ev = evaluator()
    train = outcomes(0.5, 100, 0, seed=11)
    val = outcomes(0.5, 100, 5_000, seed=12)
    first = select_on_development(train, val, ev)
    oos_extra = outcomes(1.0, 500, 20_000, seed=13)  # irrelevant by construction: never passed in
    assert (
        select_on_development(train, val, ev).threshold == first.threshold and len(oos_extra) == 500
    )


# ---------------------------------------------------------------------------- walk-forward


def test_walk_forward_scores_each_fold_on_unseen_data_only() -> None:
    ev = evaluator()
    cfg = WalkForwardConfig(train_bars=1000, test_bars=500, embargo_bars=10)
    trades: list[SimulatedTrade] = []
    for start in range(0, 6000, 100):
        trades += outcomes(0.5, 30, start, quality=0.7, seed=start)
    res = run_walk_forward(trades, 0, 5999, ev, cfg)
    assert res is not None and res.folds_total == len(res.folds) >= 5
    for fold in res.folds:
        assert fold.train[1] + 10 == fold.test[0]
        n_test = sum(1 for t in trades if fold.test[0] <= t.index < fold.test[1])
        assert fold.test_fixed.n_signals <= n_test
    assert res.pooled_fixed.n_signals == sum(f.test_fixed.n_signals for f in res.folds)
    assert res.folds_abstained == res.folds_total  # a 50% world never earns a threshold
    assert res.pooled_selected.n_signals == 0 and "abstained" in res.note


def test_walk_forward_returns_none_without_room_for_a_fold() -> None:
    assert (
        run_walk_forward([], 0, 100, evaluator(), WalkForwardConfig(train_bars=1000, test_bars=500))
        is None
    )


def test_walk_forward_selects_on_training_and_reports_the_test_result_honestly() -> None:
    ev = evaluator()
    cfg = WalkForwardConfig(train_bars=2000, test_bars=1000, embargo_bars=10)
    trades: list[SimulatedTrade] = []
    for start in range(0, 6000, 50):
        # weak scores (0.64: passes the configured floor, fails the 0.65 grid step): coin flips
        trades += outcomes(0.5, 10, start, quality=0.64, seed=start)
        # strong scores: a real edge
        trades += outcomes(0.7, 10, start + 20, quality=0.82, seed=start + 1)
    res = run_walk_forward(trades, 0, 5999, ev, cfg)
    assert res is not None and res.folds_abstained == 0
    assert all(f.selected_threshold == 0.65 for f in res.folds)  # lowest of the tied thresholds
    assert res.pooled_selected.win_rate == pytest.approx(0.7, abs=0.02)
    assert res.pooled_fixed.win_rate == pytest.approx(
        0.6, abs=0.02
    )  # configured thresholds keep both groups
    assert res.pooled_selected.n_signals < res.pooled_fixed.n_signals
    assert res.folds_fixed_with_trades == res.folds_total


# ---------------------------------------------------------------------------- segmentation


def test_segmentation_applies_multiple_testing_correction() -> None:
    ev = evaluator()
    dev: list[SimulatedTrade] = []
    oos: list[SimulatedTrade] = []
    # one genuinely strong segment among many null ones
    dev += outcomes(0.78, 150, 0, strategy=StrategyId.STRUCTURE_LIQUIDITY, seed=1)
    oos += outcomes(0.78, 60, 10_000, strategy=StrategyId.STRUCTURE_LIQUIDITY, seed=2)
    for k, sid in enumerate(
        (
            StrategyId.TREND_CONTINUATION,
            StrategyId.VOLATILITY_MOMENTUM,
            StrategyId.ADVANCED_PRICE_ACTION,
        )
    ):
        dev += outcomes(0.52, 150, 1_000 + 200 * k, strategy=sid, seed=10 + k)
        oos += outcomes(0.50, 60, 11_000 + 200 * k, strategy=sid, seed=20 + k)
    rows = segment_trades(dev, oos, ev)
    strat = {r.key: r for r in rows if r.dimension == "strategy"}
    strong = strat[StrategyId.STRUCTURE_LIQUIDITY.value]
    assert strong.survives_correction and strong.persists_oos is True
    assert strong.p_adjusted is not None and strong.p_adjusted < 0.05
    for sid in ("trend_continuation", "volatility_momentum", "advanced_price_action"):
        assert not strat[sid].survives_correction and strat[sid].persists_oos is False
    assert {r.dimension for r in rows} >= {
        "strategy",
        "setup",
        "direction",
        "trend_regime",
        "volatility",
        "agreement",
        "server_hour",
        "quality",
    }


def test_small_segments_are_not_reported_and_thin_oos_is_not_judged() -> None:
    ev = evaluator()
    dev = outcomes(0.9, 20, 0, strategy=StrategyId.STRUCTURE_LIQUIDITY) + outcomes(
        0.5, 100, 500, strategy=StrategyId.TREND_CONTINUATION, seed=3
    )
    rows = segment_trades(dev, outcomes(0.5, 5, 9000, strategy=StrategyId.TREND_CONTINUATION), ev)
    keys = {r.key for r in rows if r.dimension == "strategy"}
    assert keys == {"trend_continuation"}  # 20 trades < min_segment_trades
    assert (
        next(r for r in rows if r.dimension == "strategy").persists_oos is None
    )  # only 5 OOS trades


def test_false_discovery_control_on_pure_noise() -> None:
    ev = evaluator()
    rng = np.random.default_rng(3)
    dev: list[SimulatedTrade] = []
    for k in range(600):
        dev.append(
            trade(
                k,
                W if rng.random() < 0.5 else L,
                float(rng.uniform(0.55, 0.9)),
                strategy=list(StrategyId)[k % 5],
                direction=Direction.CALL if k % 2 else Direction.PUT,
                n=1 + k % 2,
                trend=["SIDEWAYS", "WEAK_TREND", "STRONG_UPTREND"][k % 3],
            )
        )
    rows = segment_trades(dev, [], ev)
    assert len(rows) > 10 and not any(r.survives_correction for r in rows)


# ---------------------------------------------------------------------------- diagnostics


def test_calibration_detects_an_informative_score_and_an_uninformative_one() -> None:
    rng = np.random.default_rng(0)
    informative: list[SimulatedTrade] = []
    noise: list[SimulatedTrade] = []
    for k in range(800):
        q = float(rng.uniform(0.55, 0.95))
        informative.append(trade(k, W if rng.random() < (0.35 + 0.6 * (q - 0.55)) else L, q))
        noise.append(trade(k, W if rng.random() < 0.5 else L, q))
    good = score_calibration(informative)
    assert good.informative and good.spearman_rho is not None and good.spearman_rho > 0.1
    assert (
        len(good.buckets) == 4
        and good.buckets[-1].win_rate is not None
        and good.buckets[0].win_rate is not None
    )
    assert good.buckets[-1].win_rate > good.buckets[0].win_rate
    assert sum(b.n for b in good.buckets) == good.n == 800
    bad = score_calibration(noise)
    assert not bad.informative and "no reliable relation" in bad.note
    assert "not a probability" in good.note


def test_calibration_with_too_little_data_or_constant_scores() -> None:
    few = score_calibration(outcomes(0.5, 10))
    assert not few.informative and few.buckets == () and "not assessable" in few.note
    flat = score_calibration(outcomes(0.5, 100, quality=0.7))  # every score identical
    assert flat.spearman_rho is None and not flat.informative


def test_decay_flags_a_training_edge_that_vanishes_out_of_sample() -> None:
    ev = evaluator()
    train, val = ev.stats(outcomes(0.65, 400, seed=1)), ev.stats(outcomes(0.60, 200, seed=2))
    oos_bad = ev.stats(outcomes(0.50, 200, seed=3))
    d = partition_decay(train, val, oos_bad)
    assert d.degraded and d.oos_minus_train == pytest.approx(-0.15) and "overfitting" in d.note
    held = partition_decay(train, val, ev.stats(outcomes(0.64, 200, seed=4)))
    assert not held.degraded and "no significant decay" in held.note
    thin = partition_decay(train, val, ev.stats(outcomes(0.5, 4, seed=5)))
    assert thin.oos_minus_train is None and not thin.degraded and "too few" in thin.note


# ---------------------------------------------------------------------------- settlement sensitivity


def test_sensitivity_resettles_the_same_signals_under_harsher_assumptions() -> None:
    ev = evaluator()
    m1 = ar1_series(3000, 0.0, seed=4)
    trades = [
        dataclasses.replace(
            trade(i, W, 0.7, direction=Direction.CALL if i % 2 else Direction.PUT),
            target_open_server=int(m1.time[i + 1]),
        )
        for i in range(1000, 2000, 5)
    ]
    rows = {r.scenario: r.stats for r in settlement_sensitivity(trades, m1, 1e-5, ev)}
    assert set(rows) == {
        "as configured",
        "bar spread charged against the trader",
        "entry slippage 5 points",
        "ties counted as losses",
        "tie band +-2 points",
    }
    base = rows["as configured"]
    assert base.n_signals == len(trades) and base.unresolved == 0
    # costs charged against the trader can only turn wins into losses/ties, never the reverse
    assert rows["bar spread charged against the trader"].wins <= base.wins
    assert rows["entry slippage 5 points"].wins <= base.wins
    assert rows["tie band +-2 points"].ties >= base.ties
    assert (
        rows["ties counted as losses"].ties == 0
        and rows["ties counted as losses"].losses == base.losses + base.ties
    )
    # the stricter scenarios must differ from the baseline on 3-point-spread, 25-sigma data
    assert rows["entry slippage 5 points"].wins < base.wins


def test_sensitivity_marks_missing_candles_unresolved() -> None:
    ev = evaluator()
    m1 = ar1_series(100, 0.0)
    ghost = dataclasses.replace(
        trade(10, W), target_open_server=int(m1.time[11]) + 7
    )  # no such candle
    beyond = dataclasses.replace(
        trade(99, W), target_open_server=int(m1.time[-1]) + 60
    )  # past the data
    for row in settlement_sensitivity([ghost, beyond], m1, 1e-5, ev):
        assert row.stats.unresolved == 2 and row.stats.decided == 0
