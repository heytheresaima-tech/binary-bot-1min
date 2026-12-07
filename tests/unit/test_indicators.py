from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pytest

from binary_bot.market import indicators as ind
from fixtures.synthetic import random_walk

rng = np.random.default_rng(1234)
X = np.cumsum(rng.normal(0, 1, 400)) + 100.0


def naive_recursive(x: np.ndarray, alpha: float, min_periods: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    prev = x[0]
    for i, v in enumerate(x):
        prev = v if i == 0 else alpha * v + (1 - alpha) * prev
        if i >= min_periods - 1:
            out[i] = prev
    return out


def same(a: np.ndarray, b: np.ndarray, tol: float = 1e-9) -> bool:
    return bool(np.allclose(a, b, rtol=tol, atol=tol, equal_nan=True))


def test_ema_and_rma_match_naive_recursion() -> None:
    assert same(ind.ema(X, 21), naive_recursive(X, 2 / 22, 21))
    assert same(ind.rma(X, 14), naive_recursive(X, 1 / 14, 14))
    assert math.isnan(ind.ema(X, 21)[19]) and not math.isnan(ind.ema(X, 21)[20])
    assert ind.ema(np.empty(0), 5).size == 0


def test_rolling_functions_match_naive() -> None:
    n = 17
    for fn, ref in (
        (ind.rolling_mean, np.mean),
        (ind.rolling_max, np.max),
        (ind.rolling_min, np.min),
        (ind.rolling_sum, np.sum),
        (ind.rolling_std, np.std),
    ):
        out = fn(X, n)
        expected = np.array(
            [ref(X[i - n + 1 : i + 1]) if i >= n - 1 else np.nan for i in range(len(X))]
        )
        assert same(out, expected)
    assert np.isnan(ind.rolling_mean(X[:5], 10)).all()


def test_shift() -> None:
    out = ind.shift(np.arange(5.0), 2)
    assert np.isnan(out[:2]).all() and list(out[2:]) == [0.0, 1.0, 2.0]
    assert list(ind.shift(np.arange(3.0), 0)) == [0.0, 1.0, 2.0]
    assert np.isnan(ind.shift(np.arange(3.0), 9)).all()


def test_true_range_and_atr_basic() -> None:
    h = np.array([10.0, 12.0, 11.0])
    lo = np.array([9.0, 10.0, 8.0])
    c = np.array([9.5, 11.0, 9.0])
    assert list(ind.true_range(h, lo, c)) == [1.0, 2.5, 3.0]  # bar 1 gaps up from the prior close
    assert np.isnan(ind.atr(h, lo, c, 3)[:2]).all()


def test_adx_separates_trending_from_choppy_series() -> None:
    t = np.arange(300, dtype=float)
    trend = 100 + 0.5 * t + np.random.default_rng(1).normal(0, 0.05, 300)
    adx_t, pdi, mdi = ind.adx(trend + 0.1, trend - 0.1, trend, 14)
    assert adx_t[-1] > 40 and pdi[-1] > mdi[-1]
    chop = 100 + np.sin(t / 2.0)
    adx_c, _, _ = ind.adx(chop + 0.3, chop - 0.3, chop, 14)
    assert adx_c[-1] < 25
    assert np.isnan(adx_t[:27]).all()  # needs 2n-1 warm-up bars
    down = 100 - 0.5 * t
    _, pdi_d, mdi_d = ind.adx(down + 0.1, down - 0.1, down, 14)
    assert mdi_d[-1] > pdi_d[-1]


def test_efficiency_ratio_extremes() -> None:
    line = np.arange(50, dtype=float)
    assert ind.efficiency_ratio(line, 10)[-1] == pytest.approx(1.0)
    zigzag = np.tile([0.0, 1.0], 25)
    assert ind.efficiency_ratio(zigzag, 10)[-1] == pytest.approx(0.0)
    assert np.isnan(ind.efficiency_ratio(line, 10)[:10]).all()


def test_linreg_slope_recovers_exact_slope() -> None:
    y = 3.0 + 0.25 * np.arange(60)
    assert ind.linreg_slope(y, 20)[-1] == pytest.approx(0.25)
    assert ind.linreg_slope(np.full(60, 5.0), 20)[-1] == pytest.approx(0.0)


def test_zscore_handles_flat_windows_and_matches_definition() -> None:
    z = ind.zscore(X, 30)
    w = X[-30:]
    assert z[-1] == pytest.approx((X[-1] - w.mean()) / w.std())
    flat = ind.zscore(np.full(50, 1.2), 20)
    assert flat[-1] == 0.0 and np.isnan(flat[:19]).all()


def test_directional_persistence() -> None:
    assert ind.directional_persistence(np.arange(30, dtype=float), 10)[-1] == pytest.approx(1.0)
    # No net move over the window -> there is no direction to persist in.
    assert ind.directional_persistence(np.tile([0.0, 1.0], 20), 10)[-1] == pytest.approx(0.0)
    steps = np.array([1, 1, 1, -1, 1, 1, -1, 1, -1, 1], dtype=float)  # 7 up, 3 down
    series = np.concatenate([[0.0], np.cumsum(steps)])
    assert ind.directional_persistence(series, 10)[-1] == pytest.approx(0.7)


def test_realized_vol_and_log_returns() -> None:
    c = np.array([1.0, 1.1, 1.21, 1.331])
    r = ind.log_returns(c)
    assert np.isnan(r[0]) and r[1:] == pytest.approx(np.log(1.1))
    geometric = 1.001 ** np.arange(40)  # constant log return -> zero dispersion
    assert ind.realized_vol(geometric, 10)[-1] == pytest.approx(0.0, abs=1e-12)


def test_rolling_percentile_rank_matches_naive() -> None:
    x = np.concatenate([np.full(5, np.nan), X[:300]])
    out = ind.rolling_percentile_rank(x, window=50, min_periods=10)
    for i in (14, 20, 49, 54, 55, 120, 304):
        lo = max(5, i - 49)
        win = x[lo : i + 1]
        expected = 100.0 * float(np.mean(win <= x[i]))
        assert out[i] == pytest.approx(expected), i
    assert np.isnan(out[:14]).all()
    assert np.isnan(ind.rolling_percentile_rank(np.full(10, np.nan), 5, 2)).all()


def test_swing_pivots_are_confirmed_only_after_right_bars() -> None:
    h = np.array([1, 2, 3, 5, 3, 2, 1, 2, 4, 3, 2, 1, 1, 1], dtype=float)
    lo = h - 0.5
    hi_idx, hi_px, lo_idx, _ = ind.swing_events(h, lo, 3, 3)
    assert list(hi_idx) == [3, 8] and list(hi_px) == [5.0, 4.0]
    assert 6 in lo_idx  # trough at index 6
    latest, latest_idx, previous = ind.confirmed_swing_levels(len(h), hi_idx, hi_px, 3)
    assert np.isnan(latest[:6]).all()  # pivot 3 is unknown until bar 6
    assert latest[6] == 5.0 and latest_idx[6] == 3 and np.isnan(previous[6])
    assert latest[10] == 5.0  # pivot 8 not yet confirmed at bar 10
    assert latest[11] == 4.0 and previous[11] == 5.0 and latest_idx[11] == 8
    assert (latest_idx[:6] == -1).all()
    e_i, e_p, _, _ = ind.swing_events(h[:5], lo[:5], 3, 3)
    assert len(e_i) == 0 and len(e_p) == 0


def test_flat_top_pivot_rule_uses_strict_left_non_strict_right() -> None:
    h = np.array([1, 2, 5, 5, 2, 1, 1], dtype=float)
    hi_idx, _, _, _ = ind.swing_events(h, h - 1, 2, 2)
    assert list(hi_idx) == [2]  # first of two equal highs only


CAUSAL_FUNCS: dict[str, Callable[[np.ndarray], np.ndarray]] = {
    "ema": lambda x: ind.ema(x, 21),
    "rma": lambda x: ind.rma(x, 14),
    "rolling_mean": lambda x: ind.rolling_mean(x, 20),
    "rolling_std": lambda x: ind.rolling_std(x, 20),
    "rolling_max": lambda x: ind.rolling_max(x, 20),
    "zscore": lambda x: ind.zscore(x, 30),
    "er": lambda x: ind.efficiency_ratio(x, 20),
    "slope": lambda x: ind.linreg_slope(x, 20),
    "persistence": lambda x: ind.directional_persistence(x, 10),
    "rv": lambda x: ind.realized_vol(x, 20),
    "pct_rank": lambda x: ind.rolling_percentile_rank(x, 60, 20),
    "log_returns": ind.log_returns,
}


@pytest.mark.parametrize("name", sorted(CAUSAL_FUNCS))
def test_single_series_indicators_are_causal(name: str) -> None:
    f = CAUSAL_FUNCS[name]
    full = f(X)
    for k in (30, 61, 100, 233, 399):
        trunc = f(X[:k])
        assert same(trunc[-1:], full[k - 1 : k]), (name, k)
        assert same(trunc, full[:k]), (name, k)


def test_ohlc_indicators_are_causal() -> None:
    c = random_walk(500, seed=3)
    atr_full = ind.atr(c.high, c.low, c.close, 14)
    adx_full, pdi_full, mdi_full = ind.adx(c.high, c.low, c.close, 14)
    for k in (60, 150, 321, 499):
        sl = c.slice(0, k)
        assert same(ind.atr(sl.high, sl.low, sl.close, 14), atr_full[:k])
        a, p, m = ind.adx(sl.high, sl.low, sl.close, 14)
        assert same(a, adx_full[:k]) and same(p, pdi_full[:k]) and same(m, mdi_full[:k])


def test_swing_levels_are_causal() -> None:
    c = random_walk(600, seed=9)
    full_hi = ind.swing_events(c.high, c.low, 3, 3)
    full_levels = ind.confirmed_swing_levels(len(c), full_hi[0], full_hi[1], 3)
    for k in (80, 200, 333, 599):
        sl = c.slice(0, k)
        ev = ind.swing_events(sl.high, sl.low, 3, 3)
        lv = ind.confirmed_swing_levels(k, ev[0], ev[1], 3)
        for got, want in zip(lv, full_levels, strict=True):
            assert same(np.asarray(got, dtype=float), np.asarray(want[:k], dtype=float))
