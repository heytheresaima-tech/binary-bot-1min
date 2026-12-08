from __future__ import annotations

import numpy as np

from binary_bot.core.enums import Direction, StrategyStatus
from binary_bot.strategies.advanced_price_action import AdvancedPriceActionStrategy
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

STRATEGY = AdvancedPriceActionStrategy(SETTINGS.strategies.advanced_price_action)


def decline(base, sign=-1, bars=6, step=0.9):  # type: ignore[no-untyped-def]
    a = atr_of(base)
    return append_bars(base, walk(float(base.close[-1]), [sign * step * a] * bars, wick=0.1 * a)), a


def run(m1):  # type: ignore[no-untyped-def]
    return STRATEGY.evaluate(context(m1))


def test_pin_bar_rejecting_support_after_a_decline_is_call() -> None:
    pre, a = decline(base_series())
    sup = float(np.min(pre.low[-20:]))
    c0 = float(pre.close[-1])
    ev = run(append_bars(pre, [Bar(c0, c0 + 0.1 * a, sup - 0.7 * a, c0 + 0.05 * a)]))
    assert ev.status is StrategyStatus.TRIGGERED and ev.candidate is not None
    assert ev.candidate.direction is Direction.CALL and ev.candidate.setup == "pin_bar_support"
    assert ev.candidate.supporting_features["wick_ratio"] >= 0.6


def test_pin_bar_rejecting_resistance_after_an_advance_is_put() -> None:
    pre, a = decline(base_series(), sign=+1)
    res = float(np.max(pre.high[-20:]))
    c0 = float(pre.close[-1])
    ev = run(append_bars(pre, [Bar(c0, res + 0.7 * a, c0 - 0.1 * a, c0 - 0.05 * a)]))
    assert ev.candidate is not None and ev.candidate.direction is Direction.PUT
    assert ev.candidate.setup == "pin_bar_resistance"


def test_pin_bar_needs_a_prior_move_into_the_level() -> None:
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    # a range that alternates +-0.5 ATR: the support exists but nothing travelled INTO it
    flat = append_bars(base, walk(p0, [0.5 * a, -0.5 * a] * 12, wick=0.25 * a))
    sup = float(np.min(flat.low[-20:]))
    c0 = float(flat.close[-1])
    pin = Bar(c0, c0 + 0.1 * a, sup - 0.1 * a, c0 + 0.05 * a)
    f = view_of(append_bars(flat, [pin])).m1
    assert abs(f.close[-2] - f.close[-7]) < 1.0 * f.atr[-2]  # the precondition of this test
    ev = run(append_bars(flat, [pin]))
    assert ev.candidate is None or ev.candidate.setup != "pin_bar_support"


def test_bullish_and_bearish_engulfing_at_levels() -> None:
    pre, a = decline(base_series(), bars=5)
    c0 = float(pre.close[-1])
    bear = Bar(c0, c0 + 0.02 * a, c0 - 0.5 * a, c0 - 0.4 * a)
    bull = Bar(c0 - 0.5 * a, c0 + 0.6 * a, c0 - 0.7 * a, c0 + 0.5 * a)
    ev = run(append_bars(append_bars(pre, [bear]), [bull]))
    assert ev.candidate is not None and ev.candidate.setup == "engulfing_support"
    assert ev.candidate.direction is Direction.CALL

    pre, a = decline(base_series(), sign=+1, bars=5)
    c0 = float(pre.close[-1])
    bull0 = Bar(c0, c0 + 0.5 * a, c0 - 0.02 * a, c0 + 0.4 * a)
    bear1 = Bar(c0 + 0.5 * a, c0 + 0.7 * a, c0 - 0.6 * a, c0 - 0.5 * a)
    ev = run(append_bars(append_bars(pre, [bull0]), [bear1]))
    assert ev.candidate is not None and ev.candidate.setup == "engulfing_resistance"
    assert ev.candidate.direction is Direction.PUT


def range_scene(sign: int):  # type: ignore[no-untyped-def]
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    pre = append_bars(base, walk(p0, [0.5 * a, -0.5 * a] * 12, wick=0.25 * a))
    edge = float(np.max(pre.high[-20:]) if sign > 0 else np.min(pre.low[-20:]))
    return pre, a, edge


