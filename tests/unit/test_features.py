"""Causality and live/backtest parity tests for the feature pipeline (anti look-ahead)."""

from __future__ import annotations

from dataclasses import fields

import numpy as np
import pytest

from binary_bot.configuration.settings import FeatureSettings
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import (
    FeatureSet,
    LiveFeatureBuilder,
    compute_feature_set,
    compute_market_features,
    resample,
    structure_bias,
    trend_bias,
)
from fixtures.synthetic import T0, random_walk, trending_with_pullbacks

CFG = FeatureSettings()


def assert_sets_equal(a: FeatureSet, b: FeatureSet) -> None:
    assert len(a) == len(b)
    for f in fields(FeatureSet):
        x, y = getattr(a, f.name), getattr(b, f.name)
        assert np.allclose(x, y, rtol=1e-9, atol=1e-12, equal_nan=True), f.name


def test_resample_aggregates_ohlc_and_aligns_to_grid() -> None:
    m1 = random_walk(30, seed=2)
    rs = resample(m1, 300)
    assert len(rs) == 6
    first = rs.candles
    assert first.time[0] == T0 and first.open[0] == m1.open[0] and first.close[0] == m1.close[4]
    assert first.high[0] == m1.high[:5].max() and first.low[0] == m1.low[:5].min()
    assert first.volume[0] == pytest.approx(m1.volume[:5].sum())
    assert list(rs.end_time[:2]) == [T0 + 300, T0 + 600]
    assert set(rs.m1_count) == {5}


def test_resample_drops_the_partial_first_bucket_created_by_a_window_cut() -> None:
    m1 = random_walk(40, seed=2).slice(2, 40)  # starts 2 minutes into a bucket
    rs = resample(m1, 300)
    assert rs.candles.time[0] == T0 + 300
    assert len(resample(random_walk(3).slice(1, 3), 300)) == 0
    assert len(resample(CandleArrays.empty(), 300)) == 0


def test_resample_keeps_sparse_buckets_but_reports_their_real_count() -> None:
    m1 = random_walk(30, seed=2)
    sparse = CandleArrays(
        *(
            np.delete(a, [7, 8])
            for a in (m1.time, m1.open, m1.high, m1.low, m1.close, m1.volume, m1.spread)
        )
    )
    rs = resample(sparse, 300)
    assert rs.m1_count[1] == 3 and rs.m1_count[0] == 5


def test_every_m1_feature_is_causal_under_truncation() -> None:
    m1 = random_walk(1400, seed=4)
    full = compute_feature_set(m1, CFG)
    for k in (80, 233, 500, 901, 1399):
        trunc = compute_feature_set(m1.slice(0, k), CFG)
        for f in fields(FeatureSet):
            want = getattr(full, f.name)[:k]
            got = getattr(trunc, f.name)
            assert np.allclose(got, want, rtol=1e-9, atol=1e-12, equal_nan=True), (f.name, k)


def test_market_view_matches_independent_recompute_on_truncated_history() -> None:
    """Backtest views (precomputed once) must equal what the live path would compute from scratch."""
    m1 = trending_with_pullbacks(1100, seed=3)
    mf = compute_market_features(m1, CFG)
    builder = LiveFeatureBuilder(CFG)
    for i in (400, 411, 412, 413, 414, 415, 689, 704, 705, 1099):
        view_bt = mf.view_at(i)
        view_live = builder.build(m1.slice(0, i + 1))
        assert_sets_equal(view_bt.m1, view_live.m1)
        assert_sets_equal(view_bt.m5, view_live.m5)
        assert_sets_equal(view_bt.m15, view_live.m15)
        assert view_bt.target_open == int(m1.time[i]) + 60


def test_unfinished_higher_timeframe_bar_is_never_visible() -> None:
    m1 = random_walk(300, seed=8)
    mf = compute_market_features(m1, CFG)
    for i in range(60, 300):
        view = mf.view_at(i)
        decision_time = int(m1.time[i]) + 60
        assert int(view.m5.time[-1]) + 300 <= decision_time
        assert int(view.m15.time[-1]) + 900 <= decision_time
    # The last M1 minute of a bucket completes it; the minute before does not.
    i_complete = (T0 + 4 * 60 - T0) // 60 + 5 * 12  # an index whose M1 bar closes an M5 bucket
    assert (int(m1.time[i_complete]) + 60) % 300 == 0
    assert int(mf.view_at(i_complete).m5.time[-1]) == int(m1.time[i_complete]) - 240
    assert int(mf.view_at(i_complete - 1).m5.time[-1]) == int(m1.time[i_complete]) - 540


