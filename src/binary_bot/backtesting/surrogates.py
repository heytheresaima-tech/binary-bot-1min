"""Null-hypothesis control: the same pipeline on block-resampled (structure-destroyed) price paths.

Each surrogate keeps the real series' bar-shape distribution, volatility clustering and serial
dependence *within* a block, its time axis, spread and volume, but scrambles everything longer than one
block: multi-bar trends, price levels, support and resistance. If the engine does no better on the real
series than on these surrogates, there is no evidence that it exploits structure longer than the block;
short-range effects (inside a block) are preserved by construction and are not tested by this control.

The marginal return distribution, including any average drift, is preserved too. Signals that merely ride
a persistent drift therefore also win on the surrogates, and the comparison correctly shows no extra edge
from the ordering of the bars.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from binary_bot.backtesting.analysis import Evaluator
from binary_bot.backtesting.simulator import BacktestSimulator
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import compute_market_features


def block_resample(m1: CandleArrays, *, block: int, seed: int, point: float) -> CandleArrays:
    """A surrogate price path built from resampled blocks of real bars (prices rounded to the tick)."""
    n = len(m1)
    if n < 2:
        return m1
    block = max(1, min(block, n))
    rng = np.random.default_rng(seed)
    h_off = np.log(m1.high / m1.open)
    l_off = np.log(m1.low / m1.open)
    c_off = np.log(m1.close / m1.open)
    starts = rng.integers(0, n - block + 1, size=math.ceil(n / block))
    idx = (starts[:, None] + np.arange(block)[None, :]).reshape(-1)[:n]
    log_close = np.log(m1.open[0]) + np.cumsum(c_off[idx])
    log_open = np.concatenate([[np.log(m1.open[0])], log_close[:-1]])
    open_, close = np.exp(log_open), np.exp(log_close)
    high = open_ * np.exp(h_off[idx])
    low = open_ * np.exp(l_off[idx])

    def tick(x: np.ndarray) -> np.ndarray:
        return np.asarray(np.round(x / point) * point, dtype=np.float64)

    return CandleArrays.from_columns(
        m1.time, tick(open_), tick(high), tick(low), tick(close), m1.volume, m1.spread
    )


@dataclass(frozen=True, slots=True)
class SurrogateResult:
    runs: int
    real_win_rate: float | None
    real_decided: int
    win_rates: tuple[float, ...]
    signal_counts: tuple[int, ...]
    mean_win_rate: float | None
    std_win_rate: float | None
    empirical_p: float | None  # share of surrogates at least as good as the real series (smoothed)
    note: str


def run_surrogates(
    m1: CandleArrays,
    simulator: BacktestSimulator,
    ev: Evaluator,
    *,
    runs: int,
    block: int,
    seed: int,
    point: float,
    real_win_rate: float | None,
    real_decided: int,
    cancelled: Callable[[], bool] | None = None,
) -> SurrogateResult:
    rates: list[float] = []
    counts: list[int] = []
    for k in range(runs):
        if cancelled is not None and cancelled():
            break
        fake = block_resample(m1, block=block, seed=seed + 1000 + k, point=point)
        feats = compute_market_features(fake, simulator.settings.features)
        result = simulator.run(fake, features=feats)
        stats = ev.stats(ev.configured(result.trades), bootstrap=False)
        counts.append(stats.decided)
        if stats.win_rate is not None:
            rates.append(stats.win_rate)
    if not rates:
        return SurrogateResult(
            len(counts), real_win_rate, real_decided, (), tuple(counts), None, None, None,
            "the surrogate series produced no decided trades, so no comparison is possible",
        )  # fmt: skip
    mean = float(np.mean(rates))
    std = float(np.std(rates, ddof=1)) if len(rates) > 1 else None
    p = None
    if real_win_rate is not None:
        p = (1 + sum(1 for r in rates if r >= real_win_rate)) / (1 + len(rates))
    scale = f"{block} bars"
    if real_win_rate is None or p is None:
        note = "the real series produced no decided trades"
    elif p < 0.05:
        note = (
            f"real win rate {real_win_rate:.1%} exceeds the surrogates (mean {mean:.1%}, p={p:.3f}); "
            f"consistent with signals that exploit structure longer than {scale}; this is a hypothesis "
            "for independent forward validation, not proof"
        )
    else:
        note = (
            f"real win rate {real_win_rate:.1%} is not distinguishable from surrogates that keep bar "
            f"shapes and dependence within {scale} but destroy longer-range structure "
            f"(mean {mean:.1%}, p={p:.2f}); no evidence that the signals exploit structure longer "
            f"than {scale}"
        )
    return SurrogateResult(
        len(counts), real_win_rate, real_decided, tuple(rates), tuple(counts), mean, std, p, note
    )
