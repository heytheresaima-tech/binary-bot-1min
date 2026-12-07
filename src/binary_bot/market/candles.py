"""Candle containers, validation and a bounded, thread-safe store of *closed* candles.

All arrays are read-only NumPy views of float64/int64 data. `time` is the MT5 bar-open timestamp
(server epoch seconds) and is the authoritative candle identity.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import numpy as np
from numpy.typing import NDArray

from binary_bot.core.models import Candle

FloatArray = NDArray[np.float64]
IntArray = NDArray[np.int64]
BoolArray = NDArray[np.bool_]


def _ro(a: NDArray[Any]) -> None:
    a.setflags(write=False)


@dataclass(frozen=True, eq=False)
class CandleArrays:
    time: IntArray
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    volume: FloatArray
    spread: FloatArray

    def __post_init__(self) -> None:
        n = len(self.time)
        for name in ("open", "high", "low", "close", "volume", "spread"):
            if len(getattr(self, name)) != n:
                raise ValueError(f"column {name!r} length differs from time column")
        for arr in (
            self.time,
            self.open,
            self.high,
            self.low,
            self.close,
            self.volume,
            self.spread,
        ):
            _ro(arr)

    def __len__(self) -> int:
        return len(self.time)

    @classmethod
    def empty(cls) -> CandleArrays:
        return cls.from_columns([], [], [], [], [], [], [])

    @classmethod
    def from_columns(
        cls,
        time: Iterable[int] | IntArray,
        open_: Iterable[float] | FloatArray,
        high: Iterable[float] | FloatArray,
        low: Iterable[float] | FloatArray,
        close: Iterable[float] | FloatArray,
        volume: Iterable[float] | FloatArray | None = None,
        spread: Iterable[float] | FloatArray | None = None,
    ) -> CandleArrays:
        t = np.array(list(time) if not isinstance(time, np.ndarray) else time, dtype=np.int64)
        n = len(t)

        def col(v: Iterable[float] | FloatArray | None) -> FloatArray:
            if v is None:
                return np.zeros(n, dtype=np.float64)
            return np.array(list(v) if not isinstance(v, np.ndarray) else v, dtype=np.float64)

        return cls(t, col(open_), col(high), col(low), col(close), col(volume), col(spread))

    @classmethod
    def from_candles(cls, candles: Sequence[Candle]) -> CandleArrays:
        return cls.from_columns(
            [c.time for c in candles],
            [c.open for c in candles],
            [c.high for c in candles],
            [c.low for c in candles],
            [c.close for c in candles],
            [c.tick_volume for c in candles],
            [c.spread for c in candles],
        )

    @classmethod
    def from_records(cls, records: NDArray[Any]) -> CandleArrays:
        """Build from an MT5 `copy_rates_*` structured array (time, open, high, low, close, ...)."""
        names = records.dtype.names or ()
        vol = records["tick_volume"] if "tick_volume" in names else None
        spr = records["spread"] if "spread" in names else None
        return cls.from_columns(
            records["time"].astype(np.int64),
            records["open"].astype(np.float64),
            records["high"].astype(np.float64),
            records["low"].astype(np.float64),
            records["close"].astype(np.float64),
            None if vol is None else vol.astype(np.float64),
            None if spr is None else spr.astype(np.float64),
        )

    def slice(self, start: int | None = None, stop: int | None = None) -> CandleArrays:
        s = slice(start, stop)
        return CandleArrays(
            self.time[s],
            self.open[s],
            self.high[s],
            self.low[s],
            self.close[s],
            self.volume[s],
            self.spread[s],
        )

    def tail(self, n: int) -> CandleArrays:
        return self.slice(max(0, len(self) - n), None)

    def candle_at(self, index: int) -> Candle:
        return Candle(
            int(self.time[index]),
            float(self.open[index]),
            float(self.high[index]),
            float(self.low[index]),
            float(self.close[index]),
            float(self.volume[index]),
            float(self.spread[index]),
        )

    def last(self) -> Candle:
        if len(self) == 0:
            raise IndexError("no candles")
        return self.candle_at(len(self) - 1)

    def copy(self) -> CandleArrays:
        return CandleArrays(
            self.time.copy(),
            self.open.copy(),
            self.high.copy(),
            self.low.copy(),
            self.close.copy(),
            self.volume.copy(),
            self.spread.copy(),
        )


# --------------------------------------------------------------------------- validation


class CandleIssueKind(StrEnum):
    NON_FINITE = "non_finite"
    NON_POSITIVE = "non_positive"
    OHLC_INCONSISTENT = "ohlc_inconsistent"
    DUPLICATE_TIME = "duplicate_time"
    OUT_OF_ORDER = "out_of_order"
    NEGATIVE_VOLUME = "negative_volume"


@dataclass(frozen=True, slots=True)
class CandleIssue:
    kind: CandleIssueKind
    index: int
    detail: str


def invalid_row_mask(c: CandleArrays) -> BoolArray:
    """Rows that violate value-level constraints (finite, positive, high/low consistent)."""
    finite = np.isfinite(c.open) & np.isfinite(c.high) & np.isfinite(c.low) & np.isfinite(c.close)
    with np.errstate(invalid="ignore"):
        positive = (c.open > 0) & (c.high > 0) & (c.low > 0) & (c.close > 0)
        consistent = (
            (c.high >= c.low)
            & (c.high >= c.open)
            & (c.high >= c.close)
            & (c.low <= c.open)
            & (c.low <= c.close)
        )
        volume_ok = c.volume >= 0
    return ~(finite & positive & consistent & volume_ok)


def validate_candles(c: CandleArrays, *, max_issues: int = 50) -> list[CandleIssue]:
    """List problems found in a candle series (never mutates the data)."""
    issues: list[CandleIssue] = []
    n = len(c)
    if n == 0:
        return issues
    finite_mask = (
        np.isfinite(c.open) & np.isfinite(c.high) & np.isfinite(c.low) & np.isfinite(c.close)
    )
    for i in np.flatnonzero(~finite_mask)[:max_issues]:
        issues.append(CandleIssue(CandleIssueKind.NON_FINITE, int(i), "NaN/inf price"))
    with np.errstate(invalid="ignore"):
        nonpos = finite_mask & ((c.open <= 0) | (c.high <= 0) | (c.low <= 0) | (c.close <= 0))
        inconsistent = (
            finite_mask
            & ~nonpos
            & ~(
                (c.high >= c.low)
                & (c.high >= c.open)
                & (c.high >= c.close)
                & (c.low <= c.open)
                & (c.low <= c.close)
            )
        )
        negvol = c.volume < 0
    for i in np.flatnonzero(nonpos)[:max_issues]:
        issues.append(CandleIssue(CandleIssueKind.NON_POSITIVE, int(i), "non-positive price"))
    for i in np.flatnonzero(inconsistent)[:max_issues]:
        issues.append(
            CandleIssue(
                CandleIssueKind.OHLC_INCONSISTENT, int(i), "high/low do not bound open/close"
            )
        )
    for i in np.flatnonzero(negvol)[:max_issues]:
        issues.append(CandleIssue(CandleIssueKind.NEGATIVE_VOLUME, int(i), "negative volume"))
    if n > 1:
        dt = np.diff(c.time)
        for i in np.flatnonzero(dt == 0)[:max_issues]:
            issues.append(
                CandleIssue(
                    CandleIssueKind.DUPLICATE_TIME, int(i + 1), f"duplicate bar {c.time[i + 1]}"
                )
            )
        for i in np.flatnonzero(dt < 0)[:max_issues]:
            issues.append(
                CandleIssue(CandleIssueKind.OUT_OF_ORDER, int(i + 1), "timestamp goes backwards")
            )
    return issues[:max_issues]


def sanitize(c: CandleArrays) -> tuple[CandleArrays, int, int, int]:
    """Sort by time, drop invalid rows and duplicates (last wins).

    Returns (clean, dropped_invalid, dropped_duplicates, reordered_flag).
    """
    n = len(c)
    if n == 0:
        return c, 0, 0, 0
    reordered = int(bool(np.any(np.diff(c.time) < 0)))
    order = np.argsort(c.time, kind="stable")
    t = c.time[order]
    keep_last = np.append(t[1:] != t[:-1], True)
    dup = int(n - np.count_nonzero(keep_last))
    sel = order[keep_last]
    deduped = CandleArrays(
        c.time[sel],
        c.open[sel],
        c.high[sel],
        c.low[sel],
        c.close[sel],
        c.volume[sel],
        c.spread[sel],
    )
    bad = invalid_row_mask(deduped)
    dropped_invalid = int(np.count_nonzero(bad))
    if dropped_invalid:
        good = ~bad
        deduped = CandleArrays(
            deduped.time[good],
            deduped.open[good],
            deduped.high[good],
            deduped.low[good],
            deduped.close[good],
            deduped.volume[good],
            deduped.spread[good],
        )
    return deduped, dropped_invalid, dup, reordered


# --------------------------------------------------------------------------- store


@dataclass(frozen=True, slots=True)
class MergeResult:
    appended: int = 0
    duplicates: int = 0
    restated: int = 0
    backfilled: int = 0
    rejected_invalid: int = 0
    reordered: bool = False
    missing_before_first_append: int = 0
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def changed_history(self) -> bool:
        """True when previously stored candles were altered or filled in (invalidate caches)."""
        return self.restated > 0 or self.backfilled > 0


class CandleStore:
    """Bounded window of closed M1 candles for one instrument.

    The forming (unfinished) candle is *never* stored here; callers hold it separately so it cannot
    leak into completed-candle calculations.
    """

    def __init__(self, capacity: int, period_seconds: int = 60) -> None:
        if capacity < 10:
            raise ValueError("capacity too small")
        self._capacity = capacity
        self._period = period_seconds
        self._lock = threading.Lock()
        self._data = CandleArrays.empty()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    @property
    def last_time(self) -> int | None:
        with self._lock:
            return int(self._data.time[-1]) if len(self._data) else None

    def snapshot(self) -> CandleArrays:
        """Immutable copy of the stored closed candles (safe to use outside the lock)."""
        with self._lock:
            return self._data.copy()

    def clear(self) -> None:
        with self._lock:
            self._data = CandleArrays.empty()

    def merge_closed(self, incoming: CandleArrays) -> MergeResult:
        """Merge closed candles. Incoming wins on identical timestamps (restatements are counted)."""
        clean, rejected, dup_in, reordered = sanitize(incoming)
        notes: list[str] = []
        if rejected:
            notes.append(f"{rejected} invalid candle(s) rejected")
        with self._lock:
            old = self._data
            if len(clean) == 0:
                return MergeResult(
                    rejected_invalid=rejected, duplicates=dup_in, reordered=bool(reordered)
                )
            if len(old) == 0:
                self._data = self._trim(clean)
                return MergeResult(
                    appended=len(clean),
                    duplicates=dup_in,
                    rejected_invalid=rejected,
                    reordered=bool(reordered),
                    notes=tuple(notes),
                )
            last_old = int(old.time[-1])
            # Fast path: purely newer candles.
            if int(clean.time[0]) > last_old:
                missing = max(0, (int(clean.time[0]) - last_old) // self._period - 1)
                self._data = self._trim(_concat(old, clean))
                return MergeResult(
                    appended=len(clean),
                    duplicates=dup_in,
                    rejected_invalid=rejected,
                    reordered=bool(reordered),
                    missing_before_first_append=missing,
                    notes=tuple(notes),
                )
            # General path: overlap with stored history.
            idx = np.searchsorted(old.time, clean.time)
            in_range = idx < len(old)
            exists = np.zeros(len(clean), dtype=bool)
            exists[in_range] = old.time[idx[in_range]] == clean.time[in_range]
            restated = 0
            for k in np.flatnonzero(exists):
                j = int(idx[k])
                if not (
                    old.open[j] == clean.open[k]
                    and old.high[j] == clean.high[k]
                    and old.low[j] == clean.low[k]
                    and old.close[j] == clean.close[k]
                ):
                    restated += 1
            new_mask = ~exists
            newer = new_mask & (clean.time > last_old)
            backfill = new_mask & ~newer
            appended = int(np.count_nonzero(newer))
            backfilled = int(np.count_nonzero(backfill))
            duplicates = dup_in + int(np.count_nonzero(exists)) - restated
            if restated or backfilled or appended:
                merged = _merge_prefer_new(old, clean)
                self._data = self._trim(merged)
            if restated:
                notes.append(f"{restated} stored candle(s) were restated by the feed")
            first_new_gap = 0
            if appended:
                first_newer = int(clean.time[np.flatnonzero(newer)[0]])
                prev_candidates = np.concatenate([old.time, clean.time[~newer]])
                prev = int(prev_candidates[prev_candidates < first_newer].max())
                first_new_gap = max(0, (first_newer - prev) // self._period - 1)
            return MergeResult(
                appended=appended,
                duplicates=duplicates,
                restated=restated,
                backfilled=backfilled,
                rejected_invalid=rejected,
                reordered=bool(reordered),
                missing_before_first_append=first_new_gap,
                notes=tuple(notes),
            )

    def _trim(self, data: CandleArrays) -> CandleArrays:
        if len(data) > self._capacity:
            return data.tail(self._capacity).copy()
        return data


def _concat(a: CandleArrays, b: CandleArrays) -> CandleArrays:
    return CandleArrays(
        np.concatenate([a.time, b.time]),
        np.concatenate([a.open, b.open]),
        np.concatenate([a.high, b.high]),
        np.concatenate([a.low, b.low]),
        np.concatenate([a.close, b.close]),
        np.concatenate([a.volume, b.volume]),
        np.concatenate([a.spread, b.spread]),
    )


def _merge_prefer_new(old: CandleArrays, new: CandleArrays) -> CandleArrays:
    both = _concat(old, new)
    order = np.argsort(both.time, kind="stable")
    t = both.time[order]
    keep_last = np.append(t[1:] != t[:-1], True)
    sel = order[keep_last]
    return CandleArrays(
        both.time[sel],
        both.open[sel],
        both.high[sel],
        both.low[sel],
        both.close[sel],
        both.volume[sel],
        both.spread[sel],
    )
