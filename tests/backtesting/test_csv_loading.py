"""The streaming CSV loader: same results as before on every layout, a fraction of the memory.

Audit findings covered here: F6 (memory), F19 (an unreadable volume or spread cell used to make the
whole file fail with an unrelated error) and the encodings real exports use (UTF-16 with a byte-order
mark). The spread and fingerprint helpers that the report relies on (F4, F5) are pinned as well.
"""

from __future__ import annotations

import codecs
import hashlib
import math
import tracemalloc
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from binary_bot.backtesting.data import (
    SPREAD_COVERAGE_OK,
    BacktestDataError,
    LoadedCandles,
    _TimeParser,
    apply_assumed_spread,
    candles_digest,
    describe_data,
    file_digest,
    load_candles_csv,
    save_candles_csv,
    spread_note,
    summarize,
)
from binary_bot.backtesting.types import DataSummary
from binary_bot.market.candles import CandleArrays
from fixtures.backtest_data import ar1_series

SERIES = ar1_series(300, 0.1, seed=3)
COLUMNS = ("time", "open", "high", "low", "close", "volume", "spread")


def moment(i: int) -> datetime:
    return datetime.fromtimestamp(int(SERIES.time[i]), UTC)


def prices(i: int) -> tuple[str, str, str, str]:
    return (
        f"{SERIES.open[i]:.5f}",
        f"{SERIES.high[i]:.5f}",
        f"{SERIES.low[i]:.5f}",
        f"{SERIES.close[i]:.5f}",
    )


def volume(i: int) -> int:
    return int(SERIES.volume[i])


def spread(i: int) -> int:
    return int(SERIES.spread[i])


# One writer per supported layout. Each returns the text of a file holding exactly SERIES.
def generic_epoch() -> str:
    lines = ["time,open,high,low,close,tick_volume,spread"]
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        lines.append(f"{int(SERIES.time[i])},{o},{h},{lo},{c},{volume(i)},{spread(i)}")
    return "\n".join(lines) + "\n"


def mt5_export() -> str:
    lines = ["<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>"]
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        m = moment(i)
        lines.append(
            f"{m:%Y.%m.%d}\t{m:%H:%M:%S}\t{o}\t{h}\t{lo}\t{c}\t{volume(i)}\t0\t{spread(i)}"
        )
    return "\n".join(lines) + "\n"


def histdata() -> str:  # header-less, no spread column
    lines = []
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        lines.append(f"{moment(i):%Y%m%d %H%M%S};{o};{h};{lo};{c};{volume(i)}")
    return "\n".join(lines) + "\n"


def iso_semicolon() -> str:
    lines = ["datetime;open;high;low;close;volume;spread"]
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        lines.append(f"{moment(i):%Y-%m-%dT%H:%M:%S};{o};{h};{lo};{c};{volume(i)};{spread(i)}")
    return "\n".join(lines) + "\n"


def european_dmy() -> str:
    lines = ["time,open,high,low,close,volume,spread"]
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        lines.append(f"{moment(i):%d.%m.%Y %H:%M:%S},{o},{h},{lo},{c},{volume(i)},{spread(i)}")
    return "\n".join(lines) + "\n"


def us_mdy() -> str:
    lines = ["time,open,high,low,close,volume,spread"]
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        lines.append(f"{moment(i):%m/%d/%Y %H:%M},{o},{h},{lo},{c},{volume(i)},{spread(i)}")
    return "\n".join(lines) + "\n"


def epoch_milliseconds() -> str:
    lines = ["time,open,high,low,close,volume,spread"]
    for i in range(len(SERIES)):
        o, h, lo, c = prices(i)
        lines.append(f"{int(SERIES.time[i]) * 1000},{o},{h},{lo},{c},{volume(i)},{spread(i)}")
    return "\n".join(lines) + "\n"


LAYOUTS: dict[str, Callable[[], str]] = {
    "generic_epoch": generic_epoch,
    "mt5_export": mt5_export,
    "histdata": histdata,
    "iso_semicolon": iso_semicolon,
    "european_dmy": european_dmy,
    "us_mdy": us_mdy,
    "epoch_milliseconds": epoch_milliseconds,
}


