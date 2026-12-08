"""The per-candidate validation layers (L2-L6) as pure functions.

Each returns a :class:`LayerOutcome`: a pass/fail decision plus a 0..1 *component score* that feeds
the transparent Signal Quality Score. Nothing is learned or fitted; every threshold is a setting and
every decision carries the numbers it was based on.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from binary_bot.configuration.settings import FilterSettings
from binary_bot.core.enums import Direction, FilterLayer, SetupStyle, TrendRegime
from binary_bot.core.models import FilterDecision, RegimeAssessment, StrategyCandidate
from binary_bot.market.features import MarketView, structure_bias, trend_bias
from binary_bot.strategies.base import clip01, ramp

# Neutral value for a component that cannot be measured *and* is not a gate on its own.
NEUTRAL = 0.5


@dataclass(frozen=True, slots=True)
class LayerOutcome:
    decision: FilterDecision
    component: float | None  # None: not measurable -> excluded from the quality score


def _decision(
    layer: FilterLayer, passed: bool, score: float | None, reason: str, **details: float | str
) -> FilterDecision:
    return FilterDecision(
        layer, passed, None if score is None else round(score, 4), reason, details
    )


# --------------------------------------------------------------------------- L2 regime


def regime_compatibility(
    regime: RegimeAssessment, style: SetupStyle, direction: Direction
) -> tuple[float, str]:
    """How well this kind of setup fits the market regime (0 = incompatible, 1 = ideal)."""
    sign = direction.sign
    trend = regime.trend
    with_trend = regime.direction == sign
    against = regime.direction == -sign
    if style is SetupStyle.CONTINUATION:
        if trend in (TrendRegime.STRONG_UPTREND, TrendRegime.STRONG_DOWNTREND):
            return (1.0, "strong trend, trade with it") if with_trend else (
                0.0, "continuation trade against a strong trend"
            )  # fmt: skip
        if trend is TrendRegime.WEAK_TREND:
            if with_trend:
                return 0.7, "weak trend, trade with it"
            return (0.1, "continuation trade against the weak trend") if against else (
                0.45, "weak trend without clear direction"
            )  # fmt: skip
        if trend is TrendRegime.SIDEWAYS:
            return 0.35, "sideways market: continuation setups are low-conviction"
        return 0.35, "trend regime indeterminate"
    # reversal / fade
    if trend in (TrendRegime.STRONG_UPTREND, TrendRegime.STRONG_DOWNTREND):
        return (0.9, "reversal in the direction of the strong trend (pullback end)") if with_trend else (
            0.1, "counter-trend reversal inside a strong trend"
        )  # fmt: skip
    if trend is TrendRegime.WEAK_TREND:
        return (0.8, "reversal with the weak trend") if with_trend else (
            0.6, "reversal against a weak trend"
        )  # fmt: skip
    if trend is TrendRegime.SIDEWAYS:
        return 1.0, "sideways market suits reversals"
    return 0.5, "trend regime indeterminate"


def layer_regime(
    regime: RegimeAssessment, cand: StrategyCandidate, cfg: FilterSettings
) -> LayerOutcome:
    score, why = regime_compatibility(regime, cand.style, cand.direction)
    layer = FilterLayer.MARKET_REGIME
    if regime.unstable:
        reasons = "; ".join(regime.reasons[-2:]) or "abnormal price action"
        if not cfg.allow_unstable_regime:
            return LayerOutcome(
                _decision(layer, False, 0.0, f"unstable market ({reasons})", regime=regime.label),
                0.0,
            )
        score *= 0.5
        why += " (unstable market allowed by settings; score halved)"
    passed = score >= cfg.min_regime_compatibility
    reason = f"{why} [{regime.trend.value}]" + (
        "" if passed else f" - below {cfg.min_regime_compatibility:g}"
    )
    return LayerOutcome(
        _decision(layer, passed, score, reason, regime=regime.label, style=cand.style.value), score
    )


# --------------------------------------------------------------------------- L3 structure


def _bias_score(bias_dir: int, available: bool, sign: int, style: SetupStyle, adx: float) -> float:
    if not available or bias_dir == 0:
        return 0.6 if style is SetupStyle.REVERSAL else 0.5
    if bias_dir == sign:
        return 1.0
    # higher timeframe opposes the trade
    if style is SetupStyle.CONTINUATION:
        return 0.0
    return 0.2 if isfinite(adx) and adx >= 25.0 else 0.5


def structural_alignment(
    view: MarketView, cand: StrategyCandidate
) -> tuple[float, dict[str, float]]:
    sign, style = cand.direction.sign, cand.style
    f = view.m1
    t = len(f) - 1
    b5, b15 = trend_bias(view.m5), trend_bias(view.m15, min_bars=20)
    m1_bias = structure_bias(f.sh1[t], f.sh2[t], f.sl1[t], f.sl2[t])
    s5 = _bias_score(b5.direction, b5.available, sign, style, view.m5.last("adx"))
    s15 = _bias_score(b15.direction, b15.available, sign, style, view.m15.last("adx"))
    if style is SetupStyle.CONTINUATION:
        s1 = 1.0 if m1_bias == sign else 0.5 if m1_bias == 0 else 0.2
    else:  # a reversal fades the recent structure, so an opposing M1 structure is the expected one
        s1 = 0.8 if m1_bias == -sign else 0.6 if m1_bias == 0 else 0.7
    weights = ((s5, 1.0), (s15, 0.6), (s1, 0.8))
    total = sum(w for _, w in weights)
    score = sum(v * w for v, w in weights) / total
    return clip01(score), {
        "m5_bias": float(b5.direction),
        "m15_bias": float(b15.direction),
        "m1_structure": float(m1_bias),
        "m5_score": s5,
        "m15_score": s15,
        "m1_score": s1,
    }


def layer_structure(view: MarketView, cand: StrategyCandidate, cfg: FilterSettings) -> LayerOutcome:
    score, details = structural_alignment(view, cand)
    passed = score >= cfg.min_structural_alignment
    reason = (
        f"structural alignment {score:.2f} (M5 bias {int(details['m5_bias']):+d}, "
        f"M15 {int(details['m15_bias']):+d}, M1 structure {int(details['m1_structure']):+d})"
    )
    if not passed:
        reason += f" below {cfg.min_structural_alignment:g}"
    return LayerOutcome(
        _decision(FilterLayer.STRUCTURAL_CONFIRMATION, passed, score, reason, **details), score
    )


# --------------------------------------------------------------------------- L4 momentum


def momentum_strength(view: MarketView, cand: StrategyCandidate) -> tuple[float, dict[str, float]]:
    f = view.m1
    t = len(f) - 1
    sign, style = cand.direction.sign, cand.style
    atr = f.atr[t - 1]
    body = sign * (f.close[t] - f.open[t]) / atr if isfinite(atr) and atr > 0 else float("nan")
    roc = sign * f.roc_fast[t]
    accel = sign * f.accel[t]
    if not all(isfinite(v) for v in (body, roc, accel)):
        return 0.0, {"body_atr": body, "roc_fast_atr": roc, "accel": accel}
    if style is SetupStyle.CONTINUATION:
        score = (ramp(body, 0.0, 1.0) + ramp(roc, 0.0, 2.0) + ramp(accel, -0.2, 1.0)) / 3.0
    else:  # a reversal needs the turn to be visible and must not fight a still-accelerating move
        still_against = 1.0 - ramp(-roc, 1.5, 3.5)
        score = (ramp(body, 0.0, 0.8) + ramp(accel, 0.0, 1.0) + still_against) / 3.0
    return clip01(score), {"body_atr": body, "roc_fast_atr": roc, "accel": accel}


def layer_momentum(view: MarketView, cand: StrategyCandidate, cfg: FilterSettings) -> LayerOutcome:
    score, details = momentum_strength(view, cand)
    passed = score >= cfg.min_momentum_strength
    reason = (
        f"momentum {score:.2f} (bar {details['body_atr']:+.2f} ATR in trade direction, "
        f"3-bar ROC {details['roc_fast_atr']:+.2f} ATR)"
    )
    if not passed:
        reason += f" below {cfg.min_momentum_strength:g}"
    return LayerOutcome(
        _decision(FilterLayer.MOMENTUM_CONFIRMATION, passed, score, reason, **details), score
    )


# --------------------------------------------------------------------------- L5 volatility


def layer_volatility(
    view: MarketView, cfg: FilterSettings, spread_price: float | None
) -> LayerOutcome:
    f = view.m1
    t = len(f) - 1
    pct = f.atr_pct[t - 1]
    atr = f.atr[t - 1]
    layer = FilterLayer.VOLATILITY_VALIDATION
    if not (isfinite(pct) and isfinite(atr) and atr > 0):
        return LayerOutcome(
            _decision(layer, False, 0.0, "volatility regime undefined (warm-up)"), 0.0
        )
    problems: list[str] = []
    if pct < cfg.atr_pct_min:
        problems.append(f"ATR percentile {pct:.0f} below {cfg.atr_pct_min:g} (market too quiet)")
    if pct > cfg.atr_pct_max:
        problems.append(f"ATR percentile {pct:.0f} above {cfg.atr_pct_max:g} (market too volatile)")
    spread_ratio = float("nan")
    spread_factor = 1.0
    notes = ""
    if spread_price is not None and isfinite(spread_price):
        spread_ratio = spread_price / atr
        spread_factor = 1.0 - ramp(spread_ratio, 0.5 * cfg.max_spread_to_atr, cfg.max_spread_to_atr)
        if spread_ratio > cfg.max_spread_to_atr:
            problems.append(f"spread {spread_ratio:.2f} ATR above {cfg.max_spread_to_atr:g}")
    else:
        notes = "; spread unavailable"
    suit = clip01(1.0 - abs(pct - 55.0) / 55.0) * spread_factor
    passed = not problems
    reason = f"ATR percentile {pct:.0f}" + (
        f", spread {spread_ratio:.2f} ATR" if isfinite(spread_ratio) else ""
    )
    reason += notes if passed else " - " + "; ".join(problems)
    details: dict[str, float | str] = {"atr_percentile": pct, "atr_prev": atr}
    if isfinite(spread_ratio):
        details["spread_to_atr"] = spread_ratio
    return LayerOutcome(_decision(layer, passed, suit, reason, **details), suit)


# --------------------------------------------------------------------------- L6 candle quality


def layer_candle(view: MarketView, cand: StrategyCandidate, cfg: FilterSettings) -> LayerOutcome:
    f = view.m1
    t = len(f) - 1
    atr = f.atr[t - 1]
    layer = FilterLayer.CANDLE_QUALITY
    if not (isfinite(atr) and atr > 0):
        return LayerOutcome(_decision(layer, False, 0.0, "ATR undefined"), 0.0)
    sign = cand.direction.sign
    range_atr = f.range_[t] / atr
    opposing_wick = f.upper_wick_ratio[t] if sign > 0 else f.lower_wick_ratio[t]
    body_ratio = f.body_ratio[t]
    close_dir = f.close_pos[t] if sign > 0 else 1.0 - f.close_pos[t]
    problems: list[str] = []
    if range_atr < cfg.min_range_atr:
        problems.append(f"range {range_atr:.2f} ATR below {cfg.min_range_atr:g}")
    if range_atr > cfg.max_range_atr:
        problems.append(f"range {range_atr:.2f} ATR above {cfg.max_range_atr:g}")
    if opposing_wick > cfg.max_opposing_wick_ratio:
        problems.append(
            f"opposing wick {opposing_wick:.0%} above {cfg.max_opposing_wick_ratio:.0%}"
        )
    continuation = cand.style is SetupStyle.CONTINUATION
    if continuation and body_ratio < cfg.min_body_ratio:
        problems.append(f"body {body_ratio:.0%} of range below {cfg.min_body_ratio:.0%}")
    size = ramp(range_atr, cfg.min_range_atr, 1.0) * (1.0 - ramp(range_atr, 2.5, cfg.max_range_atr))
    wick = 1.0 - ramp(opposing_wick, 0.0, cfg.max_opposing_wick_ratio)
    closes_with_trade = ramp(close_dir, 0.5, 0.9)  # closed near the high (CALL) / low (PUT)
    shape = (
        (ramp(body_ratio, cfg.min_body_ratio, 0.8) + closes_with_trade) / 2.0
        if continuation
        else ramp(close_dir, 0.4, 0.9)
    )
    score = clip01((size + wick + shape) / 3.0)
    passed = not problems
    reason = f"range {range_atr:.2f} ATR, body {body_ratio:.0%}, opposing wick {opposing_wick:.0%}"
    if not passed:
        reason += " - " + "; ".join(problems)
    return LayerOutcome(
        _decision(
            layer, passed, score, reason,
            range_atr=range_atr, body_ratio=body_ratio, opposing_wick=opposing_wick,
        ),
        score,
    )  # fmt: skip
