"""Layers 2-6: each rule is exercised on hand-built final candles so the outcome is known by construction."""

from __future__ import annotations

import pytest

from binary_bot.configuration.settings import FilterSettings
from binary_bot.core.enums import (
    Direction,
    FilterLayer,
    SetupStyle,
    StrategyId,
    TrendRegime,
    VolatilityLevel,
    VolatilityTrend,
)
from binary_bot.core.models import DataRequirements, RegimeAssessment, StrategyCandidate
from binary_bot.market.candles import CandleArrays
from binary_bot.signal_engine.layers import (
    layer_candle,
    layer_momentum,
    layer_regime,
    layer_structure,
    layer_volatility,
    momentum_strength,
    regime_compatibility,
    structural_alignment,
)
from fixtures.scenarios import NOW, SETTINGS, Bar, append_bars, atr_of, base_series, view_of
from fixtures.synthetic import trending_with_pullbacks

CFG = SETTINGS.filters
CALL, PUT = Direction.CALL, Direction.PUT
CONT, REV = SetupStyle.CONTINUATION, SetupStyle.REVERSAL


def cand(direction: Direction = CALL, style: SetupStyle = CONT) -> StrategyCandidate:
    return StrategyCandidate(
        strategy_id=StrategyId.TREND_CONTINUATION,
        symbol="EURUSD",
        direction=direction,
        evaluated_at_utc=NOW,
        target_candle_open_server=1,
        target_candle_open_utc=None,
        setup="x",
        style=style,
        trigger_conditions=("t",),
        supporting_features={},
        invalidating_conditions=("i",),
        raw_score=0.7,
        data_requirements=DataRequirements(1),
        explanation="e",
    )


def regime(trend: TrendRegime, direction: int, *, unstable: bool = False) -> RegimeAssessment:
    return RegimeAssessment(
        trend,
        direction,
        0.8,
        VolatilityLevel.NORMAL,
        VolatilityTrend.STABLE,
        unstable,
        0.8,
        {"adx": 30.0},
        ("because",),
    )


# ------------------------------------------------------------------------------------------- L2


@pytest.mark.parametrize(
    ("trend", "reg_dir", "style", "direction", "lo", "hi"),
    [
        (TrendRegime.STRONG_UPTREND, 1, CONT, CALL, 0.9, 1.0),
        (TrendRegime.STRONG_UPTREND, 1, CONT, PUT, 0.0, 0.0),
        (TrendRegime.STRONG_DOWNTREND, -1, CONT, PUT, 0.9, 1.0),
        (TrendRegime.STRONG_UPTREND, 1, REV, PUT, 0.0, 0.2),
        (TrendRegime.STRONG_UPTREND, 1, REV, CALL, 0.8, 1.0),
        (TrendRegime.SIDEWAYS, 0, REV, CALL, 0.9, 1.0),
        (TrendRegime.SIDEWAYS, 0, CONT, CALL, 0.2, 0.5),
        (TrendRegime.WEAK_TREND, 1, CONT, PUT, 0.0, 0.2),
        (TrendRegime.INDETERMINATE, 0, REV, CALL, 0.4, 0.6),
    ],
)
def test_regime_compatibility_table(
    trend: TrendRegime, reg_dir: int, style: SetupStyle, direction: Direction, lo: float, hi: float
) -> None:
    score, why = regime_compatibility(regime(trend, reg_dir), style, direction)
    assert lo <= score <= hi and why


def test_regime_layer_rejects_counter_trend_continuation_with_reason() -> None:
    out = layer_regime(regime(TrendRegime.STRONG_UPTREND, 1), cand(PUT, CONT), CFG)
    assert not out.decision.passed and out.component == 0.0
    assert out.decision.layer is FilterLayer.MARKET_REGIME
    assert "against a strong trend" in out.decision.reason


def test_unstable_market_is_rejected_unless_explicitly_allowed() -> None:
    unstable = regime(TrendRegime.SIDEWAYS, 0, unstable=True)
    blocked = layer_regime(unstable, cand(CALL, REV), CFG)
    assert not blocked.decision.passed and "unstable" in blocked.decision.reason
    allowed = layer_regime(unstable, cand(CALL, REV), FilterSettings(allow_unstable_regime=True))
    assert allowed.decision.passed and allowed.component == pytest.approx(0.5)  # halved from 1.0


# ------------------------------------------------------------------------------------------- L3


def test_structure_layer_rewards_alignment_with_higher_timeframes() -> None:
    view = view_of(trending_with_pullbacks(1500, up=True))
    with_trend, details = structural_alignment(view, cand(CALL, CONT))
    against, _ = structural_alignment(view, cand(PUT, CONT))
    assert details["m5_bias"] == 1.0
    assert with_trend > 0.8 and against < 0.35
    assert layer_structure(view, cand(CALL, CONT), CFG).decision.passed
    rejected = layer_structure(view, cand(PUT, CONT), CFG)
    assert not rejected.decision.passed and "below" in rejected.decision.reason


def test_reversals_tolerate_missing_higher_timeframe_bias_but_not_a_strong_opposing_one() -> None:
    view = view_of(trending_with_pullbacks(1500, up=True))
    fade_trend, _ = structural_alignment(view, cand(PUT, REV))
    resume_trend, _ = structural_alignment(view, cand(CALL, REV))
    assert resume_trend > fade_trend


# ------------------------------------------------------------------------------------------- L4


