"""Explainable market-regime classifier (trend / sideways / volatility / instability).

Every label comes with its numeric evidence and a list of human-readable reasons. Thresholds are
settings; nothing is learned or fitted. All inputs are causal features of closed bars.
"""

from __future__ import annotations

import numpy as np

from binary_bot.configuration.settings import RegimeSettings
from binary_bot.core.enums import TrendRegime, VolatilityLevel, VolatilityTrend
from binary_bot.core.models import RegimeAssessment
from binary_bot.market.features import FeatureSet, MarketView, trend_bias
from binary_bot.strategies.base import finite, ramp


def _alignment(f: FeatureSet) -> int:
    fast, mid, slow = f.last("ema_fast"), f.last("ema_mid"), f.last("ema_slow")
    if not finite(fast, mid, slow):
        return 0
    if fast > mid > slow:
        return 1
    if fast < mid < slow:
        return -1
    return 0


def _instability(f: FeatureSet, cfg: RegimeSettings) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    tail = f.range_exp[-3:]
    tail = tail[np.isfinite(tail)]
    if len(tail) and float(tail.max()) > cfg.abnormal_range_atr:
        reasons.append(
            f"abnormal bar range {float(tail.max()):.1f} ATR in last 3 bars "
            f"(limit {cfg.abnormal_range_atr:g})"
        )
    n = len(f)
    if n >= 4:
        gaps = np.abs(f.open[-3:] - f.close[-4:-1]) / f.atr[-4:-1]
        gaps = gaps[np.isfinite(gaps)]
        if len(gaps) and float(gaps.max()) > cfg.abnormal_jump_atr:
            reasons.append(
                f"price jump {float(gaps.max()):.1f} ATR between bars (limit {cfg.abnormal_jump_atr:g})"
            )
    return bool(reasons), reasons


def classify_regime(view: MarketView, cfg: RegimeSettings) -> RegimeAssessment:
    f = view.m1
    adx, er, slope = f.last("adx"), f.last("er"), f.last("slope_norm")
    pdi, mdi = f.last("plus_di"), f.last("minus_di")
    atr_pct, vol_ratio = f.last("atr_pct"), f.last("vol_ratio")
    evidence: dict[str, float] = {}
    reasons: list[str] = []

    m5 = trend_bias(view.m5)
    m15 = trend_bias(view.m15)
    if m5.available:
        evidence["m5_trend_direction"] = float(m5.direction)
        evidence["m5_adx"] = view.m5.last("adx")
    if m15.available:
        evidence["m15_trend_direction"] = float(m15.direction)

    # atr_pct is the last feature to leave warm-up, so requiring it also guarantees that every
    # long-window feature (EMA stack, ADX, ER, slope) is mature.
    if not finite(adx, er, slope, pdi, mdi, atr_pct, vol_ratio):
        return RegimeAssessment(
            TrendRegime.INDETERMINATE, 0, 0.0, VolatilityLevel.UNKNOWN, VolatilityTrend.UNKNOWN,
            False, 0.0, evidence, ("insufficient history for regime features",),
        )  # fmt: skip

    evidence.update(
        {"adx": adx, "er": er, "slope_atr_per_bar": slope, "plus_di": pdi, "minus_di": mdi}
    )
    trend_score = (
        0.4 * ramp(adx, cfg.weak_adx, cfg.strong_adx)
        + 0.3 * ramp(er, cfg.weak_er, cfg.strong_er)
        + 0.3 * ramp(abs(slope), cfg.weak_slope, cfg.strong_slope)
    )
    evidence["trend_score"] = trend_score

    ema_dir = _alignment(f)
    di_dir = 1 if pdi > mdi else -1
    slope_dir = 1 if slope > 0 else -1
    direction = ema_dir if ema_dir != 0 and ema_dir == di_dir else 0
    weak_direction = di_dir if di_dir == slope_dir else 0

    strong = adx >= cfg.strong_adx and (er >= cfg.strong_er or abs(slope) >= cfg.strong_slope)
    weak = adx >= cfg.weak_adx and (er >= cfg.weak_er or abs(slope) >= cfg.weak_slope)
    sideways = adx < cfg.weak_adx and er < cfg.weak_er and abs(slope) < cfg.weak_slope

    if strong and direction != 0:
        trend = TrendRegime.STRONG_UPTREND if direction > 0 else TrendRegime.STRONG_DOWNTREND
        reasons.append(
            f"ADX {adx:.1f} >= {cfg.strong_adx:g} and ER {er:.2f} / slope {slope:+.3f} strong"
        )
        reasons.append("EMA stack and DI agree on direction")
        score, final_dir = trend_score, direction
    elif strong or weak:
        trend = TrendRegime.WEAK_TREND
        final_dir = direction or weak_direction
        reasons.append(f"ADX {adx:.1f}, ER {er:.2f}: trend present but not strong/aligned")
        score = trend_score
    elif sideways:
        trend, final_dir = TrendRegime.SIDEWAYS, 0
        reasons.append(
            f"ADX {adx:.1f} < {cfg.weak_adx:g}, ER {er:.2f} < {cfg.weak_er:g}, flat slope"
        )
        score = 1.0 - trend_score
    else:
        trend, final_dir, score = TrendRegime.INDETERMINATE, 0, 0.0
        reasons.append("mixed trend evidence (ADX/ER/slope disagree)")

    if atr_pct >= cfg.vol_extreme_pct:
        vol = VolatilityLevel.EXTREME
    elif atr_pct >= cfg.vol_high_pct:
        vol = VolatilityLevel.HIGH
    elif atr_pct <= cfg.vol_low_pct:
        vol = VolatilityLevel.LOW
    else:
        vol = VolatilityLevel.NORMAL
    evidence["atr_percentile"] = atr_pct
    reasons.append(f"ATR at {atr_pct:.0f}th percentile -> {vol.value}")

    if vol_ratio >= cfg.expansion_ratio:
        vtrend = VolatilityTrend.EXPANDING
    elif vol_ratio <= cfg.contraction_ratio:
        vtrend = VolatilityTrend.CONTRACTING
    else:
        vtrend = VolatilityTrend.STABLE
    evidence["vol_ratio_short_long"] = vol_ratio

    unstable, why = _instability(f, cfg)
    reasons.extend(why)
    return RegimeAssessment(
        trend, final_dir, round(trend_score, 4), vol, vtrend, unstable,
        round(1.0 if unstable else score, 4), evidence, tuple(reasons),
    )  # fmt: skip
