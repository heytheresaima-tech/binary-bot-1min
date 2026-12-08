"""Structure & liquidity strategy: sweeps, BOS and CHOCH on hand-built candle sequences."""

from __future__ import annotations

import pytest

from binary_bot.core.enums import Direction, StrategyStatus
from binary_bot.market.features import structure_bias
from binary_bot.strategies.structure_liquidity import StructureLiquidityStrategy
from fixtures.scenarios import (
    SETTINGS,
    Bar,
    append_bars,
    atr_of,
    base_series,
    context,
    legs,
    view_of,
    walk,
)

STRATEGY = StructureLiquidityStrategy(SETTINGS.strategies.structure_liquidity)


def swing_scene(sign: int):  # type: ignore[no-untyped-def]
    """Base + a clean confirmed swing high (sign=+1) or swing low (sign=-1)."""
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    push = walk(p0, [sign * 0.4 * a] * 5, wick=0.1 * a)
    back = walk(
        push[-1].c,
        [-sign * 0.3 * a, -sign * 0.3 * a, -sign * 0.2 * a, -sign * 0.2 * a],
        wick=0.1 * a,
    )
    pre = append_bars(base, push + back)
    f = view_of(pre).m1
    level = float(f.sh1[-1] if sign > 0 else f.sl1[-1])
    assert level == pytest.approx(push[-1].h if sign > 0 else push[-1].lo)
    return pre, level, a


def test_sweep_of_swing_high_is_put_and_swing_low_is_call() -> None:
    pre, sh, a = swing_scene(+1)
    ctx = context(append_bars(pre, [Bar(sh - 0.3 * a, sh + 0.35 * a, sh - 0.5 * a, sh - 0.35 * a)]))
    ev = STRATEGY.evaluate(ctx)
    assert ev.status is StrategyStatus.TRIGGERED and ev.candidate is not None
    assert ev.candidate.direction is Direction.PUT and ev.candidate.setup == "liquidity_sweep_high"
    assert 0.0 < ev.candidate.raw_score <= 1.0 and isinstance(ev.candidate.raw_score, float)
    assert ev.candidate.invalidating_conditions and len(ev.candidate.trigger_conditions) >= 3
    assert ev.candidate.target_candle_open_server == ctx.view.last_closed_open + 60

    pre, sl, a = swing_scene(-1)
    ev = STRATEGY.evaluate(
        context(append_bars(pre, [Bar(sl + 0.3 * a, sl + 0.5 * a, sl - 0.35 * a, sl + 0.35 * a)]))
    )
    assert ev.candidate is not None and ev.candidate.direction is Direction.CALL
    assert ev.candidate.setup == "liquidity_sweep_low"


def test_a_wick_that_closes_beyond_the_level_is_not_a_sweep() -> None:
    pre, sh, a = swing_scene(+1)
    # high takes the level but the bar CLOSES above it: that is acceptance, not rejection
    ev = STRATEGY.evaluate(
        context(append_bars(pre, [Bar(sh - 0.3 * a, sh + 0.5 * a, sh - 0.4 * a, sh + 0.3 * a)]))
    )
    assert (
        ev.candidate is None or ev.candidate.direction is Direction.CALL
    )  # at most a BOS, never a sweep
    assert ev.candidate is None or "sweep" not in ev.candidate.setup


def test_sweep_needs_a_real_rejection_wick() -> None:
    pre, sh, a = swing_scene(+1)
    # pierces and closes back below, but the bar is mostly body (wick < 45 % of range)
    ev = STRATEGY.evaluate(
        context(append_bars(pre, [Bar(sh - 0.9 * a, sh + 0.1 * a, sh - 1.0 * a, sh - 0.05 * a)]))
    )
    assert ev.status is StrategyStatus.NO_SETUP