def test_failed_breakout_above_and_below_the_range_reverse() -> None:
    pre, a, hh = range_scene(+1)
    c0 = float(pre.close[-1])
    brk = Bar(c0, hh + 0.6 * a, c0 - 0.05 * a, hh + 0.4 * a)
    back = Bar(hh + 0.35 * a, hh + 0.4 * a, hh - 0.7 * a, hh - 0.5 * a)
    ev = run(append_bars(append_bars(pre, [brk]), [back]))
    assert ev.candidate is not None and ev.candidate.setup == "failed_breakout_high"
    assert ev.candidate.direction is Direction.PUT

    pre, a, ll = range_scene(-1)
    c0 = float(pre.close[-1])
    brk = Bar(c0, c0 + 0.05 * a, ll - 0.6 * a, ll - 0.4 * a)
    back = Bar(ll - 0.35 * a, ll + 0.7 * a, ll - 0.4 * a, ll + 0.5 * a)
    ev = run(append_bars(append_bars(pre, [brk]), [back]))
    assert ev.candidate is not None and ev.candidate.setup == "failed_breakout_low"
    assert ev.candidate.direction is Direction.CALL


def test_breakout_that_holds_is_not_called_failed() -> None:
    pre, a, hh = range_scene(+1)
    c0 = float(pre.close[-1])
    brk = Bar(c0, hh + 0.6 * a, c0 - 0.05 * a, hh + 0.4 * a)
    hold = Bar(hh + 0.4 * a, hh + 0.9 * a, hh + 0.3 * a, hh + 0.8 * a)
    ev = run(append_bars(append_bars(pre, [brk]), [hold]))
    assert ev.candidate is None or ev.candidate.setup != "failed_breakout_high"


def test_compression_breakout_both_ways_even_though_atr_is_low() -> None:
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    comp = append_bars(base, walk(p0, [0.03 * a, -0.03 * a] * 6, wick=0.12 * a))
    hi = float(np.max(comp.high[-8:]))
    lo = float(np.min(comp.low[-8:]))
    c0 = float(comp.close[-1])
    f = view_of(comp).m1
    assert (
        f.atr_pct[-1] < SETTINGS.strategies.advanced_price_action.atr_pct_min
    )  # quiet by construction
    up = run(append_bars(comp, [Bar(c0, hi + 0.9 * a, c0 - 0.03 * a, hi + 0.8 * a)]))
    assert up.candidate is not None and up.candidate.setup == "compression_breakout_up"
    assert up.candidate.direction is Direction.CALL
    assert up.candidate.supporting_features["compression_ratio"] <= 0.65
    down = run(append_bars(comp, [Bar(c0, c0 + 0.03 * a, lo - 0.9 * a, lo - 0.8 * a)]))
    assert down.candidate is not None and down.candidate.setup == "compression_breakout_down"
    assert down.candidate.direction is Direction.PUT
    # a bar that does not escape the box is nothing
    assert (
        run(append_bars(comp, [Bar(c0, c0 + 0.1 * a, c0 - 0.1 * a, c0 + 0.02 * a)])).candidate
        is None
    )


def test_quiet_market_blocks_reversal_patterns_but_explains_why() -> None:
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    quiet = append_bars(base, walk(p0, [-0.02 * a, 0.02 * a] * 40, wick=0.03 * a))
    c0 = float(quiet.close[-1])
    pin = Bar(c0, c0 + 0.05 * a, c0 - 0.9 * a, c0 + 0.01 * a)
    f = view_of(append_bars(quiet, [pin])).m1
    assert f.atr_pct[-2] < SETTINGS.strategies.advanced_price_action.atr_pct_min
    ev = run(append_bars(quiet, [pin]))
    assert ev.status is StrategyStatus.NO_SETUP and "percentile" in ev.reason


def test_too_volatile_market_is_refused() -> None:
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    wild = append_bars(base, walk(p0, [3.0 * a, -3.0 * a] * 10, wick=0.5 * a))
    ev = run(wild)
    assert ev.status is StrategyStatus.NO_SETUP and "too volatile" in ev.reason