def assert_same_candles(loaded: CandleArrays, *, spread_known: bool = True) -> None:
    for name in COLUMNS:
        if name == "spread" and not spread_known:
            assert not loaded.spread.any()
            continue
        got, want = getattr(loaded, name), getattr(SERIES, name)
        assert np.allclose(got, want, rtol=0, atol=1e-9), name


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_every_layout_loads_the_series_exactly(layout: str, tmp_path: Path) -> None:
    path = tmp_path / f"{layout}.csv"
    path.write_text(LAYOUTS[layout](), encoding="utf-8", newline="")
    loaded = load_candles_csv(path)
    assert len(loaded.candles) == len(SERIES) and loaded.warnings == ()
    assert_same_candles(loaded.candles, spread_known=layout != "histdata")


@pytest.mark.parametrize(
    ("label", "encode"),
    [
        ("utf-8", lambda t: t.encode("utf-8")),
        ("utf-8 with BOM", lambda t: codecs.BOM_UTF8 + t.encode("utf-8")),
        ("utf-16 little endian with BOM", lambda t: codecs.BOM_UTF16_LE + t.encode("utf-16-le")),
        ("utf-16 big endian with BOM", lambda t: codecs.BOM_UTF16_BE + t.encode("utf-16-be")),
    ],
)
def test_utf8_and_utf16_files_load_identically(
    label: str, encode: Callable[[str], bytes], tmp_path: Path
) -> None:
    path = tmp_path / "mt5.csv"
    path.write_bytes(encode(mt5_export()))
    loaded = load_candles_csv(path)
    assert len(loaded.candles) == len(SERIES), label
    assert_same_candles(loaded.candles)
    assert loaded.summary.source == "mt5.csv"


@pytest.mark.parametrize("ending", ["\r\n", "\r"])
def test_windows_and_old_mac_line_endings_load_identically(ending: str, tmp_path: Path) -> None:
    path = tmp_path / "e.csv"
    path.write_bytes(generic_epoch().replace("\n", ending).encode("utf-8"))
    assert_same_candles(load_candles_csv(path).candles)


def test_a_broken_encoding_is_a_clear_error_even_after_many_good_rows(tmp_path: Path) -> None:
    good = generic_epoch().encode("utf-8")
    path = tmp_path / "late.csv"
    # far beyond the first read buffer: the failure only shows up while streaming
    path.write_bytes(good * 1 + b"1800999999,1.1,1.2,1.0,\xff\xfe,1,1\n")
    with pytest.raises(BacktestDataError, match=r"not valid UTF-8 or UTF-16 text"):
        load_candles_csv(path)
    odd = tmp_path / "odd.csv"
    odd.write_bytes(codecs.BOM_UTF16_LE + b"t\x00i\x00m")  # a half character at the end
    with pytest.raises(BacktestDataError, match="UTF-16"):
        load_candles_csv(odd)


def test_an_unreadable_csv_structure_is_a_data_error_not_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "huge_field.csv"
    path.write_text(
        "time,open,high,low,close\n1800000000," + "9" * 300_000 + ",2,0.5,1.5\n", encoding="utf-8"
    )
    with pytest.raises(BacktestDataError, match="not a readable CSV file"):
        load_candles_csv(path)


# ------------------------------------------------------------------------------------ F19


@pytest.mark.parametrize(
    ("bad_row", "what"),
    [
        ("1800000120,1.1,1.2,1.0,1.15,,8", "empty volume"),
        ("1800000120,1.1,1.2,1.0,1.15,n/a,8", "text in volume"),
        ("1800000120,1.1,1.2,1.0,1.15,41,", "empty spread"),
        ("1800000120,1.1,1.2,1.0,1.15,41,wide", "text in spread"),
        ("1800000120,1.1,1.2,1.0,1.15", "row too short for volume and spread"),
    ],
)
def test_an_unreadable_volume_or_spread_cell_keeps_the_row_with_zero_and_says_so(
    bad_row: str, what: str, tmp_path: Path
) -> None:
    lines = ["time,open,high,low,close,tick_volume,spread"]
    for k in range(5):
        lines.append(f"{1800000000 + 60 * k},1.1,1.2,1.0,1.15,{40 + k},8")
    lines[3] = bad_row
    path = tmp_path / "soft.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    loaded = load_candles_csv(path)
    c = loaded.candles
    assert len(c) == 5, what  # the OHLC data of that bar is intact, so the bar is kept
    assert c.time.tolist() == [1800000000 + 60 * k for k in range(5)]
    assert loaded.warnings == (
        "1 row(s) had an unreadable volume or spread; the value was set to 0 "
        "(a spread of 0 means unknown)",
    )
    # only the unreadable cell became 0; the neighbours are untouched
    assert c.volume[0] == 40 and c.volume[4] == 44 and c.spread[0] == 8 and c.spread[4] == 8


