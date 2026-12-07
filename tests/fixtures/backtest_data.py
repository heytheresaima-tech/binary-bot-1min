"""TEST-ONLY candle generators with realistic magnitudes for backtest tests (never used in production).

`ar1_series(phi=0)` is a driftless random walk (no exploitable structure by construction);
`phi > 0` plants serial momentum so the pipeline's power can be checked against a known effect.
"""

from __future__ import annotations

import numpy as np

from binary_bot.market.candles import CandleArrays
from fixtures.synthetic import T0


def ar1_series(
    n: int,
    phi: float = 0.0,
    seed: int = 5,
    *,
    sigma: float = 2.5e-4,
    price: float = 1.1,
    spread_points: float = 3.0,
    start: int = T0,
) -> CandleArrays:
    rng = np.random.default_rng(seed)
    eps = rng.normal(0.0, sigma, n)
    ret = np.zeros(n)
    for i in range(1, n):
        ret[i] = phi * ret[i - 1] + eps[i]
    close = price + np.cumsum(ret)
    open_ = np.concatenate([[price], close[:-1]])
    high = np.maximum(open_, close) + np.abs(rng.normal(0.0, sigma / 3, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0.0, sigma / 3, n))
    times = start + 60 * np.arange(n, dtype=np.int64)

    def tick(x: np.ndarray) -> np.ndarray:
        return np.round(x, 5)

    return CandleArrays.from_columns(
        times,
        tick(open_),
        tick(high),
        tick(low),
        tick(close),
        rng.integers(20, 200, n).astype(np.float64),
        np.full(n, spread_points),
    )
