from __future__ import annotations

import collections

import numpy as np

from binary_bot.core.enums import TrendRegime, VolatilityLevel, VolatilityTrend
from binary_bot.market.features import compute_market_features
from binary_bot.strategies.regime import classify_regime
from fixtures.scenarios import SETTINGS, Bar, append_bars, atr_of, base_series, context, view_of
from fixtures.synthetic import mean_reverting, random_walk, trending_with_pullbacks

CFG = SETTINGS.regime


def labels(m1, step=5):  # type: ignore[no-untyped-def]
    mf = compute_market_features(m1, SETTINGS.features)
    return collections.Counter(
        classify_regime(mf.view_at(i), CFG).trend
        for i in range(SETTINGS.features.warmup_bars, len(m1), step)
    )


def test_clean_trends_are_strong_and_directional() -> None:
    up = classify_regime(view_of(trending_with_pullbacks(1500, up=True)), CFG)
    down = classify_regime(view_of(trending_with_pullbacks(1500, up=False)), CFG)
    assert up.trend is TrendRegime.STRONG_UPTREND and up.direction == 1
    assert down.trend is TrendRegime.STRONG_DOWNTREND and down.direction == -1
    assert up.score > 0.7 and up.evidence["adx"] >= CFG.strong_adx
    assert any("ADX" in r for r in up.reasons) and any("EMA stack" in r for r in up.reasons)
    assert up.label == "STRONG_UPTREND" and "VOL_" in up.detail_label


def test_trending_series_is_overwhelmingly_classified_as_trend() -> None:
    counts = labels(trending_with_pullbacks(1800, up=True))
    trend = counts[TrendRegime.STRONG_UPTREND] + counts[TrendRegime.WEAK_TREND]
    assert trend / sum(counts.values()) > 0.95


def test_mean_reverting_series_is_mostly_not_a_strong_trend() -> None:
    counts = labels(mean_reverting(1800))
    strong = counts[TrendRegime.STRONG_UPTREND] + counts[TrendRegime.STRONG_DOWNTREND]
    assert strong / sum(counts.values()) < 0.05
    assert counts[TrendRegime.SIDEWAYS] > 0


def test_sideways_label_carries_its_evidence() -> None:
    mf = compute_market_features(mean_reverting(1800), SETTINGS.features)
    for i in range(SETTINGS.features.warmup_bars, 1800):
        r = classify_regime(mf.view_at(i), CFG)
        if r.trend is TrendRegime.SIDEWAYS:
            assert r.direction == 0 and r.evidence["adx"] < CFG.weak_adx
            assert any("flat slope" in x for x in r.reasons)
            return
    raise AssertionError("no sideways bar found")


def test_abnormal_bar_marks_the_regime_unstable() -> None:
    base = base_series()
    a = atr_of(base)
    last = float(base.close[-1])
    spike = Bar(last, last + 9 * a, last - 0.1 * a, last + 8 * a)
    r = classify_regime(view_of(append_bars(base, [spike])), CFG)
    assert r.unstable and r.label == "UNSTABLE" and r.score == 1.0
    assert any("abnormal" in x or "jump" in x for x in r.reasons)
    calm = classify_regime(view_of(base), CFG)
    assert not calm.unstable


def test_gap_jump_is_unstable_even_with_a_normal_range() -> None:
    base = base_series()
    a = atr_of(base)
    last = float(base.close[-1])
    gap = Bar(last + 7 * a, last + 7.3 * a, last + 6.9 * a, last + 7.1 * a)
    r = classify_regime(view_of(append_bars(base, [gap])), CFG)
    assert r.unstable and any("jump" in x for x in r.reasons)


def test_insufficient_history_is_indeterminate_not_guessed() -> None:
    r = classify_regime(view_of(random_walk(40)), CFG)
    assert r.trend is TrendRegime.INDETERMINATE and r.volatility is VolatilityLevel.UNKNOWN
    assert r.volatility_trend is VolatilityTrend.UNKNOWN and r.score == 0.0
    assert "insufficient history" in r.reasons[0]


def test_volatility_levels_follow_atr_percentile() -> None:
    mf = compute_market_features(random_walk(2500), SETTINGS.features)
    seen = set()
    for i in range(SETTINGS.features.warmup_bars, 2500, 3):
        v = mf.view_at(i)
        r = classify_regime(v, CFG)
        pct = v.m1.last("atr_pct")
        if np.isfinite(pct):
            expected = (
                VolatilityLevel.EXTREME
                if pct >= CFG.vol_extreme_pct
                else VolatilityLevel.HIGH
                if pct >= CFG.vol_high_pct
                else VolatilityLevel.LOW
                if pct <= CFG.vol_low_pct
                else VolatilityLevel.NORMAL
            )
            assert r.volatility is expected
            seen.add(r.volatility)
    assert {VolatilityLevel.LOW, VolatilityLevel.NORMAL, VolatilityLevel.HIGH} <= seen


def test_context_helper_attaches_a_regime() -> None:
    ctx = context(base_series())
    assert ctx.regime.trend in set(TrendRegime) and ctx.view.index == len(ctx.view.m1) - 1