def _with_last_bar(kind: str) -> tuple[object, float]:
    base = base_series()
    a = atr_of(base)
    px = float(base.close[-1])
    bars = {
        "strong_up": Bar(px, px + 1.35 * a, px - 0.05 * a, px + 1.3 * a),
        "strong_down": Bar(px, px + 0.05 * a, px - 1.35 * a, px - 1.3 * a),
        "doji": Bar(px, px + 0.1 * a, px - 0.1 * a, px + 0.005 * a),
    }
    return view_of(append_bars(base, [bars[kind]])), a


def test_momentum_layer_distinguishes_direction_of_the_closed_candle() -> None:
    up_view, _ = _with_last_bar("strong_up")
    score_with, d = momentum_strength(up_view, cand(CALL, CONT))  # type: ignore[arg-type]
    score_against, _ = momentum_strength(up_view, cand(PUT, CONT))  # type: ignore[arg-type]
    assert d["body_atr"] == pytest.approx(1.3, abs=0.05)
    assert score_with > 0.6 and score_against < 0.25
    assert layer_momentum(up_view, cand(CALL, CONT), CFG).decision.passed  # type: ignore[arg-type]
    rej = layer_momentum(up_view, cand(PUT, CONT), CFG)  # type: ignore[arg-type]
    assert not rej.decision.passed and rej.decision.layer is FilterLayer.MOMENTUM_CONFIRMATION


def test_reversal_momentum_needs_the_turn_but_not_acceleration_against_it() -> None:
    down_view, _ = _with_last_bar("strong_down")
    turn, _ = momentum_strength(down_view, cand(PUT, REV))  # type: ignore[arg-type]
    fighting, _ = momentum_strength(down_view, cand(CALL, REV))  # type: ignore[arg-type]
    assert turn > fighting


# ------------------------------------------------------------------------------------------- L5


def _view_after(base: CandleArrays) -> object:
    """The layer reads the percentile known BEFORE the trigger bar, so append a neutral bar."""
    px = float(base.close[-1])
    a = atr_of(base)
    return view_of(append_bars(base, [Bar(px, px + 0.5 * a, px - 0.1 * a, px + 0.3 * a)]))


def test_volatility_layer_rejects_dead_and_frenzied_markets() -> None:
    quiet = _view_after(base_series(1, pct_range=(0, 8)))
    wild = _view_after(base_series(1, pct_range=(97, 100)))
    mid = _view_after(base_series())
    out = layer_volatility(quiet, CFG, None)  # type: ignore[arg-type]
    assert not out.decision.passed and "too quiet" in out.decision.reason
    out = layer_volatility(wild, CFG, None)  # type: ignore[arg-type]
    assert not out.decision.passed and "too volatile" in out.decision.reason
    ok = layer_volatility(mid, CFG, None)  # type: ignore[arg-type]
    assert ok.decision.passed and ok.component is not None and ok.component > 0.5
    assert "spread unavailable" in ok.decision.reason  # missing spread is disclosed, not assumed


def test_volatility_layer_applies_the_spread_cost_ratio() -> None:
    base = base_series()
    view = view_of(append_bars(base, [Bar(1.0, 1.0001, 0.9999, 1.0)]))
    atr = float(view.m1.atr[-2])
    cheap = layer_volatility(view, CFG, 0.05 * atr)
    pricey = layer_volatility(view, CFG, 0.5 * atr)
    assert cheap.decision.passed and not pricey.decision.passed
    assert "spread" in pricey.decision.reason and (pricey.component or 0) < (cheap.component or 1)


def test_volatility_layer_fails_closed_during_warmup() -> None:
    out = layer_volatility(view_of(base_series().slice(0, 20)), CFG, None)
    assert not out.decision.passed and "undefined" in out.decision.reason


# ------------------------------------------------------------------------------------------- L6


def _candle_view(bar_of_atr: object) -> tuple[object, float]:
    base = base_series()
    a = atr_of(base)
    px = float(base.close[-1])
    return view_of(append_bars(base, [bar_of_atr(px, a)])), a  # type: ignore[operator]


@pytest.mark.parametrize(
    ("build", "needle"),
    [
        (lambda px, a: Bar(px, px + 0.06 * a, px - 0.06 * a, px + 0.04 * a), "below"),  # tiny range
        (
            lambda px, a: Bar(px, px + 5.2 * a, px - 0.1 * a, px + 5.0 * a),
            "above",
        ),  # outsized range
        (lambda px, a: Bar(px, px + 1.6 * a, px - 0.05 * a, px + 0.35 * a), "opposing wick"),
    ],
)
def test_candle_layer_rejects_dojis_spikes_and_long_opposing_wicks(
    build: object, needle: str
) -> None:
    view, _ = _candle_view(build)
    out = layer_candle(view, cand(CALL, CONT), CFG)  # type: ignore[arg-type]
    assert not out.decision.passed and needle in out.decision.reason


def test_candle_layer_accepts_a_clean_directional_bar_and_scores_it_highly() -> None:
    view, _ = _candle_view(lambda px, a: Bar(px, px + 1.25 * a, px - 0.05 * a, px + 1.15 * a))
    out = layer_candle(view, cand(CALL, CONT), CFG)  # type: ignore[arg-type]
    assert out.decision.passed and out.component is not None and out.component > 0.7
    mirrored = layer_candle(view, cand(PUT, CONT), CFG)  # type: ignore[arg-type]
    assert (mirrored.component or 0) < out.component  # same bar is worse for the opposite trade
