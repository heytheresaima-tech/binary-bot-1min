from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from binary_bot.backtesting.data import (
    BacktestDataError,
    download_mt5_history,
    infer_point,
    load_candles_csv,
    save_candles_csv,
    summarize,
)
from binary_bot.market.candles import CandleArrays
from fixtures.backtest_data import ar1_series
from fixtures.fake_mt5 import FakeMt5Api
from fixtures.synthetic import with_gap


def write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_generic_header_with_epoch_seconds(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "a.csv",
        "time,open,high,low,close,tick_volume,spread\n"
        "1800000000,1.10000,1.10010,1.09990,1.10005,40,8\n"
        "1800000060,1.10005,1.10020,1.10000,1.10015,35,9\n",
    )
    loaded = load_candles_csv(f)
    c = loaded.candles
    assert len(c) == 2 and loaded.warnings == ()
    assert c.time.tolist() == [1800000000, 1800000060]
    assert c.close[1] == pytest.approx(1.10015) and c.volume[0] == 40 and c.spread[1] == 9
    assert loaded.summary.bars == 2 and loaded.summary.source == "a.csv"


def test_mt5_export_with_separate_date_and_time_columns(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "mt5.csv",
        "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\t<VOL>\t<SPREAD>\n"
        "2024.01.02\t00:00:00\t1.10412\t1.10420\t1.10405\t1.10415\t52\t0\t8\n"
        "2024.01.02\t00:01:00\t1.10415\t1.10430\t1.10410\t1.10425\t47\t0\t7\n",
    )
    c = load_candles_csv(f).candles
    assert len(c) == 2 and int(c.time[1] - c.time[0]) == 60
    assert int(c.time[0]) == 1704153600  # 2024-01-02 00:00:00 read as epoch (no zone shift)
    assert c.volume[0] == 52 and c.spread[0] == 8


def test_histdata_semicolon_format_without_header(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "h.csv",
        "20240102 000000;1.104120;1.104200;1.104050;1.104150;0\n"
        "20240102 000100;1.104150;1.104300;1.104100;1.104250;0\n",
    )
    c = load_candles_csv(f).candles
    assert len(c) == 2 and int(c.time[1] - c.time[0]) == 60
    assert c.open[0] == pytest.approx(1.10412) and c.close[1] == pytest.approx(1.10425)


def test_iso_timestamps_and_millisecond_epochs(tmp_path: Path) -> None:
    iso = write(
        tmp_path,
        "iso.csv",
        "datetime,open,high,low,close\n2024-01-02T00:00:00,1,2,0.5,1.5\n2024-01-02 00:01:00,1.5,2,1,1.8\n",
    )
    assert int(np.diff(load_candles_csv(iso).candles.time)[0]) == 60
    ms = write(
        tmp_path,
        "ms.csv",
        "time,open,high,low,close\n1800000000000,1,2,0.5,1.5\n1800000060000,1.5,2,1,1.8\n",
    )
    assert load_candles_csv(ms).candles.time.tolist() == [1800000000, 1800000060]


def test_dirty_rows_are_repaired_or_dropped_and_reported(tmp_path: Path) -> None:
    f = write(
        tmp_path,
        "dirty.csv",
        "time,open,high,low,close\n"
        "1800000120,1.1,1.2,1.0,1.15\n"  # out of order (sorted)
        "1800000000,1.1,1.2,1.0,1.15\n"
        "1800000060,1.1,1.0,1.2,1.15\n"  # high < low: invalid
        "1800000180,1.1,1.2,1.0,1.15\n"
        "1800000180,1.1,1.25,1.0,1.2\n"  # duplicate timestamp (last wins)
        "garbage,1,2,3,4\n"
        "1800000240,not-a-number,1.2,1.0,1.1\n",
    )
    loaded = load_candles_csv(f)
    assert loaded.candles.time.tolist() == [1800000000, 1800000120, 1800000180]
    assert loaded.candles.high[2] == pytest.approx(1.25)
    text = " ".join(loaded.warnings)
    assert (
        "2 unreadable" in text
        and "invalid OHLC" in text
        and "duplicate" in text
        and "out-of-order" in text
    )
    s = loaded.summary
    assert (s.rows_removed_invalid, s.rows_removed_duplicate, s.rows_reordered) == (1, 1, 1)


