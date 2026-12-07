from __future__ import annotations

import dataclasses

from binary_bot.core.enums import Direction, StrategyStatus
from binary_bot.strategies.volatility_momentum import VolatilityMomentumStrategy
from fixtures.scenarios import (
    SETTINGS,
    Bar,
    append_bars,
    atr_of,
    base_series,
    context,
    view_of,
    walk,
)
from fixtures.synthetic import trending_with_pullbacks

STRATEGY = VolatilityMomentumStrategy(SETTINGS.strategies.volatility_momentum)


def impulse_scene(sign: int, *, pre=(0.5, 0.6, 0.6, 0.7), size=1.5, volume=100.0, tail=0.04):  # type: ignore[no-untyped-def]
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    pre_bars = append_bars(base, walk(p0, [sign * k * a for k in pre], wick=0.15 * a))
    last = float(pre_bars.close[-1])
    c = last + sign * size * a
    bar = Bar(last, max(last, c) + tail * a, min(last, c) - tail * a, c, volume)
    return append_bars(pre_bars, [bar])


def test_clean_expansion_impulse_up_is_call() -> None:
    ctx = context(impulse_scene(+1))
    ev = STRATEGY.evaluate(ctx)
    assert ev.status is StrategyStatus.TRIGGERED and ev.candidate is not None
    c = ev.candidate
    assert c.direction is Direction.CALL and c.setup == "momentum_impulse_up"
    f = c.supporting_features
    assert f["roc_fast_atr"] >= 0.8 and f["vol_ratio"] >= 1.05 and f["body_ratio"] >= 0.55
    assert 20 <= f["atr_percentile"] <= 90
    assert 0 < c.raw_score <= 1 and c.invalidating_conditions


def test_mirror_impulse_down_is_put() -> None:
    # wide-ranging but net-flat lead-in bars: volatility expands without a prior one-way run
    ev = STRATEGY.evaluate(context(impulse_scene(-1, pre=(0.9, -1.0, 0.9, -0.6), size=1.4)))
    assert ev.status is StrategyStatus.TRIGGERED and ev.candidate is not None
    assert ev.candidate.direction is Direction.PUT and ev.candidate.setup == "momentum_impulse_down"


def test_exhaustion_after_a_long_run_is_vetoed() -> None:
    ev = STRATEGY.evaluate(context(impulse_scene(-1)))  # 5+ ATR already travelled in 10 bars
    assert ev.status is StrategyStatus.VETOED and "exhaustion" in ev.reason and ev.candidate is None


def test_climax_bar_on_heavy_volume_is_vetoed() -> None:
    ev = STRATEGY.evaluate(context(impulse_scene(+1, size=3.0, volume=600.0)))
    assert ev.status is StrategyStatus.VETOED and ("climax" in ev.reason or "abnormal" in ev.reason)


def test_abnormal_range_is_vetoed() -> None:
    ev = STRATEGY.evaluate(context(impulse_scene(+1, size=5.0, tail=0.1)))
    assert ev.status is StrategyStatus.VETOED and "abnormal" in ev.reason


def test_strong_opposing_m5_trend_vetoes_the_move() -> None:
    ctx = context(impulse_scene(+1))
    bearish_m5 = view_of(trending_with_pullbacks(1500, up=False)).m5
    assert bearish_m5.last("adx") >= 25
    opposed = dataclasses.replace(ctx, view=dataclasses.replace(ctx.view, m5=bearish_m5))
    ev = STRATEGY.evaluate(opposed)
    assert ev.status is StrategyStatus.VETOED and "M5 trend opposes" in ev.reason


def test_no_expansion_no_momentum_and_deceleration_are_not_signals() -> None:
    base = base_series()
    a = atr_of(base)
    last = float(base.close[-1])
    flat = Bar(last, last + 0.2 * a, last - 0.2 * a, last + 0.05 * a)
    ev = STRATEGY.evaluate(context(append_bars(base, [flat])))
    assert ev.status is StrategyStatus.NO_SETUP and ev.candidate is None

    # a big bar followed by a small one: momentum is rolling over
    big = append_bars(base, walk(last, [1.2 * a], wick=0.1 * a))
    c0 = float(big.close[-1])
    small = Bar(c0, c0 + 0.7 * a, c0 - 0.02 * a, c0 + 0.6 * a)
    ev = STRATEGY.evaluate(context(append_bars(big, [small])))
    assert ev.candidate is None


def test_dead_market_percentile_gate() -> None:
    base = base_series()
    a = atr_of(base)
    px = float(base.close[-1])
    quiet = append_bars(base, walk(px, [0.02 * a, -0.02 * a] * 30, wick=0.03 * a))
    last = float(quiet.close[-1])
    pop = Bar(last, last + 1.2 * a, last, last + 1.15 * a)
    ev = STRATEGY.evaluate(context(append_bars(quiet, [pop])))
    assert (
        ev.candidate is None
    )  # a pop out of a dead market is not accepted as "volatility + momentum"
