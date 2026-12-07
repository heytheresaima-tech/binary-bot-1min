from __future__ import annotations

import threading

import numpy as np
import pytest

from binary_bot.core.models import Candle
from binary_bot.market.candles import (
    CandleArrays,
    CandleIssueKind,
    CandleStore,
    invalid_row_mask,
    sanitize,
    validate_candles,
)
from fixtures.synthetic import T0, random_walk


def mk(
    times: list[int],
    o: list[float] | None = None,
    h: list[float] | None = None,
    lo: list[float] | None = None,
    c: list[float] | None = None,
    v: list[float] | None = None,
) -> CandleArrays:
    n = len(times)
    o = o or [1.1] * n
    c = c or [1.1] * n
    h = h or [max(a, b) + 0.0001 for a, b in zip(o, c, strict=True)]
    lo = lo or [min(a, b) - 0.0001 for a, b in zip(o, c, strict=True)]
    return CandleArrays.from_columns(times, o, h, lo, c, v or [10.0] * n)


def test_arrays_are_read_only_and_length_checked() -> None:
    arr = mk([T0, T0 + 60])
    with pytest.raises(ValueError, match="read-only"):
        arr.close[0] = 5.0
    with pytest.raises(ValueError, match="length"):
        CandleArrays(arr.time, arr.open[:1], arr.high, arr.low, arr.close, arr.volume, arr.spread)


def test_from_records_reads_mt5_structured_array() -> None:
    dtype = [
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("tick_volume", "<u8"),
        ("spread", "<i4"),
        ("real_volume", "<u8"),
    ]
    rec = np.array(
        [(T0, 1.1, 1.2, 1.0, 1.15, 50, 7, 0), (T0 + 60, 1.15, 1.2, 1.1, 1.12, 60, 8, 0)],
        dtype=dtype,
    )
    arr = CandleArrays.from_records(rec)
    assert list(arr.time) == [T0, T0 + 60]
    assert arr.close[1] == pytest.approx(1.12)
    assert arr.volume[0] == 50.0 and arr.spread[1] == 8.0
    assert arr.last() == Candle(T0 + 60, 1.15, 1.2, 1.1, 1.12, 60.0, 8.0)


def test_slicing_and_tail() -> None:
    arr = random_walk(50)
    assert len(arr.tail(10)) == 10
    assert arr.tail(1000).time[0] == arr.time[0]
    assert arr.slice(5, 8).time[0] == arr.time[5]
    assert arr.candle_at(0).time == T0
    with pytest.raises(IndexError):
        CandleArrays.empty().last()


def test_validation_flags_every_kind_of_defect() -> None:
    times = [T0, T0 + 60, T0 + 60, T0 + 30, T0 + 180, T0 + 240, T0 + 300]
    o = [1.1, 1.1, 1.1, 1.1, float("nan"), 1.1, 1.1]
    h = [1.2, 1.2, 1.2, 1.2, 1.2, 1.0, 1.2]  # idx5: high below open
    lo = [1.0, 1.0, 1.0, 1.0, 1.0, 0.9, -1.0]  # idx6: negative price
    c = [1.15] * 7
    v = [10.0, 10.0, 10.0, 10.0, 10.0, 10.0, -5.0]
    issues = validate_candles(CandleArrays.from_columns(times, o, h, lo, c, v))
    kinds = {i.kind for i in issues}
    assert kinds == {
        CandleIssueKind.NON_FINITE,
        CandleIssueKind.NON_POSITIVE,
        CandleIssueKind.OHLC_INCONSISTENT,
        CandleIssueKind.DUPLICATE_TIME,
        CandleIssueKind.OUT_OF_ORDER,
        CandleIssueKind.NEGATIVE_VOLUME,
    }
    assert validate_candles(random_walk(300)) == []
    assert validate_candles(CandleArrays.empty()) == []