def test_unreadable_prices_or_times_still_drop_the_row(tmp_path: Path) -> None:
    path = tmp_path / "hard.csv"
    path.write_text(
        "time,open,high,low,close,tick_volume,spread\n"
        "1800000000,1.1,1.2,1.0,1.15,40,8\n"
        "1800000060,x,1.2,1.0,1.15,40,8\n"  # unreadable price
        "later,1.1,1.2,1.0,1.15,40,8\n"  # unreadable time
        "1800000180,1.1,1.2,1.0,1.15,40,8\n",
        encoding="utf-8",
    )
    loaded = load_candles_csv(path)
    assert loaded.candles.time.tolist() == [1800000000, 1800000180]
    assert loaded.warnings == ("2 unreadable row(s) skipped",)


# --------------------------------------------------------------------- structure and limits


def test_leading_blank_lines_do_not_hide_a_tab_separated_header(tmp_path: Path) -> None:
    path = tmp_path / "blank_first.csv"
    path.write_text("\n\n" + mt5_export(), encoding="utf-8")
    assert_same_candles(load_candles_csv(path).candles)


def test_blank_lines_and_rows_of_empty_cells_between_data_are_ignored(tmp_path: Path) -> None:
    lines = generic_epoch().splitlines()
    noisy = [*lines[:5], "", "   ", ",,,,,,", *lines[5:]]
    path = tmp_path / "noisy.csv"
    path.write_text("\n".join(noisy) + "\n", encoding="utf-8")
    loaded = load_candles_csv(path)
    assert len(loaded.candles) == len(SERIES) and loaded.warnings == ()


def test_max_rows_counts_data_rows_not_blank_lines_and_a_headerless_first_row_is_data(
    tmp_path: Path,
) -> None:
    lines = generic_epoch().splitlines()
    path = tmp_path / "limit.csv"
    path.write_text("\n".join([lines[0], "", lines[1], "", lines[2], lines[3], lines[4]]) + "\n")
    assert load_candles_csv(path, max_rows=3).candles.time.tolist() == (SERIES.time[:3].tolist())
    headerless = tmp_path / "h.csv"
    headerless.write_text(histdata(), encoding="utf-8")
    assert len(load_candles_csv(headerless, max_rows=4).candles) == 4
    assert len(load_candles_csv(headerless, max_rows=1000).candles) == len(SERIES)


def test_a_file_of_only_blank_lines_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "blank.csv"
    path.write_text("\n  \n\t\n", encoding="utf-8")
    with pytest.raises(BacktestDataError, match=r"blank\.csv is empty"):
        load_candles_csv(path)


def test_the_header_error_names_the_header_the_file_has(tmp_path: Path) -> None:
    path = tmp_path / "h.csv"
    path.write_text("x,y,z\n1,2,3\n", encoding="utf-8")
    with pytest.raises(BacktestDataError) as err:
        load_candles_csv(path)
    assert str(err.value) == (
        "h.csv: cannot find columns ['open', 'high', 'low', 'close'] in header ['x', 'y', 'z']"
    )


def test_a_numeric_looking_last_header_name_does_not_turn_the_header_into_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "numbered.csv"
    path.write_text(
        "time,open,high,low,close,60\n1800000000,1.1,1.2,1.0,1.15,7\n1800000060,1.1,1.2,1.0,1.15,7\n",
        encoding="utf-8",
    )
    loaded = load_candles_csv(path)
    assert loaded.candles.time.tolist() == [1800000000, 1800000060]
    assert loaded.warnings == ()  # the header was read as a header, not skipped as a bad row


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("5\n6\n", "cannot find columns"),  # one column: a header as far as anyone can tell
        ("1,2\n3,4\n", "no usable rows (2 unreadable)"),  # two numbers: data, but not candles
    ],
)
def test_files_with_one_or_two_columns_fail_with_a_data_error(
    text: str, message: str, tmp_path: Path
) -> None:
    path = tmp_path / "narrow.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(BacktestDataError, match=message.replace("(", r"\(").replace(")", r"\)")):
        load_candles_csv(path)


