"""Vectorised, strictly causal indicators.

Contract (enforced by tests/unit/test_indicators.py): for every function `f` and every k,
`f(x[:k])[k-1] == f(x)[k-1]` - the value at bar i depends only on bars <= i. Warm-up values are NaN.
Inputs must be finite (the candle layer guarantees it).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from scipy.signal import lfilter

from binary_bot.market.candles import FloatArray, IntArray

_EPS = 1e-12


def _f(x: FloatArray | list[float]) -> FloatArray:
    return np.asarray(x, dtype=np.float64)


def shift(x: FloatArray, k: int) -> FloatArray:
    """Value k bars ago (NaN where unavailable)."""
    out = np.full(len(x), np.nan)
    if k <= 0:
        return _f(x).copy()
    if k < len(x):
        out[k:] = x[:-k]
    return out


def _recursive(x: FloatArray, alpha: float, min_periods: int) -> FloatArray:
    if len(x) == 0:
        return np.empty(0)
    y, _ = lfilter([alpha], [1.0, -(1.0 - alpha)], x, zi=np.array([(1.0 - alpha) * x[0]]))
    out: FloatArray = np.asarray(y, dtype=np.float64)
    out[: max(0, min_periods - 1)] = np.nan
    return out


def ema(x: FloatArray, span: int, *, min_periods: int | None = None) -> FloatArray:
    """Exponential moving average, alpha = 2/(span+1), seeded with the first value."""
    return _recursive(_f(x), 2.0 / (span + 1.0), span if min_periods is None else min_periods)


def rma(x: FloatArray, n: int, *, min_periods: int | None = None) -> FloatArray:
    """Wilder smoothing, alpha = 1/n (used by ATR/ADX)."""
    return _recursive(_f(x), 1.0 / n, n if min_periods is None else min_periods)


def _rolling(x: FloatArray, n: int, func: Callable[..., Any]) -> FloatArray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1 :] = func(sliding_window_view(x, n), axis=1)
    return out


def rolling_mean(x: FloatArray, n: int) -> FloatArray:
    return _rolling(_f(x), n, np.mean)


def rolling_std(x: FloatArray, n: int, ddof: int = 0) -> FloatArray:
    return _rolling(_f(x), n, lambda w, axis: np.std(w, axis=axis, ddof=ddof))


def rolling_max(x: FloatArray, n: int) -> FloatArray:
    return _rolling(_f(x), n, np.max)


def rolling_min(x: FloatArray, n: int) -> FloatArray:
    return _rolling(_f(x), n, np.min)


def rolling_sum(x: FloatArray, n: int) -> FloatArray:
    return _rolling(_f(x), n, np.sum)


def true_range(high: FloatArray, low: FloatArray, close: FloatArray) -> FloatArray:
    h, lo, c = _f(high), _f(low), _f(close)
    tr = h - lo
    if len(c) > 1:
        prev = c[:-1]
        tr[1:] = np.maximum(tr[1:], np.maximum(np.abs(h[1:] - prev), np.abs(lo[1:] - prev)))
    return tr


def atr(high: FloatArray, low: FloatArray, close: FloatArray, n: int = 14) -> FloatArray:
    return rma(true_range(high, low, close), n)


def adx(
    high: FloatArray, low: FloatArray, close: FloatArray, n: int = 14
) -> tuple[FloatArray, FloatArray, FloatArray]:
    """Wilder ADX with +DI/-DI. Returns (adx, plus_di, minus_di)."""
    h, lo, c = _f(high), _f(low), _f(close)
    size = len(c)
    plus_dm = np.zeros(size)
    minus_dm = np.zeros(size)
    if size > 1:
        up = h[1:] - h[:-1]
        down = lo[:-1] - lo[1:]
        plus_dm[1:] = np.where((up > down) & (up > 0), up, 0.0)
        minus_dm[1:] = np.where((down > up) & (down > 0), down, 0.0)
    tr_s = rma(true_range(h, lo, c), n, min_periods=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        plus_di = 100.0 * rma(plus_dm, n, min_periods=1) / np.where(tr_s > _EPS, tr_s, np.nan)
        minus_di = 100.0 * rma(minus_dm, n, min_periods=1) / np.where(tr_s > _EPS, tr_s, np.nan)
        denom = plus_di + minus_di
        dx = np.where(denom > _EPS, 100.0 * np.abs(plus_di - minus_di) / denom, 0.0)
    dx = np.nan_to_num(dx, nan=0.0)
    adx_v = rma(dx, n, min_periods=1)
    adx_v[: 2 * n - 1] = np.nan
    plus_di[:n] = np.nan
    minus_di[:n] = np.nan
    return adx_v, plus_di, minus_di


def log_returns(close: FloatArray) -> FloatArray:
    c = _f(close)
    out = np.full(len(c), np.nan)
    if len(c) > 1:
        out[1:] = np.log(c[1:] / c[:-1])
    return out


def realized_vol(close: FloatArray, n: int) -> FloatArray:
    """Rolling standard deviation of log returns (per-bar realised volatility)."""
    r = log_returns(close)
    out = np.full(len(r), np.nan)
    if len(r) > n:
        out[n:] = np.std(sliding_window_view(r[1:], n), axis=1, ddof=1)
    return out


def rolling_percentile_rank(
    x: FloatArray, window: int, min_periods: int, *, chunk: int = 4096
) -> FloatArray:
    """Percent (0-100) of the trailing window (incl. current) that is <= current value.

    Uses an expanding window until `window` bars exist. NaNs in `x` (warm-up) are skipped.
    """
    x = _f(x)
    out = np.full(len(x), np.nan)
    finite = np.flatnonzero(np.isfinite(x))
    if len(finite) == 0:
        return out
    start = int(finite[0])
    y = x[start:]
    m = len(y)
    exp_end = min(window - 1, m)
    for i in range(min_periods - 1, exp_end):
        out[start + i] = 100.0 * float(np.mean(y[: i + 1] <= y[i]))
    if m >= window:
        view = sliding_window_view(y, window)
        for s in range(0, len(view), chunk):
            w = view[s : s + chunk]
            ranks = 100.0 * np.mean(w <= w[:, -1:], axis=1)
            out[start + window - 1 + s : start + window - 1 + s + len(ranks)] = ranks
    return out


def efficiency_ratio(close: FloatArray, n: int) -> FloatArray:
    """Kaufman efficiency ratio: |net change| / sum(|bar changes|) over n bars (0..1)."""
    c = _f(close)
    out = np.full(len(c), np.nan)
    if len(c) > n:
        net = np.abs(c[n:] - c[:-n])
        path = np.sum(np.abs(np.diff(sliding_window_view(c, n + 1), axis=1)), axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            out[n:] = np.where(path > _EPS, net / path, 0.0)
    return out


def linreg_slope(y: FloatArray, n: int) -> FloatArray:
    """Least-squares slope (price units per bar) over a trailing window of n bars."""
    y = _f(y)
    out = np.full(len(y), np.nan)
    if len(y) >= n:
        t = np.arange(n, dtype=np.float64)
        t -= t.mean()
        kernel = t / np.sum(t * t)
        out[n - 1 :] = np.convolve(y, kernel[::-1], mode="valid")
    return out


def zscore(x: FloatArray, n: int) -> FloatArray:
    """Rolling z-score of x against its trailing mean/std (population std). Flat window -> 0."""
    x = _f(x)
    mean = rolling_mean(x, n)
    std = rolling_std(x, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(std > _EPS, (x - mean) / std, 0.0)
    z[: n - 1] = np.nan
    return np.asarray(z, dtype=np.float64)


def directional_persistence(close: FloatArray, n: int) -> FloatArray:
    """Share (0-1) of the last n bar-changes that point the same way as the net move."""
    c = _f(close)
    out = np.full(len(c), np.nan)
    if len(c) > n:
        d = np.diff(c)
        w = sliding_window_view(d, n)
        net = np.sign(np.sum(w, axis=1))
        out[n:] = np.mean(np.sign(w) == net[:, None], axis=1)
    return out


def swing_events(
    high: FloatArray, low: FloatArray, left: int, right: int
) -> tuple[IntArray, FloatArray, IntArray, FloatArray]:
    """Fractal pivots. A pivot at bar j is only *confirmed* at bar j+right.

    High pivot: high[j] > max(high[j-left:j]) and high[j] >= max(high[j+1:j+right+1]).
    Returns (high_idx, high_price, low_idx, low_price) ordered by pivot index (== by confirmation).
    """
    h, lo = _f(high), _f(low)
    n = len(h)
    empty_i = np.empty(0, dtype=np.int64)
    empty_f = np.empty(0)
    if n < left + right + 1:
        return empty_i, empty_f, empty_i, empty_f
    js = np.arange(left, n - right)
    left_h = sliding_window_view(h, left)[js - left].max(axis=1)
    right_h = sliding_window_view(h, right)[js + 1].max(axis=1)
    left_l = sliding_window_view(lo, left)[js - left].min(axis=1)
    right_l = sliding_window_view(lo, right)[js + 1].min(axis=1)
    is_high = (h[js] > left_h) & (h[js] >= right_h)
    is_low = (lo[js] < left_l) & (lo[js] <= right_l)
    return (
        js[is_high].astype(np.int64),
        h[js[is_high]],
        js[is_low].astype(np.int64),
        lo[js[is_low]],
    )


def confirmed_swing_levels(
    n: int, ev_idx: IntArray, ev_price: FloatArray, right: int
) -> tuple[FloatArray, IntArray, FloatArray]:
    """Forward-fill pivot events as they become *known*.

    Returns arrays of length n: latest confirmed pivot price, its bar index (-1 if none) and the
    previous confirmed pivot price - all as of each bar i (pivot j visible only from j+right).
    """
    latest = np.full(n, np.nan)
    latest_idx = np.full(n, -1, dtype=np.int64)
    previous = np.full(n, np.nan)
    if len(ev_idx) == 0:
        return latest, latest_idx, previous
    conf = ev_idx + right
    count = np.searchsorted(conf, np.arange(n), side="right")
    has1 = count >= 1
    latest[has1] = ev_price[count[has1] - 1]
    latest_idx[has1] = ev_idx[count[has1] - 1]
    has2 = count >= 2
    previous[has2] = ev_price[count[has2] - 2]
    return latest, latest_idx, previous