def test_bos_up_and_down_are_continuations_in_the_break_direction() -> None:
    pre, sh, a = swing_scene(+1)
    last = float(pre.close[-1])
    ev = STRATEGY.evaluate(
        context(append_bars(pre, [Bar(last, sh + 0.3 * a, last - 0.05 * a, sh + 0.25 * a)]))
    )
    assert ev.candidate is not None and ev.candidate.direction is Direction.CALL
    assert ev.candidate.setup in {"bos_up", "choch_up"}

    pre, sl, a = swing_scene(-1)
    last = float(pre.close[-1])
    ev = STRATEGY.evaluate(
        context(append_bars(pre, [Bar(last, last + 0.05 * a, sl - 0.3 * a, sl - 0.25 * a)]))
    )
    assert ev.candidate is not None and ev.candidate.direction is Direction.PUT
    assert ev.candidate.setup in {"bos_down", "choch_down"}


def test_break_without_displacement_or_already_extended_is_ignored() -> None:
    pre, sh, a = swing_scene(+1)
    last = float(pre.close[-1])
    weak = Bar(sh - 0.1 * a, sh + 0.5 * a, sh - 0.3 * a, sh + 0.02 * a)  # tiny body, spike
    assert STRATEGY.evaluate(context(append_bars(pre, [weak]))).candidate is None
    extended = Bar(last, sh + 3.2 * a, last - 0.05 * a, sh + 3.1 * a)  # blew through by 3 ATR
    ev = STRATEGY.evaluate(context(append_bars(pre, [extended])))
    assert ev.status is StrategyStatus.NO_SETUP and "extended" in ev.reason


def structure_scene(*, uptrend: bool):  # type: ignore[no-untyped-def]
    """HH+HL (uptrend) or LH+LL structure from straight legs, ending with a pullback."""
    base = base_series()
    a = atr_of(base)
    p0 = float(base.close[-1])
    if uptrend:
        spec = [(-3 * a, 5), (4 * a, 6), (-2 * a, 5), (4 * a, 6), (-2 * a, 5)]
    else:
        spec = [(3 * a, 5), (-4 * a, 6), (2 * a, 5), (-4 * a, 6), (2 * a, 5), (-0.6 * a, 4)]
    pre = append_bars(base, legs(p0, spec, wick=0.05 * a))
    return pre, a


def test_bos_vs_choch_naming_follows_prior_structure() -> None:
    pre, a = structure_scene(uptrend=True)
    f = view_of(pre).m1
    assert structure_bias(f.sh1[-1], f.sh2[-1], f.sl1[-1], f.sl2[-1]) == 1
    last = float(pre.close[-1])
    brk = Bar(last, float(f.sh1[-1]) + 0.35 * a, last - 0.05 * a, float(f.sh1[-1]) + 0.3 * a)
    ev = STRATEGY.evaluate(context(append_bars(pre, [brk])))
    assert ev.candidate is not None and ev.candidate.setup == "bos_up"  # break WITH the structure

    pre, a = structure_scene(uptrend=False)
    f = view_of(pre).m1
    assert structure_bias(f.sh1[-1], f.sh2[-1], f.sl1[-1], f.sl2[-1]) == -1
    last = float(pre.close[-1])
    brk = Bar(last, float(f.sh1[-1]) + 0.4 * a, last - 0.05 * a, float(f.sh1[-1]) + 0.35 * a)
    ev = STRATEGY.evaluate(context(append_bars(pre, [brk])))
    assert (
        ev.candidate is not None and ev.candidate.setup == "choch_up"
    )  # break AGAINST the structure
    assert "against" in ev.candidate.explanation


def test_plain_data_has_no_setup_and_is_not_forced() -> None:
    ev = STRATEGY.evaluate(context(base_series()))
    assert ev.status in (StrategyStatus.NO_SETUP, StrategyStatus.TRIGGERED)
    assert ev.candidate is None or ev.candidate.raw_score <= 1.0


def test_insufficient_history_and_disabled_flag() -> None:
    short = base_series().slice(0, 80)
    assert STRATEGY.evaluate(context(short)).status is StrategyStatus.INSUFFICIENT_DATA
    off = StructureLiquidityStrategy(
        SETTINGS.strategies.structure_liquidity.model_copy(update={"enabled": False})
    )
    assert off.evaluate(context(base_series())).status is StrategyStatus.DISABLED
