from __future__ import annotations

from datetime import UTC, datetime

import numpy as np

from binary_bot.configuration.settings import FilterSettings
from binary_bot.core.enums import DataQualityStatus as Q
from binary_bot.market.candles import CandleArrays
from binary_bot.market.data_quality import FeedCounters, assess_market_data, contiguity_stats
from binary_bot.market.sessions import is_weekly_closure, next_weekly_open
from fixtures.synthetic import T0, random_walk, with_gap

CFG = FilterSettings()
WEEKDAY = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)  # a Tuesday


def assess(
    closed: CandleArrays,
    *,
    forming_delta: int = 60,
    tick_age: float | None = 1.0,
    now: datetime = WEEKDAY,
    **kw,
):  # type: ignore[no-untyped-def]
    forming = int(closed.time[-1]) + forming_delta if len(closed) else T0
    return assess_market_data(
        closed, forming_open=forming, tick_age_s=tick_age, now_utc=now, cfg=CFG, **kw
    )


def test_clean_complete_data_is_ok() -> None:
    rep = assess(random_walk(700))
    assert rep.status is Q.OK and rep.usable and rep.missing_in_window == 0 and rep.bar_count == 700


def test_insufficient_history() -> None:
    rep = assess(random_walk(300))
    assert rep.status is Q.INSUFFICIENT_HISTORY and "600" in rep.detail and not rep.usable


def test_stale_ticks_on_a_weekday_are_a_feed_interruption() -> None:
    rep = assess(random_walk(700), tick_age=95.0)
    assert rep.status is Q.FEED_INTERRUPTED and "95" in rep.detail
    assert assess(random_walk(700), tick_age=None).status is Q.FEED_INTERRUPTED


def test_weekend_silence_is_market_closed_not_an_error() -> None:
    saturday = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    rep = assess(random_walk(700), tick_age=5000.0, now=saturday)
    assert rep.status is Q.MARKET_CLOSED
    # live ticks during the (superset) closure window are never hidden
    assert assess(random_walk(700), tick_age=1.0, now=saturday).status is Q.OK


def test_missing_just_closed_minute_is_stale() -> None:
    rep = assess(
        random_walk(700), forming_delta=120
    )  # forming bar is 2 minutes ahead: 1 minute had no ticks
    assert rep.status is Q.STALE and "1 minute" in rep.detail


def test_forming_candle_unavailable_is_stale_and_overlap_is_invalid() -> None:
    closed = random_walk(700)
    rep = assess_market_data(closed, forming_open=None, tick_age_s=1.0, now_utc=WEEKDAY, cfg=CFG)
    assert rep.status is Q.STALE
    assert (
        assess(closed, forming_delta=0).status is Q.INVALID
    )  # last "closed" bar IS the forming bar


def test_long_gap_in_window_is_detected_but_old_gaps_are_ignored() -> None:
    base = random_walk(800)
    recent_gap = with_gap(base, 700, 10)
    rep = assess(recent_gap)
    assert rep.status is Q.GAP_DETECTED and rep.longest_gap_minutes == 10
    old_gap = with_gap(base, 100, 30)  # far outside the 120-bar window
    assert assess(old_gap).status is Q.OK


def test_isolated_tickless_minutes_are_tolerated_but_noted() -> None:
    base = random_walk(800)
    keep = np.ones(len(base), dtype=bool)
    keep[[700, 730, 760]] = False
    sparse = CandleArrays(
        *(
            a[keep]
            for a in (
                base.time,
                base.open,
                base.high,
                base.low,
                base.close,
                base.volume,
                base.spread,
            )
        )
    )
    rep = assess(sparse)
    assert rep.status is Q.OK and rep.missing_in_window == 3 and rep.notes


def test_too_many_scattered_missing_minutes_is_a_gap() -> None:
    base = random_walk(800)
    keep = np.ones(len(base), dtype=bool)
    keep[np.arange(690, 780, 15)] = False  # 6 isolated holes in the window = 5 % > 3 %
    sparse = CandleArrays(
        *(
            a[keep]
            for a in (
                base.time,
                base.open,
                base.high,
                base.low,
                base.close,
                base.volume,
                base.spread,
            )
        )
    )
    rep = assess(sparse)
    assert rep.status is Q.GAP_DETECTED and "limit" in rep.detail


def test_feed_anomalies_make_data_invalid() -> None:
    closed = random_walk(700)
    assert assess(closed, feed=FeedCounters(rejected_invalid=2)).status is Q.INVALID
    assert assess(closed, feed=FeedCounters(reordered=True)).status is Q.INVALID
    assert assess(closed, feed=FeedCounters(last_closed_restated=True)).status is Q.INVALID


def test_abnormal_jump_in_recent_bars_is_invalid() -> None:
    closed = random_walk(700)
    o = np.array(closed.open)
    h = np.array(closed.high)
    o[-2] += 0.05
    h[-2] = max(h[-2], o[-2] + 1e-5)
    jumped = CandleArrays.from_columns(
        closed.time, o, h, closed.low, closed.close, closed.volume, closed.spread
    )
    atr = np.full(len(closed), 6e-5)
    assert assess(jumped, atr=atr).status is Q.INVALID
    assert assess(closed, atr=atr).status is Q.OK
    assert (
        assess(jumped, atr=np.full(len(closed), np.nan)).status is Q.OK
    )  # unknown ATR: no false alarm


def test_contiguity_stats() -> None:
    times = np.array(
        [T0 + 60 * i for i in range(10)] + [T0 + 60 * i for i in range(15, 30)], dtype=np.int64
    )
    assert contiguity_stats(times, 30) == (5, 5)
    assert contiguity_stats(times[:10], 30) == (
        20,
        20,
    )  # history shorter than the window counts as missing
    assert contiguity_stats(np.empty(0, dtype=np.int64), 30) == (30, 30)


def test_weekly_closure_window_and_next_open() -> None:
    assert is_weekly_closure(datetime(2026, 12, 11, 21, 30, tzinfo=UTC))  # Friday evening
    assert is_weekly_closure(datetime(2026, 12, 12, 3, 0, tzinfo=UTC))  # Saturday
    assert is_weekly_closure(datetime(2026, 12, 13, 21, 59, tzinfo=UTC))  # Sunday before the open
    assert not is_weekly_closure(datetime(2026, 12, 13, 22, 0, tzinfo=UTC))
    assert not is_weekly_closure(datetime(2026, 12, 11, 20, 59, tzinfo=UTC))
    assert not is_weekly_closure(WEEKDAY)
    assert next_weekly_open(datetime(2026, 12, 12, 12, 0, tzinfo=UTC)) == datetime(
        2026, 12, 13, 22, 0, tzinfo=UTC
    )
    assert next_weekly_open(datetime(2026, 12, 13, 23, 0, tzinfo=UTC)) == datetime(
        2026, 12, 20, 22, 0, tzinfo=UTC
    )
    import pytest

    with pytest.raises(ValueError):
        is_weekly_closure(datetime(2026, 12, 8, 10, 0))
    with pytest.raises(ValueError):
        next_weekly_open(datetime(2026, 12, 8, 10, 0))
