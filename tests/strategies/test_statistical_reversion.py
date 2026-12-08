from __future__ import annotations

import dataclasses

import numpy as np

from binary_bot.core.enums import Direction, StrategyStatus
from binary_bot.strategies.statistical_reversion import StatisticalReversionStrategy
from fixtures.scenarios import SETTINGS, Bar, append_bars, atr_of, context, scan, view_of, walk
from fixtures.synthetic import mean_reverting, trending_with_pullbacks

CFG = SETTINGS.strategies.statistical_reversion
STRATEGY = StatisticalReversionStrategy(CFG)


def stretch_scene(sign: int, *, moves=(1.3, 1.0, 1.0), retreat=True):  # type: ignore[no-untyped-def]
    base = mean_reverting(1200)
    a = atr_of(base)
    q0 = float(base.close[-1])
    sd = float(np.std(base.close[-60:]))
    pre = append_bars(base, walk(q0, [sign * m * sd for m in moves], wick=0.1 * a))
    last = float(pre.close[-1])
    if retreat:
        c = last - sign * 0.55 * a
        bar = Bar(last, max(last, c) + 0.05 * a, min(last, c) - 0.05 * a, c)
    else:  # keeps pushing: closes with the stretch
        c = last + sign * 0.3 * a
        bar = Bar(last, max(last, c) + 0.05 * a, min(last, c) - 0.05 * a, c)
    return append_bars(pre, [bar])


def test_stretch_above_the_mean_that_starts_to_retreat_is_a_put_and_mirror_is_call() -> None:
    ev = STRATEGY.evaluate(context(stretch_scene(+1)))
    assert ev.status is StrategyStatus.TRIGGERED and ev.candidate is not None
    assert ev.candidate.direction is Direction.PUT and ev.candidate.setup == "mean_reversion_down"
    f = ev.candidate.supporting_features
    assert f["z_extreme"] >= CFG.z_entry and f["retreat"] >= CFG.min_z_retreat
    assert f["adx"] < CFG.max_adx and f["er"] < CFG.max_er  # the trend veto really was clear
    ev = STRATEGY.evaluate(context(stretch_scene(-1)))
    assert ev.candidate is not None and ev.candidate.direction is Direction.CALL


def test_no_fade_until_price_has_actually_turned() -> None:
    ev = STRATEGY.evaluate(context(stretch_scene(+1, retreat=False)))
    assert ev.status is StrategyStatus.NO_SETUP and ev.candidate is None


def test_small_deviation_is_not_a_setup() -> None:
    ev = STRATEGY.evaluate(context(stretch_scene(+1, moves=(0.3, 0.3, 0.2))))
    assert ev.status is StrategyStatus.NO_SETUP and "below entry" in ev.reason


def test_same_stretch_inside_a_strong_trend_is_vetoed_not_faded() -> None:
    ctx = context(stretch_scene(+1))
    assert STRATEGY.evaluate(ctx).status is StrategyStatus.TRIGGERED
    trending = view_of(trending_with_pullbacks(1500, up=True)).m1
    # keep the stretched bar and its z-scores, but give the strategy a trending ADX/ER/slope picture
    for field in ("adx", "er", "slope_norm"):
        arr = np.array(getattr(ctx.view.m1, field))
        arr[-1] = getattr(trending, field)[-1]
        ctx = dataclasses.replace(
            ctx,
            view=dataclasses.replace(ctx.view, m1=dataclasses.replace(ctx.view.m1, **{field: arr})),
        )
    ev = STRATEGY.evaluate(ctx)
    assert ev.status is StrategyStatus.VETOED and ev.candidate is None
    assert "trend veto" in ev.reason and "ADX" in ev.reason


def test_strong_higher_timeframe_trend_vetoes() -> None:
    ctx = context(stretch_scene(+1))
    m5 = view_of(trending_with_pullbacks(1500, up=True)).m5
    assert m5.last("adx") >= CFG.max_adx_m5
    ev = STRATEGY.evaluate(dataclasses.replace(ctx, view=dataclasses.replace(ctx.view, m5=m5)))
    assert ev.status is StrategyStatus.VETOED and "M5 ADX" in ev.reason


def test_persistent_deviation_and_extreme_z_are_vetoed() -> None:
    # price sits beyond +1.5 sigma for many bars: behaves like a trend, not a reversion
    base = mean_reverting(1200)
    a = atr_of(base)
    q0 = float(base.close[-1])
    sd = float(np.std(base.close[-60:]))
    up = walk(q0, [1.6 * sd, 1.2 * sd], wick=0.1 * a)
    plateau = walk(q0 + 2.8 * sd, [0.02 * sd, -0.02 * sd] * 8, wick=0.05 * a)
    pre = append_bars(base, up + plateau)
    last = float(pre.close[-1])
    bar = Bar(last, last + 0.05 * a, last - 0.6 * a, last - 0.55 * a)
    ev = STRATEGY.evaluate(context(append_bars(pre, [bar])))
    assert ev.candidate is None
    assert ev.status in (StrategyStatus.VETOED, StrategyStatus.NO_SETUP)

    wild = stretch_scene(+1, moves=(6.0, 6.0, 6.0))
    ev = STRATEGY.evaluate(context(wild))
    assert ev.candidate is None  # either vetoed as a regime break or no valid stretch/retreat


def test_never_fades_inside_a_clean_trend_anywhere_in_the_series() -> None:
    for up in (True, False):
        results = scan(STRATEGY, trending_with_pullbacks(1500, up=up))
        assert all(ev.status is not StrategyStatus.TRIGGERED for _, ev in results)
        assert any(
            ev.status is StrategyStatus.VETOED for _, ev in results
        )  # the veto is what stopped it


def test_every_trigger_on_ranging_data_satisfies_the_veto_thresholds() -> None:
    results = scan(STRATEGY, mean_reverting(2000))
    hits = [ev.candidate for _, ev in results if ev.candidate is not None]
    assert len(hits) >= 5
    for cand in hits:
        f = cand.supporting_features
        assert (
            f["adx"] < CFG.max_adx and f["er"] < CFG.max_er and abs(f["slope"]) < CFG.max_abs_slope
        )
        assert f["adx_m5"] < CFG.max_adx_m5 and f["persistence_bars"] <= CFG.max_persistence_bars
        assert CFG.z_entry <= abs(f["z_extreme"]) <= CFG.z_max