def test_sanitize_sorts_dedups_last_wins_and_drops_invalid() -> None:
    arr = mk(
        [T0 + 120, T0, T0 + 60, T0 + 60], c=[1.12, 1.10, 1.11, 1.115], o=[1.12, 1.10, 1.11, 1.115]
    )
    clean, invalid, dups, reordered = sanitize(arr)
    assert list(clean.time) == [T0, T0 + 60, T0 + 120]
    assert clean.close[1] == pytest.approx(1.115)  # the later duplicate wins
    assert (invalid, dups, reordered) == (0, 1, 1)
    bad = mk([T0, T0 + 60], h=[1.0, 1.2], lo=[1.2, 1.0], o=[1.1, 1.1], c=[1.1, 1.1])
    clean, invalid, _, _ = sanitize(bad)
    assert invalid == 1 and len(clean) == 1
    assert not invalid_row_mask(clean).any()


def test_store_appends_new_candles_and_reports_gaps() -> None:
    store = CandleStore(100)
    first = store.merge_closed(random_walk(10))
    assert first.appended == 10 and len(store) == 10
    nxt = random_walk(20, start=T0 + 600 + 5 * 60)  # 5 candles missing after the 10 stored
    res = store.merge_closed(nxt)
    assert res.appended == 20 and res.missing_before_first_append == 5
    assert not res.changed_history


def test_store_ignores_exact_duplicates_and_flags_restatements() -> None:
    store = CandleStore(100)
    base = random_walk(30)
    store.merge_closed(base)
    dup = store.merge_closed(base.slice(20, 30))
    assert dup.appended == 0 and dup.duplicates == 10 and dup.restated == 0
    restated = CandleArrays.from_columns(
        base.time[-1:],
        base.open[-1:],
        base.high[-1:] + 0.001,
        base.low[-1:],
        base.close[-1:] + 0.0005,
    )
    res = store.merge_closed(restated)
    assert res.restated == 1 and res.changed_history
    assert store.snapshot().close[-1] == pytest.approx(base.close[-1] + 0.0005)


def test_store_backfills_missing_candles_and_counts_them() -> None:
    store = CandleStore(100)
    base = random_walk(40)
    holes = CandleArrays(
        *(
            np.delete(a, [10, 11, 12])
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
    store.merge_closed(holes)
    assert len(store) == 37
    res = store.merge_closed(base)
    assert res.backfilled == 3 and res.changed_history
    assert len(store) == 40
    assert np.all(np.diff(store.snapshot().time) == 60)


def test_store_trims_to_capacity_and_snapshots_are_independent() -> None:
    store = CandleStore(50)
    store.merge_closed(random_walk(80))
    snap = store.snapshot()
    assert len(store) == 50 and snap.time[0] == T0 + 30 * 60
    store.merge_closed(random_walk(5, start=T0 + 80 * 60))
    assert len(snap) == 50  # earlier snapshot is unaffected
    assert store.last_time == T0 + 84 * 60
    store.clear()
    assert store.last_time is None


def test_store_rejects_invalid_incoming_rows() -> None:
    store = CandleStore(50)
    bad = mk([T0, T0 + 60], h=[1.0, 1.2], lo=[1.2, 1.0], o=[1.1, 1.1], c=[1.1, 1.1])
    res = store.merge_closed(bad)
    assert res.rejected_invalid == 1 and len(store) == 1
    assert store.merge_closed(CandleArrays.empty()).appended == 0


def test_store_is_thread_safe() -> None:
    store = CandleStore(5000)
    base = random_walk(1200)
    errors: list[BaseException] = []

    def feed(lo: int, hi: int) -> None:
        try:
            for i in range(lo, hi, 10):
                store.merge_closed(base.slice(i, i + 10))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=feed, args=(k * 300, (k + 1) * 300)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    snap = store.snapshot()
    assert len(snap) == 1200 and np.all(np.diff(snap.time) == 60)


def test_capacity_validation() -> None:
    with pytest.raises(ValueError):
        CandleStore(5)
