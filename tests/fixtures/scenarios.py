"""TEST-ONLY helpers that hand-craft the final candles of a series so that a strategy's setup is
present (or deliberately absent) by construction. Sizes are expressed in ATR units of the base series.
Never imported by production code.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from binary_bot.configuration.settings import AppSettings
from binary_bot.core.models import RegimeAssessment, StrategyEvaluation
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import LiveFeatureBuilder, MarketView, compute_market_features
from binary_bot.strategies.base import BaseStrategy, StrategyContext
from binary_bot.strategies.regime import classify_regime
from fixtures.synthetic import random_walk

SETTINGS = AppSettings()
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Bar:
    o: float
    h: float
    lo: float
    c: float
    volume: float = 100.0


def append_bars(base: CandleArrays, bars: Sequence[Bar], *, step: int = 60) -> CandleArrays:
    t0 = int(base.time[-1]) + step
    n = len(bars)
    times = t0 + step * np.arange(n, dtype=np.int64)
    return CandleArrays.from_columns(
        np.concatenate([base.time, times]),
        np.concatenate([base.open, [b.o for b in bars]]),
        np.concatenate([base.high, [b.h for b in bars]]),
        np.concatenate([base.low, [b.lo for b in bars]]),
        np.concatenate([base.close, [b.c for b in bars]]),
        np.concatenate([base.volume, [b.volume for b in bars]]),
        np.concatenate([base.spread, np.full(n, 8.0)]),
    )


def view_of(m1: CandleArrays) -> MarketView:
    return LiveFeatureBuilder(SETTINGS.features).build(m1)


def context(m1: CandleArrays, regime: RegimeAssessment | None = None) -> StrategyContext:
    view = view_of(m1)
    return StrategyContext("EURUSD", view, regime or classify_regime(view, SETTINGS.regime), NOW)


def base_series(seed: int = 21, *, pct_range: tuple[float, float] = (45.0, 55.0)) -> CandleArrays:
    """A random-walk prefix that ends at a mid-range ATR percentile (so volatility filters pass)."""
    full = random_walk(1500, seed=seed)
    pct = view_of(full).m1.atr_pct  # causal, so slicing afterwards is equivalent
    warm = SETTINGS.features.warmup_bars + 20
    for end in range(warm, len(full)):
        if pct_range[0] <= pct[end] <= pct_range[1]:
            return full.slice(0, end + 1)
    raise AssertionError("no suitable end index found; adjust seed")


def atr_of(m1: CandleArrays) -> float:
    return float(view_of(m1).m1.atr[-1])


def walk(
    start: float, deltas: Iterable[float], *, wick: float = 0.0, volume: float = 100.0
) -> list[Bar]:
    """Consecutive bars: each opens at the previous close and moves by delta (absolute price)."""
    out: list[Bar] = []
    px = start
    for d in deltas:
        c = px + d
        out.append(Bar(px, max(px, c) + wick, min(px, c) - wick, c, volume))
        px = c
    return out


def legs(
    start: float, spec: Sequence[tuple[float, int]], *, wick: float = 0.0, volume: float = 100.0
) -> list[Bar]:
    """Straight price legs: each (total_move, bars) is split into equal one-bar moves."""
    deltas: list[float] = []
    for total, bars in spec:
        deltas += [total / bars] * bars
    return walk(start, deltas, wick=wick, volume=volume)


def join(first: CandleArrays, second: CandleArrays) -> CandleArrays:
    """Continue `first` with `second`, shifting its prices and times so the series is continuous."""
    shift_px = float(first.close[-1]) - float(second.open[0])
    shift_t = int(first.time[-1]) + 60 - int(second.time[0])
    return CandleArrays.from_columns(
        np.concatenate([first.time, second.time + shift_t]),
        np.concatenate([first.open, second.open + shift_px]),
        np.concatenate([first.high, second.high + shift_px]),
        np.concatenate([first.low, second.low + shift_px]),
        np.concatenate([first.close, second.close + shift_px]),
        np.concatenate([first.volume, second.volume]),
        np.concatenate([first.spread, second.spread]),
    )


def scan(
    strategy: BaseStrategy, m1: CandleArrays, *, start: int | None = None
) -> list[tuple[int, StrategyEvaluation]]:
    """Evaluate `strategy` at every bar of `m1` with the (causal) backtest feature stack."""
    mf = compute_market_features(m1, SETTINGS.features)
    out: list[tuple[int, StrategyEvaluation]] = []
    for i in range(SETTINGS.features.warmup_bars if start is None else start, len(m1)):
        view = mf.view_at(i)
        ctx = StrategyContext("EURUSD", view, classify_regime(view, SETTINGS.regime), NOW)
        out.append((i, strategy.evaluate(ctx)))
    return out
