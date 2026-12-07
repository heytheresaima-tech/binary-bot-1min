"""Layer-1 data integrity: decide whether market data is fit for a decision *right now*.

The evaluation is a pure function of its inputs (closed candles, the forming candle's open time,
tick age, PC clock). Checks, in priority order:

  1. market closed (weekend window + silent feed)        -> MARKET_CLOSED  (informational)
  2. no / old ticks while the market should be open      -> FEED_INTERRUPTED
  3. not enough history                                   -> INSUFFICIENT_HISTORY
  4. invalid rows rejected, restated last candle, jumps   -> INVALID
  5. just-closed minute missing (MT5 omits tick-less
     minutes) or forming bar not the immediate successor  -> STALE
  6. missing minutes / long gaps in the contiguity window -> GAP_DETECTED

A candle is treated as *closed* only once MT5 has opened the next one (a later minute exists), which
guarantees no further ticks can still change it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np

from binary_bot.configuration.settings import FilterSettings
from binary_bot.core.enums import DataQualityStatus
from binary_bot.market.candles import CandleArrays
from binary_bot.market.sessions import is_weekly_closure

M1 = 60


@dataclass(frozen=True, slots=True)
class FeedCounters:
    """Anomalies observed while merging the most recent fetch (see CandleStore.merge_closed)."""

    rejected_invalid: int = 0
    reordered: bool = False
    last_closed_restated: bool = False


@dataclass(frozen=True, slots=True)
class DataQualityReport:
    status: DataQualityStatus
    detail: str
    bar_count: int = 0
    last_closed_open: int | None = None
    missing_in_window: int = 0
    longest_gap_minutes: int = 0
    tick_age_s: float | None = None
    notes: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return self.status is DataQualityStatus.OK


def contiguity_stats(times: np.ndarray, window_minutes: int) -> tuple[int, int]:
    """(missing bars, longest run of missing bars) within the last `window_minutes` minutes."""
    if len(times) == 0:
        return window_minutes, window_minutes
    last = int(times[-1])
    start = last - (window_minutes - 1) * M1
    in_window = times[times >= start]
    missing = window_minutes - len(in_window)
    longest = 0
    if len(in_window) > 1:
        longest = int(np.max(np.diff(in_window)) // M1) - 1
    if len(in_window) and int(in_window[0]) > start:
        # History itself is shorter than the window: the uncovered head counts as missing.
        longest = max(longest, int((int(in_window[0]) - start) // M1))
    return max(0, missing), max(0, longest)


def assess_market_data(
    closed: CandleArrays,
    *,
    forming_open: int | None,
    tick_age_s: float | None,
    now_utc: datetime,
    cfg: FilterSettings,
    atr: np.ndarray | None = None,
    feed: FeedCounters | None = None,
) -> DataQualityReport:
    feed = feed or FeedCounters()
    n = len(closed)
    last_open = int(closed.time[-1]) if n else None

    def report(status: DataQualityStatus, detail: str, **kw: object) -> DataQualityReport:
        return DataQualityReport(
            status,
            detail,
            bar_count=n,
            last_closed_open=last_open,
            tick_age_s=tick_age_s,
            **kw,  # type: ignore[arg-type]
        )

    # 1/2: silent feed
    tick_silent = tick_age_s is None or tick_age_s > cfg.max_tick_age_seconds
    if tick_silent:
        if is_weekly_closure(now_utc):
            return report(
                DataQualityStatus.MARKET_CLOSED,
                "Market closed for the weekend (no fresh ticks).",
            )
        if tick_age_s is None:
            return report(DataQualityStatus.FEED_INTERRUPTED, "No tick received from MT5 yet.")
        return report(
            DataQualityStatus.FEED_INTERRUPTED,
            f"No new tick for {tick_age_s:.0f} s (limit {cfg.max_tick_age_seconds:.0f} s): "
            "the market may be closed (holiday) or the feed is interrupted.",
        )

    # 3: history
    if n < max(cfg.min_history_bars, cfg.min_contiguous_bars):
        return report(
            DataQualityStatus.INSUFFICIENT_HISTORY,
            f"Only {n} closed candles loaded; {cfg.min_history_bars} required.",
        )

    # 4: invalid data
    if feed.rejected_invalid:
        return report(
            DataQualityStatus.INVALID,
            f"{feed.rejected_invalid} invalid candle(s) were rejected in the last update.",
        )
    if feed.reordered:
        return report(DataQualityStatus.INVALID, "Candles arrived out of order.")
    if feed.last_closed_restated:
        return report(
            DataQualityStatus.INVALID,
            "The last closed candle was restated by the feed after it was read.",
        )
    k = cfg.recent_jump_bars
    if atr is not None and len(atr) == n and n > k + 1:
        prev_close = closed.close[-k - 1 : -1]
        opens = closed.open[-k:]
        ref_atr = atr[-k - 1 : -1]
        with np.errstate(invalid="ignore", divide="ignore"):
            jump = np.abs(opens - prev_close) / ref_atr
        if np.any(np.isfinite(jump) & (jump > cfg.max_abnormal_jump_atr)):
            return report(
                DataQualityStatus.INVALID,
                f"Abnormal price jump (> {cfg.max_abnormal_jump_atr:g} ATR) between recent candles.",
            )

    # 5: freshness of the closed series relative to the forming candle
    if forming_open is None:
        return report(DataQualityStatus.STALE, "The current (forming) candle is unavailable.")
    if last_open is None:  # defensive: unreachable once the history check above passed
        return report(DataQualityStatus.INSUFFICIENT_HISTORY, "No closed candles loaded.")
    expected_last = forming_open - M1
    if last_open > expected_last:
        return report(
            DataQualityStatus.INVALID, "A candle at or after the forming bar was marked closed."
        )
    if last_open < expected_last:
        lag = (expected_last - last_open) // M1
        return report(
            DataQualityStatus.STALE,
            f"No candle for the just-closed minute ({lag} minute(s) without ticks); "
            "no new information to analyse.",
        )

    # 6: contiguity
    window = cfg.min_contiguous_bars
    missing, longest = contiguity_stats(closed.time, window)
    notes: tuple[str, ...] = ()
    if longest > cfg.max_gap_minutes:
        return report(
            DataQualityStatus.GAP_DETECTED,
            f"Data gap of {longest} minute(s) within the last {window} minutes.",
            missing_in_window=missing,
            longest_gap_minutes=longest,
        )
    if missing / window > cfg.max_missing_fraction:
        return report(
            DataQualityStatus.GAP_DETECTED,
            f"{missing} of the last {window} minutes have no candle "
            f"(limit {cfg.max_missing_fraction:.0%}).",
            missing_in_window=missing,
            longest_gap_minutes=longest,
        )
    if missing:
        notes = (f"{missing} tick-less minute(s) in the last {window} (tolerated).",)
    return report(
        DataQualityStatus.OK,
        "Data complete and current.",
        missing_in_window=missing,
        longest_gap_minutes=longest,
        notes=notes,
    )