@pytest.mark.parametrize(
    ("name", "text", "needle"),
    [
        ("empty.csv", "", "empty"),
        ("nocols.csv", "time,open,high\n1,2,3\n", "cannot find columns"),
        ("notime.csv", "open,high,low,close\n1,2,0.5,1.5\n", "cannot find columns"),
        ("allbad.csv", "time,open,high,low,close\nx,y,z,w,v\n", "no usable rows"),
        (
            "invalidall.csv",
            "time,open,high,low,close\n1800000000,1,0.5,2,1\n",
            "every row was invalid",
        ),
    ],
)
def test_unusable_files_raise_a_clear_error(
    tmp_path: Path, name: str, text: str, needle: str
) -> None:
    with pytest.raises(BacktestDataError, match=needle):
        load_candles_csv(write(tmp_path, name, text))


def test_missing_and_binary_files(tmp_path: Path) -> None:
    with pytest.raises(BacktestDataError, match="not found"):
        load_candles_csv(tmp_path / "nope.csv")
    binary = tmp_path / "b.csv"
    binary.write_bytes(b"\xff\xfe\x00\x01 not text")
    with pytest.raises(BacktestDataError, match="UTF-8"):
        load_candles_csv(binary)


def test_max_rows_limits_the_read(tmp_path: Path) -> None:
    save_candles_csv(tmp_path / "big.csv", ar1_series(50))
    assert len(load_candles_csv(tmp_path / "big.csv", max_rows=10).candles) == 10


def test_csv_round_trip_is_exact(tmp_path: Path) -> None:
    original = ar1_series(300, 0.1, seed=3)
    save_candles_csv(tmp_path / "sub" / "r.csv", original)
    again = load_candles_csv(tmp_path / "sub" / "r.csv").candles
    for name in ("time", "open", "high", "low", "close", "volume", "spread"):
        assert np.array_equal(getattr(original, name), getattr(again, name)), name


def test_point_is_inferred_from_the_decimals_actually_used() -> None:
    assert infer_point(ar1_series(200)) == pytest.approx(1e-5)
    jpy = CandleArrays.from_columns(
        [0, 60], [150.123, 150.2], [150.3, 150.3], [150.0, 150.1], [150.2, 150.25]
    )
    assert infer_point(jpy) == pytest.approx(1e-3)
    assert infer_point(CandleArrays.empty()) == pytest.approx(1e-5)


def test_summary_reports_gaps() -> None:
    c = with_gap(ar1_series(500), 100, 30)
    s = summarize(c, source="x")
    assert s.bars == 470 and s.gaps_over_threshold == 1 and s.longest_gap_minutes == 30
    assert s.span_days == pytest.approx(499 * 60 / 86400, abs=1e-3)
    empty = summarize(CandleArrays.empty())
    assert empty.bars == 0 and empty.first_server_time is None


def test_download_uses_closed_bars_only_and_reports_failures() -> None:
    series = ar1_series(400)
    api = FakeMt5Api(rates={"EURUSDm": series})
    loaded = download_mt5_history(api, "EURUSDm", 300)
    assert len(loaded.candles) == 300 and loaded.summary.source == "MT5:EURUSDm"
    assert int(loaded.candles.time[-1]) == int(series.time[-2])  # start_pos=1 drops the forming bar
    with pytest.raises(BacktestDataError, match="no history"):
        download_mt5_history(api, "GBPUSDm", 100)
    with pytest.raises(BacktestDataError, match="positive"):
        download_mt5_history(api, "EURUSDm", 0)