# ------------------------------------------------------------------------------ memory (F6)


def test_loading_needs_a_fraction_of_the_memory_the_list_based_reader_needed(
    tmp_path: Path,
) -> None:
    rows = 30_000
    path = tmp_path / "big.csv"
    save_candles_csv(path, ar1_series(rows, 0.0, seed=3))
    tracemalloc.start()
    try:
        loaded = load_candles_csv(path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(loaded.candles) == rows
    # measured: about 200 bytes per row; the previous reader needed about 900
    assert peak / rows < 450, f"{peak / rows:.0f} bytes per row"


# --------------------------------------------------------------------------- time parsing


@pytest.mark.parametrize("layout", ["mt5_export", "iso_semicolon", "european_dmy", "us_mdy"])
def test_a_warmed_time_parser_agrees_with_a_fresh_one_for_every_layout(layout: str) -> None:
    stamps = {
        "mt5_export": "2024.01.02 03:04:05",
        "iso_semicolon": "2024-01-02T03:04:05",
        "european_dmy": "02.01.2024 03:04:05",
        "us_mdy": "01/02/2024 03:04:05",
    }
    wanted = int(datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC).timestamp())
    warmed = _TimeParser()
    for other in stamps.values():  # remember a different layout first
        assert warmed(other) == wanted
    assert warmed(stamps[layout]) == wanted == _TimeParser()(stamps[layout])


def test_time_parser_edge_cases() -> None:
    parse = _TimeParser()
    assert parse("1800000000") == 1800000000 and parse("1800000000.0") == 1800000000
    assert parse("1800000000123") == 1800000000  # milliseconds
    assert parse("946684800000") == 946684800  # milliseconds in the year 2000, still below 1e12
    assert parse("2024-01-02 03:04") == parse("2024-01-02 03:04:00")
    assert parse("2024-01-02T03:04:05+00:00") == parse("2024-01-02 03:04:05")
    assert parse("2024-01-02T05:04:05+02:00") == parse("2024-01-02 03:04:05")
    # an ISO time without a zone is read as UTC, fractions of a second are dropped
    assert parse("2024-01-02T03:04:05.250") == parse("2024-01-02 03:04:05")
    for bad in ("", "   ", "20240102", "yesterday", "2024.13.45 00:00:00"):
        with pytest.raises(ValueError):
            parse(bad)
    # a remembered layout that stops matching must not poison later rows
    assert parse("2024.01.02 03:04:05") == parse("2024-01-02 03:04:05")
    assert parse("2024-01-02 03:04:05") == parse("2024.01.02 03:04:05")


# ----------------------------------------------------------------------------- fingerprints


