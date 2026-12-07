"""TEST-ONLY synthetic candle generators (seeded). Never imported by production code.

They exist to exercise algorithms with data whose structure is known in advance (a clean trend, a
mean-reverting range, a gap, ...). Results on such data say nothing about real-market performance.
"""

from __future__ import annotations

import numpy as np

from binary_bot.market.candles import CandleArrays

T0 = 1_800_000_000  # divisible by 900, so M5/M15 buckets align with the series start


def _build(
    path: np.ndarray, rng: np.random.Generator, vol: float, start: int, step: int = 60
) -> CandleArrays:
    n = path.shape[0]
    o, c = path[:, 0], path[:, -1]
    wick_hi = np.abs(rng.normal(0, vol / 3, n))
    wick_lo = np.abs(rng.normal(0, vol / 3, n))
    h = path.max(axis=1) + wick_hi
    lo = path.min(axis=1) - wick_lo
    times = start + step * np.arange(n, dtype=np.int64)
    volume = rng.integers(20, 200, n).astype(np.float64)
    spread = np.full(n, 8.0)
    return CandleArrays.from_columns(times, o, h, lo, c, volume, spread)


def random_walk(
    n: int = 2000,
    *,
    seed: int = 7,
    drift: float = 0.0,
    vol: float = 6e-5,
    price: float = 1.10000,
    start: int = T0,
) -> CandleArrays:
    rng = np.random.default_rng(seed)
    steps = rng.normal(drift / 4, vol / 2, size=(n, 4))
    path = price + np.cumsum(steps.reshape(-1)).reshape(n, 4)
    return _build(path, rng, vol, start)


def trending_with_pullbacks(
    n: int = 1500,
    *,
    seed: int = 11,
    up: bool = True,
    vol: float = 4e-5,
    leg: int = 25,
    pullback: int = 8,
    price: float = 1.10000,
    start: int = T0,
) -> CandleArrays:
    """Impulse legs with the trend, interrupted by shallow counter-trend pullbacks."""
    rng = np.random.default_rng(seed)
    sign = 1.0 if up else -1.0
    drift = np.zeros(n * 4)
    pos = 0
    while pos < n:
        for k in range(leg):
            if pos + k < n:
                drift[(pos + k) * 4 : (pos + k + 1) * 4] = sign * vol * 0.55
        pos += leg
        for k in range(pullback):
            if pos + k < n:
                drift[(pos + k) * 4 : (pos + k + 1) * 4] = -sign * vol * 0.45
        pos += pullback
    steps = drift + rng.normal(0, vol / 2.5, n * 4)
    path = (price + np.cumsum(steps)).reshape(n, 4)
    return _build(path, rng, vol, start)


def mean_reverting(
    n: int = 1500,
    *,
    seed: int = 5,
    vol: float = 3e-5,
    kappa: float = 0.15,
    price: float = 1.10000,
    start: int = T0,
) -> CandleArrays:
    """Ornstein-Uhlenbeck style range: pulls back towards `price`."""
    rng = np.random.default_rng(seed)
    x = np.empty(n * 4)
    cur = price
    shocks = rng.normal(0, vol, n * 4)
    for i in range(n * 4):
        cur += kappa * (price - cur) / 4 + shocks[i]
        x[i] = cur
    return _build(x.reshape(n, 4), rng, vol, start)


def with_gap(base: CandleArrays, at: int, missing: int) -> CandleArrays:
    """Remove `missing` consecutive candles after index `at` (a data gap)."""
    keep = np.ones(len(base), dtype=bool)
    keep[at + 1 : at + 1 + missing] = False
    return CandleArrays(
        base.time[keep],
        base.open[keep],
        base.high[keep],
        base.low[keep],
        base.close[keep],
        base.volume[keep],
        base.spread[keep],
    )
