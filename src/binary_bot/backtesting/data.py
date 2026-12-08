"""Historical candle input for backtests: CSV import/export and MT5 history download.

Supported CSV layouts (auto-detected):
  * header with names (time|datetime|date + open/high/low/close [+ tick_volume|volume] [+ spread]),
    comma, semicolon or tab separated, MT5-export style `<DATE> <TIME> <OPEN>...` headers included;
  * header-less HistData style `20240102 000000;o;h;l;c;volume`.
Timestamps are kept as given (calendar time read as epoch seconds, no zone conversion) because
candle identity only needs consistency; the broker's server offset is not applied.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import numpy as np

from binary_bot.backtesting.types import DataSummary
from binary_bot.core.enums import Timeframe
from binary_bot.core.exceptions import BinaryBotError
from binary_bot.infrastructure.mt5.api import Mt5Api
from binary_bot.market.candles import CandleArrays, sanitize

M1: Final = 60


class BacktestDataError(BinaryBotError):
    """Input data cannot be used for a backtest."""


@dataclass(frozen=True, slots=True)
class LoadedCandles:
    candles: CandleArrays
    summary: DataSummary
    warnings: tuple[str, ...]


_TIME_NAMES = ("time", "datetime", "timestamp", "date_time")
_FLOAT_NAMES = {
    "open": ("open", "o"),
    "high": ("high", "h"),
    "low": ("low", "l"),
    "close": ("close", "c"),
}
_VOLUME_NAMES = ("tick_volume", "tickvol", "tick_vol", "volume", "vol", "real_volume")
_DATE_FORMATS = (
    "%Y.%m.%d %H:%M:%S",
    "%Y.%m.%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y%m%d %H%M%S",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
)


def _clean_header(name: str) -> str:
    return name.strip().strip("<>").strip().lower().replace(" ", "_")


def _parse_time(text: str) -> int:
    text = text.strip()
    if not text:
        raise ValueError("empty time")
    if text.replace(".", "", 1).isdigit() and ":" not in text and "-" not in text:
        value = float(text)
        if value > 1e11:  # milliseconds
            value /= 1000.0
        if len(text.split(".")[0]) == 8:  # 20240102 style date only is not a timestamp
            raise ValueError("date without time")
        return int(value)
    for fmt in _DATE_FORMATS:
        try:
            return int(datetime.strptime(text, fmt).replace(tzinfo=UTC).timestamp())
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"unrecognised timestamp {text!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def _sniff_delimiter(sample: str) -> str:
    first = sample.splitlines()[0] if sample else ""
    for delim in ("\t", ";", ","):
        if delim in first:
            return delim
    return ","


def _looks_numeric(value: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return True


def infer_point(candles: CandleArrays) -> float:
    """Price step of the instrument, inferred from the number of decimals actually used."""
    if len(candles) == 0:
        return 1e-5
    sample = np.concatenate([candles.open[:5000], candles.close[:5000]])
    for digits in range(8):
        step = 10.0**-digits
        if np.allclose(np.round(sample, digits), sample, rtol=0.0, atol=step * 1e-6):
            return float(step) if digits > 0 else 1.0
    return 1e-5


def summarize(
    candles: CandleArrays,
    *,
    removed: tuple[int, int, int] = (0, 0, 0),
    max_gap_minutes: int = 3,
    source: str = "",
    point: float | None = None,
) -> DataSummary:
    n = len(candles)
    if n == 0:
        return DataSummary(0, None, None, 0.0, *removed, 0, 0, point or 1e-5, source)
    diffs = np.diff(candles.time) // M1 - 1 if n > 1 else np.array([], dtype=np.int64)
    gaps = diffs[diffs > max_gap_minutes]
    return DataSummary(
        bars=n,
        first_server_time=int(candles.time[0]),
        last_server_time=int(candles.time[-1]),
        span_days=round((int(candles.time[-1]) - int(candles.time[0])) / 86400.0, 3),
        rows_removed_invalid=removed[0],
        rows_removed_duplicate=removed[1],
        rows_reordered=removed[2],
        gaps_over_threshold=len(gaps),
        longest_gap_minutes=int(gaps.max()) if len(gaps) else 0,
        point=point if point is not None else infer_point(candles),
        source=source,
    )


def load_candles_csv(path: str | Path, *, max_rows: int | None = None) -> LoadedCandles:
    file = Path(path)
    if not file.is_file():
        raise BacktestDataError(f"file not found: {file}")
    try:
        text = file.read_text(encoding="utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise BacktestDataError(f"{file.name} is not valid UTF-8 text: {exc}") from exc
    if not text.strip():
        raise BacktestDataError(f"{file.name} is empty")
    delimiter = _sniff_delimiter(text[:4096])
    reader = csv.reader(text.splitlines(), delimiter=delimiter)
    rows = [r for r in reader if r and any(c.strip() for c in r)]
    header = [c.strip() for c in rows[0]]
    has_header = not (
        _looks_numeric(header[-1]) and _looks_numeric(header[-2] if len(header) > 1 else "x")
    )
    cols: dict[str, int] = {}
    time_cols: list[int] = []
    if has_header:
        names = [_clean_header(c) for c in header]
        body = rows[1:]
        for i, name in enumerate(names):
            if name in _TIME_NAMES or (name == "date" and not time_cols):
                time_cols = [i]
        if "date" in names and "time" in names:  # MT5 export: separate <DATE> and <TIME>
            time_cols = [names.index("date"), names.index("time")]
        for key, aliases in _FLOAT_NAMES.items():
            for alias in aliases:
                if alias in names:
                    cols[key] = names.index(alias)
                    break
        for alias in _VOLUME_NAMES:
            if alias in names:
                cols["volume"] = names.index(alias)
                break
        if "spread" in names:
            cols["spread"] = names.index("spread")
        missing = [k for k in ("open", "high", "low", "close") if k not in cols]
        if missing or not time_cols:
            raise BacktestDataError(
                f"{file.name}: cannot find columns {missing or ['time']} in header {header}"
            )
    else:  # HistData: "20240102 000000;o;h;l;c;vol"
        body = rows
        time_cols = [0]
        cols = {"open": 1, "high": 2, "low": 3, "close": 4}
        if len(rows[0]) > 5:
            cols["volume"] = 5
    t: list[int] = []
    o: list[float] = []
    h: list[float] = []
    lo: list[float] = []
    c: list[float] = []
    vol: list[float] = []
    spr: list[float] = []
    bad = 0
    for row in body[: max_rows if max_rows is not None else None]:
        try:
            stamp = " ".join(row[i].strip() for i in time_cols)
            values = [float(row[cols[k]]) for k in ("open", "high", "low", "close")]
            t.append(_parse_time(stamp))
            o.append(values[0])
            h.append(values[1])
            lo.append(values[2])
            c.append(values[3])
            vol.append(float(row[cols["volume"]]) if "volume" in cols else 0.0)
            spr.append(float(row[cols["spread"]]) if "spread" in cols else 0.0)
        except (ValueError, IndexError):
            bad += 1
    if not t:
        raise BacktestDataError(f"{file.name}: no usable rows ({bad} unreadable)")
    raw = CandleArrays.from_columns(
        np.array(t, dtype=np.int64),
        np.array(o),
        np.array(h),
        np.array(lo),
        np.array(c),
        np.array(vol),
        np.array(spr),
    )
    clean, n_invalid, n_dupe, n_reordered = sanitize(raw)
    warnings: list[str] = []
    if bad:
        warnings.append(f"{bad} unreadable row(s) skipped")
    if n_invalid:
        warnings.append(f"{n_invalid} row(s) with invalid OHLC removed")
    if n_dupe:
        warnings.append(f"{n_dupe} duplicate timestamp(s) removed")
    if n_reordered:
        warnings.append(f"{n_reordered} out-of-order row(s) re-sorted")
    if len(clean) == 0:
        raise BacktestDataError(f"{file.name}: every row was invalid")
    return LoadedCandles(
        clean,
        summarize(clean, removed=(n_invalid, n_dupe, n_reordered), source=file.name),
        tuple(warnings),
    )


def save_candles_csv(path: str | Path, candles: CandleArrays) -> None:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread"])
        for i in range(len(candles)):
            writer.writerow(
                [
                    int(candles.time[i]),
                    repr(float(candles.open[i])),
                    repr(float(candles.high[i])),
                    repr(float(candles.low[i])),
                    repr(float(candles.close[i])),
                    int(candles.volume[i]),
                    int(candles.spread[i]),
                ]
            )


def download_mt5_history(api: Mt5Api, broker_symbol: str, bars: int) -> LoadedCandles:
    """Closed M1 bars from a *connected* terminal (start_pos=1 skips the forming bar)."""
    if bars < 1:
        raise BacktestDataError("bars must be positive")
    raw = api.rates_from_pos(broker_symbol, Timeframe.M1, 1, bars)
    if raw is None or len(raw) == 0:
        raise BacktestDataError(f"MT5 returned no history for {broker_symbol}: {api.last_error()}")
    clean, n_invalid, n_dupe, n_reordered = sanitize(raw)
    return LoadedCandles(
        clean,
        summarize(clean, removed=(n_invalid, n_dupe, n_reordered), source=f"MT5:{broker_symbol}"),
        (),
    )