def test_file_and_candle_fingerprints(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_bytes(b"time,open,high,low,close\r\n1800000000,1,2,0.5,1.5\r\n")
    digest, size = file_digest(path)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest() and size == path.stat().st_size
    assert file_digest(path, chunk_bytes=7) == (digest, size)  # chunking does not matter
    loaded = load_candles_csv(path)
    assert loaded.summary.file_sha256 == digest and loaded.summary.file_bytes == size


def test_candle_fingerprint_follows_the_values_not_the_file_layout(tmp_path: Path) -> None:
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text(generic_epoch(), encoding="utf-8")
    b.write_text(mt5_export(), encoding="utf-8")
    first, second = load_candles_csv(a), load_candles_csv(b)
    assert first.summary.file_sha256 != second.summary.file_sha256  # different files
    assert candles_digest(first.candles) == candles_digest(second.candles)  # same candles


@pytest.mark.parametrize("column", COLUMNS)
def test_changing_a_single_value_in_any_column_changes_the_candle_fingerprint(
    column: str,
) -> None:
    base = candles_digest(SERIES)
    assert candles_digest(SERIES.slice(0, None)) == base
    cols = {name: np.array(getattr(SERIES, name)) for name in COLUMNS}
    cols[column][137] += 1 if column == "time" else 1e-9  # below float32 resolution
    changed = CandleArrays.from_columns(*(cols[name] for name in COLUMNS))
    assert candles_digest(changed) != base
    assert candles_digest(SERIES.slice(0, len(SERIES) - 1)) != base  # length matters too


def test_times_are_fingerprinted_as_64_bit_numbers() -> None:
    near = CandleArrays.from_columns([0, 60], [1, 2], [3, 4], [0.5, 0.6], [1, 2])
    far = CandleArrays.from_columns([2**32, 2**32 + 60], [1, 2], [3, 4], [0.5, 0.6], [1, 2])
    assert candles_digest(near) != candles_digest(
        far
    )  # would be equal if times were cut to 32 bits


def test_the_same_numbers_in_different_columns_do_not_collide() -> None:
    a = CandleArrays.from_columns([0, 60], [1, 2], [3, 4], [0.5, 0.6], [1, 2], [5, 6], [7, 8])
    b = CandleArrays.from_columns([0, 60], [3, 4], [1, 2], [0.5, 0.6], [1, 2], [5, 6], [7, 8])
    assert candles_digest(a) != candles_digest(b)


# ---------------------------------------------------------------------------------- spread


def candles_with_spread(values: list[float]) -> CandleArrays:
    n = len(values)
    return CandleArrays.from_columns(
        [60 * i for i in range(n)],
        [1.1] * n,
        [1.2] * n,
        [1.0] * n,
        [1.1] * n,
        [10] * n,
        values,
    )


def test_bars_with_a_recorded_spread_are_counted() -> None:
    c = candles_with_spread([0, 5, -1, math.nan, math.inf, 12, 0.5])
    # recorded = finite and above zero: 5, 12, 0.5 (inf is not a measurement, nan neither)
    assert summarize(c).bars_with_spread == 3
    assert summarize(candles_with_spread([0, 0, 0])).bars_with_spread == 0
    assert summarize(CandleArrays.empty()).bars_with_spread == 0


def summary_for(bars: int, with_spread: int) -> DataSummary:
    return DataSummary(bars, 0, 60 * bars, 0.1, 0, 0, 0, 0, 0, 1e-5, "x", with_spread)


def test_spread_note_is_silent_when_the_column_is_complete_enough() -> None:
    assert SPREAD_COVERAGE_OK == 0.95
    assert spread_note(summary_for(100, 100), None) is None
    assert spread_note(summary_for(100, 95), None) is None  # exactly at the limit still counts
    assert spread_note(summary_for(100, 95), 12.0) is None
    assert spread_note(summary_for(0, 0), None) is None


def test_spread_note_tells_the_reader_what_the_run_does_not_describe() -> None:
    none = spread_note(summary_for(100, 0), None)
    assert none is not None
    assert none.startswith("the data carries no spread (every value is 0 or missing), so the live")
    assert "looser filter than the application uses" in none and "--assumed-spread-points" in none
    one = spread_note(summary_for(100, 1), None)
    assert one is not None and one.startswith("only 1% of the bars carry a spread, so")
    partial = spread_note(summary_for(100, 94), None)
    assert partial is not None and partial.startswith("only 94% of the bars carry a spread, so")
    assumed = spread_note(summary_for(100, 0), 12.0)
    assert assumed == (
        "the data carries no spread (every value is 0 or missing); the spread filter uses an assumed "
        "12 points on every bar without one (an assumption, not a measurement)"
    )
    assumed_partial = spread_note(summary_for(200, 50), 7.5)
    assert assumed_partial is not None and assumed_partial.startswith("only 25% of the bars carry")
    assert "an assumed 7.5 points" in assumed_partial


def test_an_assumed_spread_fills_only_the_bars_without_one() -> None:
    c = candles_with_spread([0, 5, -1, math.nan, 12, 0])
    filled, count = apply_assumed_spread(c, 9.0)
    assert count == 4 and filled.spread.tolist() == [9, 5, 9, 9, 12, 9]
    assert c.spread[0] == 0  # the input is untouched
    for name in ("time", "open", "high", "low", "close", "volume"):
        assert np.array_equal(getattr(filled, name), getattr(c, name)), name
    assert not filled.spread.flags.writeable


def test_no_assumption_or_nothing_to_fill_returns_the_same_candles() -> None:
    c = candles_with_spread([0, 5])
    assert apply_assumed_spread(c, None) == (c, 0)
    complete = candles_with_spread([3, 4, 5])
    same, count = apply_assumed_spread(complete, 9.0)
    assert same is complete and count == 0
    empty = CandleArrays.empty()
    assert apply_assumed_spread(empty, 9.0) == (empty, 0)


def test_the_time_parser_tries_the_remembered_layout_first(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    original = _TimeParser._with_layout

    def counting(text: str, layout: str) -> int:
        calls.append(layout)
        return original(text, layout)

    monkeypatch.setattr(_TimeParser, "_with_layout", staticmethod(counting))
    parse = _TimeParser()
    parse("2024-01-02 03:04:05")  # unknown layout: several attempts, then it is remembered
    assert len(calls) > 1
    calls.clear()
    for minute in range(10):
        parse(f"2024-01-02 03:{minute:02d}:05")
    assert len(calls) == 10  # exactly one attempt per row


# ------------------------------------------------------------------ what --check-data shows

T0 = 1_800_000_000  # 2027-01-15 08:00:00 UTC


def dirty_file(tmp_path: Path) -> Path:
    rows = ["time,open,high,low,close,tick_volume,spread"]
    # a gap of two days between minute 5 and minute 2030, like a weekend
    for minute, spread in [
        (5, 8),
        (0, 8),
        (1, 8),
        (2, 8),
        (3, 8),
        (4, 8),
        (2030, 0),
        (2031, 0),
        (2031, 0),
        (2032, 0),
    ]:
        rows.append(f"{T0 + 60 * minute},1.1,1.2,1.0,1.15,40,{spread}")
    rows.append(f"{T0 + 60 * 2033},1.1,1.0,1.2,1.15,40,0")  # high below low: invalid
    path = tmp_path / "dirty.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_describe_data_lists_what_a_run_would_be_given(tmp_path: Path) -> None:
    path = dirty_file(tmp_path)
    loaded = load_candles_csv(path)
    lines = describe_data("GBPUSD", loaded)
    digest, size = file_digest(path)
    assert lines[:6] == [
        "GBPUSD - dirty.csv",
        "  bars kept     9 (removed: 1 invalid, 1 duplicate; the rows were re-sorted into time order)",
        "  period        2027-01-15 08:00 .. 2027-01-16 17:52  "
        "(as written in the file, read as UTC: no time-zone conversion is applied)",
        "  span          1.41 days; gaps over 3 minutes: 1 (longest 2,024 min)",
        "  price step    0.01",  # inferred from the two decimals these prices use
        "  spread        recorded on 6 of 9 bars (66.7%)",
    ]
    assert lines[6].startswith(
        "  SPREAD        only 67% of the bars carry a spread, so the live spread filter"
    )
    assert lines[7] == f"  file          SHA-256 {digest} ({size:,} bytes)"
    assert lines[8:] == [f"  warning       {w}" for w in loaded.warnings]
    assert len(loaded.warnings) == 3 and any("invalid OHLC removed" in line for line in lines[8:])


def test_describe_data_is_quiet_about_what_is_in_order(tmp_path: Path) -> None:
    path = tmp_path / "clean.csv"
    save_candles_csv(path, ar1_series(120, 0.0, seed=2))
    lines = describe_data("EURUSD", load_candles_csv(path), 12.0)
    assert lines[1] == "  bars kept     120 (removed: 0 invalid, 0 duplicate)"
    assert lines[5] == "  spread        recorded on 120 of 120 bars (100.0%)"
    assert not any(line.startswith(("  SPREAD", "  warning")) for line in lines)
    assert lines[-1].startswith("  file          SHA-256 ")
    assert len(lines) == 7


def test_describe_data_handles_whole_number_prices_and_an_empty_set(tmp_path: Path) -> None:
    path = tmp_path / "ints.csv"
    rows = ["time,open,high,low,close"] + [f"{T0 + 60 * k},100,102,99,101" for k in range(5)]
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert "  price step    1" in describe_data("US30", load_candles_csv(path))
    nothing = LoadedCandles(
        CandleArrays.empty(), summarize(CandleArrays.empty(), source="e.csv"), ()
    )
    assert describe_data("X", nothing) == [
        "X - e.csv",
        "  bars kept     0 (removed: 0 invalid, 0 duplicate)",
        "  period        - .. -  (as written in the file, read as UTC: no time-zone conversion is applied)",
        "  span          0.00 days; gaps over 3 minutes: 0 (longest 0 min)",
        "  price step    1e-05",
        "  spread        recorded on 0 of 0 bars (0.0%)",
    ]
