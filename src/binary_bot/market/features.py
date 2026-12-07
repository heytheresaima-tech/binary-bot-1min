"""Causal feature pipeline: M1 features, M5/M15 context built from *completed* bars only.

Everything computed here at bar i uses only candles <= i (verified by the truncation tests in
tests/unit/test_features_causality.py). Higher-timeframe bars become visible to a decision only once
their final M1 minute has closed (`bucket_end <= decision_time`), so an unfinished M5/M15 bar can never
contaminate a decision.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, fields
from typing import Any

import numpy as np

from binary_bot.configuration.settings import FeatureSettings
from binary_bot.market import indicators as ind
from binary_bot.market.candles import CandleArrays, FloatArray, IntArray

_EPS = 1e-12
M1_SECONDS = 60


def _div(a: FloatArray, b: FloatArray) -> FloatArray:
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.asarray(np.where(np.abs(b) > _EPS, a / b, np.nan), dtype=np.float64)


@dataclass(frozen=True, eq=False)
class FeatureSet:
    """Aligned per-bar arrays for one timeframe. NaN marks warm-up / undefined values."""

    time: IntArray
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    volume: FloatArray
    spread: FloatArray
    range_: FloatArray
    tr: FloatArray
    body: FloatArray
    body_ratio: FloatArray
    upper_wick_ratio: FloatArray
    lower_wick_ratio: FloatArray
    close_pos: FloatArray
    ema_fast: FloatArray
    ema_mid: FloatArray
    ema_slow: FloatArray
    atr: FloatArray
    atr_short: FloatArray
    atr_long: FloatArray
    vol_ratio: FloatArray
    atr_pct: FloatArray
    adx: FloatArray
    plus_di: FloatArray
    minus_di: FloatArray
    rv: FloatArray
    rv_ratio: FloatArray
    er: FloatArray
    slope_norm: FloatArray
    roc_fast: FloatArray
    roc_slow: FloatArray
    accel: FloatArray
    persistence: FloatArray
    z: FloatArray
    dist_ema_atr: FloatArray
    range_exp: FloatArray
    vol_rel: FloatArray
    hh_prev: FloatArray
    ll_prev: FloatArray
    sh1: FloatArray
    sh1_idx: IntArray
    sh2: FloatArray
    sl1: FloatArray
    sl1_idx: IntArray
    sl2: FloatArray

    def __len__(self) -> int:
        return len(self.time)

    def slice_to(self, n: int) -> FeatureSet:
        """View of the first n bars (the only way decisions at bar n-1 may see this series)."""
        values: dict[str, Any] = {f.name: getattr(self, f.name)[:n] for f in fields(self)}
        return FeatureSet(**values)

    @classmethod
    def empty(cls) -> FeatureSet:
        values: dict[str, Any] = {}
        for f in fields(cls):
            dtype = np.int64 if f.name in ("time", "sh1_idx", "sl1_idx") else np.float64
            values[f.name] = np.empty(0, dtype=dtype)
        return cls(**values)

    def last(self, name: str) -> float:
        """Latest value of a feature (NaN if unavailable)."""
        arr = getattr(self, name)
        return float(arr[-1]) if len(arr) else float("nan")


def compute_feature_set(c: CandleArrays, cfg: FeatureSettings) -> FeatureSet:
    n = len(c)
    if n == 0:
        return FeatureSet.empty()
    o, h, lo, cl = c.open, c.high, c.low, c.close
    rng = h - lo
    tr = ind.true_range(h, lo, cl)
    body = cl - o
    body_ratio = np.where(rng > _EPS, np.abs(body) / np.where(rng > _EPS, rng, 1.0), 0.0)
    upper = h - np.maximum(o, cl)
    lower = np.minimum(o, cl) - lo
    safe_rng = np.where(rng > _EPS, rng, 1.0)
    upper_ratio = np.where(rng > _EPS, upper / safe_rng, 0.0)
    lower_ratio = np.where(rng > _EPS, lower / safe_rng, 0.0)
    close_pos = np.where(rng > _EPS, (cl - lo) / safe_rng, 0.5)

    atr_ = ind.atr(h, lo, cl, cfg.atr_period)
    atr_s = ind.atr(h, lo, cl, cfg.atr_short)
    atr_l = ind.atr(h, lo, cl, cfg.atr_long)
    adx_v, pdi, mdi = ind.adx(h, lo, cl, cfg.adx_period)
    ema_mid = ind.ema(cl, cfg.ema_mid)

    rv = ind.realized_vol(cl, cfg.rv_window)
    rv_short = ind.realized_vol(cl, max(5, cfg.rv_window // 3))
    rv_long = ind.realized_vol(cl, cfg.rv_window * 2)

    roc_fast = _div(cl - ind.shift(cl, cfg.roc_fast), atr_)
    roc_slow = _div(cl - ind.shift(cl, cfg.roc_slow), atr_)
    vol_ma = ind.rolling_mean(c.volume, cfg.volume_window)

    ev_hi_idx, ev_hi_px, ev_lo_idx, ev_lo_px = ind.swing_events(
        h, lo, cfg.swing_left, cfg.swing_right
    )
    sh1, sh1_idx, sh2 = ind.confirmed_swing_levels(n, ev_hi_idx, ev_hi_px, cfg.swing_right)
    sl1, sl1_idx, sl2 = ind.confirmed_swing_levels(n, ev_lo_idx, ev_lo_px, cfg.swing_right)

    return FeatureSet(
        time=c.time,
        open=o,
        high=h,
        low=lo,
        close=cl,
        volume=c.volume,
        spread=c.spread,
        range_=rng,
        tr=tr,
        body=body,
        body_ratio=body_ratio,
        upper_wick_ratio=upper_ratio,
        lower_wick_ratio=lower_ratio,
        close_pos=close_pos,
        ema_fast=ind.ema(cl, cfg.ema_fast),
        ema_mid=ema_mid,
        ema_slow=ind.ema(cl, cfg.ema_slow),
        atr=atr_,
        atr_short=atr_s,
        atr_long=atr_l,
        vol_ratio=_div(atr_s, atr_l),
        atr_pct=ind.rolling_percentile_rank(atr_, cfg.atr_pct_window, cfg.atr_pct_min_periods),
        adx=adx_v,
        plus_di=pdi,
        minus_di=mdi,
        rv=rv,
        rv_ratio=_div(rv_short, rv_long),
        er=ind.efficiency_ratio(cl, cfg.er_window),
        slope_norm=_div(ind.linreg_slope(cl, cfg.slope_window), atr_),
        roc_fast=roc_fast,
        roc_slow=roc_slow,
        accel=roc_fast - ind.shift(roc_fast, 2),
        persistence=ind.directional_persistence(cl, cfg.persistence_window),
        z=ind.zscore(cl, cfg.z_window),
        dist_ema_atr=_div(cl - ema_mid, atr_),
        # true range relative to the ATR known BEFORE the bar: the bar's own range must not dilute
        # its measured abnormality (ATR smoothing would cap a 9-ATR spike at ~5.7)
        range_exp=_div(tr, ind.shift(atr_, 1)),
        vol_rel=_div(c.volume, vol_ma),
        hh_prev=ind.shift(ind.rolling_max(h, cfg.breakout_lookback), 1),
        ll_prev=ind.shift(ind.rolling_min(lo, cfg.breakout_lookback), 1),
        sh1=sh1,
        sh1_idx=sh1_idx,
        sh2=sh2,
        sl1=sl1,
        sl1_idx=sl1_idx,
        sl2=sl2,
    )


# --------------------------------------------------------------------------- resampling


@dataclass(frozen=True, eq=False)
class ResampledCandles:
    candles: CandleArrays  # bucket-start timestamps
    end_time: IntArray  # bucket_start + period
    m1_count: IntArray  # M1 candles that actually exist in each bucket

    def __len__(self) -> int:
        return len(self.candles)


def resample(m1: CandleArrays, period_seconds: int) -> ResampledCandles:
    """Aggregate M1 candles into `period_seconds` buckets aligned to the epoch grid."""
    n = len(m1)
    if n == 0:
        return ResampledCandles(
            CandleArrays.empty(), np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
        )
    bucket = m1.time - (m1.time % period_seconds)
    change = np.flatnonzero(np.diff(bucket)) + 1
    starts = np.concatenate([[0], change]).astype(np.int64)
    ends = np.concatenate([change, [n]]).astype(np.int64)
    if int(m1.time[0]) % period_seconds != 0 and len(starts) > 0:
        # The window begins mid-bucket: its first bar is an artefact of where history was cut.
        starts, ends = starts[1:], ends[1:]
        if len(starts) == 0:
            return ResampledCandles(
                CandleArrays.empty(), np.empty(0, dtype=np.int64), np.empty(0, dtype=np.int64)
            )
    candles = CandleArrays(
        bucket[starts],
        m1.open[starts],
        np.maximum.reduceat(m1.high, starts),
        np.minimum.reduceat(m1.low, starts),
        m1.close[ends - 1],
        np.add.reduceat(m1.volume, starts),
        m1.spread[ends - 1],
    )
    return ResampledCandles(candles, bucket[starts] + period_seconds, ends - starts)


# --------------------------------------------------------------------------- market view


@dataclass(frozen=True, eq=False)
class MarketView:
    """What a strategy may know at the decision time: closed M1 bars and *completed* M5/M15 bars."""

    m1: FeatureSet
    m5: FeatureSet
    m15: FeatureSet
    index: int

    @property
    def last_closed_open(self) -> int:
        return int(self.m1.time[-1])

    @property
    def target_open(self) -> int:
        """Open time (server epoch) of the candle a signal from this view would target."""
        return self.last_closed_open + M1_SECONDS


@dataclass(frozen=True, eq=False)
class MarketFeatures:
    m1: FeatureSet
    m5: FeatureSet
    m15: FeatureSet
    m5_complete: IntArray  # for each M1 index: number of completed M5 bars at its decision time
    m15_complete: IntArray

    def __len__(self) -> int:
        return len(self.m1)

    def view_at(self, i: int) -> MarketView:
        if i < 0:
            i += len(self.m1)
        if not 0 <= i < len(self.m1):
            raise IndexError(i)
        return MarketView(
            m1=self.m1.slice_to(i + 1),
            m5=self.m5.slice_to(int(self.m5_complete[i])),
            m15=self.m15.slice_to(int(self.m15_complete[i])),
            index=i,
        )


def _htf_features(
    m1: CandleArrays, period: int, cfg: FeatureSettings
) -> tuple[FeatureSet, IntArray]:
    rs = resample(m1, period)
    decision_time = m1.time + M1_SECONDS
    complete = np.searchsorted(rs.end_time, decision_time, side="right").astype(np.int64)
    return compute_feature_set(rs.candles, cfg), complete


def compute_market_features(m1: CandleArrays, cfg: FeatureSettings) -> MarketFeatures:
    """Full causal feature stack for a candle series (backtests and live use the same code)."""
    f5, c5 = _htf_features(m1, 300, cfg)
    f15, c15 = _htf_features(m1, 900, cfg)
    return MarketFeatures(compute_feature_set(m1, cfg), f5, f15, c5, c15)


class LiveFeatureBuilder:
    """Live-path builder with a higher-timeframe cache.

    `prepare()` is called ahead of the next M1 boundary; it warms the M5/M15 feature cache for the
    bars completed so far. At the boundary `build()` reuses those features unless a new HTF bar has
    just completed (1 in 5 / 1 in 15 minutes), so most boundaries only recompute the M1 stack.
    """

    def __init__(self, cfg: FeatureSettings) -> None:
        self._cfg = cfg
        self._lock = threading.Lock()
        self._cache: dict[int, tuple[tuple[int, int, int], FeatureSet]] = {}
        self.hits = 0
        self.misses = 0

    def invalidate(self) -> None:
        with self._lock:
            self._cache.clear()

    def _htf(self, m1: CandleArrays, period: int, decision_time: int) -> tuple[FeatureSet, int]:
        rs = resample(m1, period)
        complete = int(np.searchsorted(rs.end_time, decision_time, side="right"))
        if complete == 0:
            return FeatureSet.empty(), 0
        last_close = float(rs.candles.close[complete - 1])
        key = (complete, int(rs.candles.time[complete - 1]), hash(round(last_close, 10)))
        with self._lock:
            cached = self._cache.get(period)
            if cached is not None and cached[0] == key:
                self.hits += 1
                return cached[1], complete
        complete_candles = rs.candles.slice(0, complete)
        fs = compute_feature_set(complete_candles, self._cfg)
        with self._lock:
            self._cache[period] = (key, fs)
            self.misses += 1
        return fs, complete

    def prepare(self, m1: CandleArrays) -> None:
        """Warm HTF caches for the candles known now (no new M1 bar is assumed)."""
        if len(m1):
            decision_time = int(m1.time[-1]) + M1_SECONDS
            self._htf(m1, 300, decision_time)
            self._htf(m1, 900, decision_time)

    def build(self, m1: CandleArrays) -> MarketView:
        if len(m1) == 0:
            raise ValueError("no candles")
        decision_time = int(m1.time[-1]) + M1_SECONDS
        f1 = compute_feature_set(m1, self._cfg)
        f5, _ = self._htf(m1, 300, decision_time)
        f15, _ = self._htf(m1, 900, decision_time)
        return MarketView(m1=f1, m5=f5, m15=f15, index=len(m1) - 1)


# --------------------------------------------------------------------------- helpers


@dataclass(frozen=True, slots=True)
class TrendBias:
    direction: int  # +1 up, -1 down, 0 none/unknown
    strength: float  # 0..1 (ADX/50, clipped)
    available: bool


def trend_bias(fs: FeatureSet, *, min_bars: int = 30) -> TrendBias:
    """EMA-structure trend bias on the last completed bar of a timeframe."""
    if len(fs) < min_bars:
        return TrendBias(0, 0.0, False)
    fast, mid, slow = fs.last("ema_fast"), fs.last("ema_mid"), fs.last("ema_slow")
    close, adx_v = fs.last("close"), fs.last("adx")
    if not all(np.isfinite([fast, mid, slow, close])):
        return TrendBias(0, 0.0, False)
    strength = float(np.clip(adx_v / 50.0, 0.0, 1.0)) if np.isfinite(adx_v) else 0.0
    if fast > mid > slow and close > mid:
        return TrendBias(1, strength, True)
    if fast < mid < slow and close < mid:
        return TrendBias(-1, strength, True)
    return TrendBias(0, strength, True)


def structure_bias(sh1: float, sh2: float, sl1: float, sl2: float) -> int:
    """+1 HH+HL, -1 LH+LL, else 0 (also 0 when fewer than two confirmed swings exist)."""
    if not all(np.isfinite([sh1, sh2, sl1, sl2])):
        return 0
    if sh1 > sh2 and sl1 > sl2:
        return 1
    if sh1 < sh2 and sl1 < sl2:
        return -1
    return 0