def test_future_candles_cannot_change_past_views() -> None:
    a = random_walk(900, seed=21)
    b_values = [np.array(x) for x in (a.time, a.open, a.high, a.low, a.close, a.volume, a.spread)]
    rng = np.random.default_rng(0)
    for arr in b_values[1:5]:
        arr[600:] = arr[600:] * (1 + rng.normal(0, 0.01, len(arr[600:])))  # corrupt the future only
    b_values[2][600:] = np.maximum.reduce([b_values[1][600:], b_values[2][600:], b_values[4][600:]])
    b_values[3][600:] = np.minimum.reduce([b_values[1][600:], b_values[3][600:], b_values[4][600:]])
    b = CandleArrays.from_columns(*b_values)
    fa, fb = compute_market_features(a, CFG), compute_market_features(b, CFG)
    for i in (350, 599):
        assert_sets_equal(fa.view_at(i).m1, fb.view_at(i).m1)
        assert_sets_equal(fa.view_at(i).m5, fb.view_at(i).m5)
        assert_sets_equal(fa.view_at(i).m15, fb.view_at(i).m15)


def test_live_builder_cache_is_used_between_boundaries_and_refreshed_on_new_htf_bar() -> None:
    m1 = random_walk(600, seed=5)
    builder = LiveFeatureBuilder(CFG)
    builder.prepare(m1.slice(0, 500))
    assert builder.misses == 2 and builder.hits == 0
    builder.build(m1.slice(0, 500))
    assert builder.hits == 2 and builder.misses == 2  # M5/M15 reused: nothing new completed
    builder.build(m1.slice(0, 501))
    assert builder.misses in (2, 3, 4)
    before = builder.misses
    for k in range(501, 560):
        builder.build(m1.slice(0, k + 1))
    assert builder.misses > before  # HTF bars completed in the meantime
    builder.invalidate()
    builder.build(m1.slice(0, 560))
    assert builder.misses >= before + 2
    with pytest.raises(ValueError):
        builder.build(CandleArrays.empty())


def test_warmup_is_nan_and_settles_afterwards() -> None:
    m1 = random_walk(1500, seed=6)
    fs = compute_feature_set(m1, CFG)
    assert np.isnan(fs.adx[: 2 * CFG.adx_period - 2]).all()
    assert np.isnan(fs.atr_pct[: CFG.atr_period + CFG.atr_pct_min_periods - 2]).all()
    # `warmup_bars` is the documented point after which every numeric M1 feature is defined.
    skip = {"sh1", "sh2", "sl1", "sl2", "sh1_idx", "sl1_idx", "time"}
    for f in fields(FeatureSet):
        if f.name in skip:
            continue
        assert np.isfinite(getattr(fs, f.name)[CFG.warmup_bars - 1 :]).all(), f.name
    assert len(compute_feature_set(CandleArrays.empty(), CFG)) == 0
    assert np.isnan(FeatureSet.empty().last("close"))


def test_structure_features_use_only_confirmed_swings() -> None:
    m1 = random_walk(800, seed=12)
    fs = compute_feature_set(m1, CFG)
    idx = fs.sh1_idx
    i = np.flatnonzero(idx >= 0)
    assert np.all(
        idx[i] <= i - CFG.swing_right
    )  # a pivot is only used >= `right` bars after it formed
    j = np.flatnonzero(fs.sl1_idx >= 0)
    assert np.all(fs.sl1_idx[j] <= j - CFG.swing_right)


def test_trend_bias_and_structure_bias() -> None:
    up = compute_feature_set(trending_with_pullbacks(900, seed=2, up=True), CFG)
    down = compute_feature_set(trending_with_pullbacks(900, seed=2, up=False), CFG)
    assert trend_bias(up).direction == 1 and trend_bias(down).direction == -1
    assert not trend_bias(FeatureSet.empty()).available
    assert structure_bias(5, 4, 3, 2) == 1 and structure_bias(4, 5, 2, 3) == -1
    assert structure_bias(5, 4, 2, 3) == 0 and structure_bias(float("nan"), 1, 1, 1) == 0


def test_view_index_bounds() -> None:
    mf = compute_market_features(random_walk(100), CFG)
    assert mf.view_at(-1).index == 99
    with pytest.raises(IndexError):
        mf.view_at(100)
    assert len(mf) == 100
