"""Historical candle input for backtests: CSV import/export and MT5 history download.

Supported CSV layouts (auto-detected):
  * header with names (time|datetime|date + open/high/low/close [+ tick_volume|volume] [+ spread]),
    comma, semicolon or tab separated, MT5-export style `<DATE> <TIME> <OPEN>...` headers included;
  * header-less HistData style `20240102 000000;o;h;l;c;volume`.
Files may be UTF-8 (with or without a byte-order mark) or UTF-16 with a byte-order mark.
Timestamps are kept as given (calendar time read as epoch seconds, no zone conversion) because
candle identity only needs consistency; the broker's server offset is not applied.

The file is streamed row by row into typed arrays (about 60 bytes per row, not the roughly 800 bytes
per row a list of parsed rows costs), so a multi-year M1 file does not need gigabytes just to be read.
"""

from __future__ import annotations

import array
import codecs
import csv
import hashlib
import itertools
from collections.abc import Iterable, Iterator, Sequence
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


class _TimeParser:
    """Reads one timestamp per call and remembers which layout worked last.

    Candle files use a single layout throughout, so after the first row one ``strptime`` call is
    enough instead of up to ten. The layouts are mutually exclusive (separators and widths differ), so
    trying the remembered one first can never change the result.
    """

    def __init__(self) -> None:
        self._last: str | None = None

    @staticmethod
    def _with_layout(text: str, layout: str) -> int:
        return int(datetime.strptime(text, layout).replace(tzinfo=UTC).timestamp())

    def __call__(self, text: str) -> int:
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
        if self._last is not None:
            try:
                return self._with_layout(text, self._last)
            except ValueError:
                pass
        for layout in _DATE_FORMATS:
            try:
                value_s = self._with_layout(text, layout)
            except ValueError:
                continue
            self._last = layout
            return value_s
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
    file_sha256: str = "",
    file_bytes: int = 0,
) -> DataSummary:
    n = len(candles)
    if n == 0:
        return DataSummary(
            0, None, None, 0.0, *removed, 0, 0, point or 1e-5, source, 0, file_sha256, file_bytes
        )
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
        bars_with_spread=int(np.count_nonzero(_recorded_spread(candles))),
        file_sha256=file_sha256,
        file_bytes=file_bytes,
    )


# ------------------------------------------------------------------------------- spread handling


def _recorded_spread(candles: CandleArrays) -> np.ndarray:
    """Mask of bars that carry a usable spread (finite and above zero)."""
    with np.errstate(invalid="ignore"):
        mask: np.ndarray = np.isfinite(candles.spread) & (candles.spread > 0)
    return mask


#: Share of bars that must carry a spread before the data counts as having one.
SPREAD_COVERAGE_OK: Final = 0.95


def spread_note(data: DataSummary, assumed_points: float | None) -> str | None:
    """Plain-language statement about the spread column, or None when it is complete.

    The live engine rejects candidates whose spread is large against the recent range. A spread of 0 means
    "unknown" to that layer, which then passes. A file without spreads therefore describes a looser filter
    than the application applies live (audit finding F5), and the reader must be told.
    """
    if data.bars <= 0:
        return None
    share = data.bars_with_spread / data.bars
    if share >= SPREAD_COVERAGE_OK:
        return None
    if data.bars_with_spread == 0:
        lead = "the data carries no spread (every value is 0 or missing)"
    else:
        lead = f"only {share:.0%} of the bars carry a spread"
    if assumed_points is not None:
        return (
            f"{lead}; the spread filter uses an assumed {assumed_points:g} points on every bar "
            "without one (an assumption, not a measurement)"
        )
    return (
        f"{lead}, so the live spread filter could not be applied and this run describes a looser "
        "filter than the application uses. Use data that includes the spread, or state an assumption "
        "with --assumed-spread-points"
    )


def apply_assumed_spread(candles: CandleArrays, points: float | None) -> tuple[CandleArrays, int]:
    """Give bars without a recorded spread an explicit, assumed one (never touches recorded values).

    Returns the candles to evaluate and the number of bars that were filled in.
    """
    if points is None or len(candles) == 0:
        return candles, 0
    missing = ~_recorded_spread(candles)
    filled = int(np.count_nonzero(missing))
    if filled == 0:
        return candles, 0
    spread = np.where(missing, float(points), candles.spread)
    return (
        CandleArrays(
            candles.time,
            candles.open,
            candles.high,
            candles.low,
            candles.close,
            candles.volume,
            spread,
        ),
        filled,
    )


def _utc(epoch: int | None) -> str:
    return "-" if epoch is None else datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d %H:%M")


def describe_data(
    symbol: str, loaded: LoadedCandles, assumed_spread_points: float | None = None
) -> list[str]:
    """Plain-text description of a loaded data set (``--check-data``): what the run would be given."""
    d = loaded.summary
    removed = f"{d.rows_removed_invalid} invalid, {d.rows_removed_duplicate} duplicate" + (
        "; the rows were re-sorted into time order" if d.rows_reordered else ""
    )
    lines = [
        f"{symbol} - {d.source}",
        f"  bars kept     {d.bars:,} (removed: {removed})",
        f"  period        {_utc(d.first_server_time)} .. {_utc(d.last_server_time)}  "
        "(as written in the file, read as UTC: no time-zone conversion is applied)",
        f"  span          {d.span_days:.2f} days; gaps over 3 minutes: {d.gaps_over_threshold:,} "
        f"(longest {d.longest_gap_minutes:,} min)",
        f"  price step    {d.point:g}",
    ]
    share = d.bars_with_spread / d.bars if d.bars else 0.0
    lines.append(
        f"  spread        recorded on {d.bars_with_spread:,} of {d.bars:,} bars ({share:.1%})"
    )
    note = spread_note(d, assumed_spread_points)
    if note is not None:
        lines.append(f"  SPREAD        {note}")
    if d.file_sha256:
        lines.append(f"  file          SHA-256 {d.file_sha256} ({d.file_bytes:,} bytes)")
    lines += [f"  warning       {w}" for w in loaded.warnings]
    return lines


# ------------------------------------------------------------------------------- fingerprints


def file_digest(path: Path, chunk_bytes: int = 1 << 20) -> tuple[str, int]:
    """SHA-256 and size of a file, read in chunks (what ``certutil -hashfile`` would show)."""
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while block := handle.read(chunk_bytes):
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def candles_digest(candles: CandleArrays) -> str:
    """SHA-256 over the candle columns themselves (independent of the file layout they came from)."""
    digest = hashlib.sha256()
    for name, kind in (
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("volume", "<f8"),
        ("spread", "<f8"),
    ):
        column = np.ascontiguousarray(getattr(candles, name), dtype=kind)
        digest.update(f"{name}:{kind}:{len(column)};".encode("ascii"))
        digest.update(column.tobytes())
    return digest.hexdigest()


# ------------------------------------------------------------------------------- CSV reading


@dataclass(frozen=True, slots=True)
class _Layout:
    """Which cell of a row holds what."""

    time: tuple[int, ...]
    ohlc: tuple[int, int, int, int]
    volume: int | None
    spread: int | None


_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _encoding_of(file: Path) -> str:
    """UTF-16 when the file starts with its byte-order mark, UTF-8 (BOM or not) otherwise."""
    with file.open("rb") as handle:
        head = handle.read(4)
    for bom, name in _BOMS:
        if head.startswith(bom):
            return name
    return "utf-8-sig"


def _header_layout(header: Sequence[str], file_name: str) -> _Layout:
    names = [_clean_header(c) for c in header]
    time_cols: list[int] = []
    for i, name in enumerate(names):
        if name in _TIME_NAMES or (name == "date" and not time_cols):
            time_cols = [i]
    if "date" in names and "time" in names:  # MT5 export: separate <DATE> and <TIME>
        time_cols = [names.index("date"), names.index("time")]
    found: dict[str, int] = {}
    for key, aliases in _FLOAT_NAMES.items():
        for alias in aliases:
            if alias in names:
                found[key] = names.index(alias)
                break
    missing = [k for k in ("open", "high", "low", "close") if k not in found]
    if missing or not time_cols:
        raise BacktestDataError(
            f"{file_name}: cannot find columns {missing or ['time']} in header {list(header)}"
        )
    return _Layout(
        time=tuple(time_cols),
        ohlc=(found["open"], found["high"], found["low"], found["close"]),
        volume=next((names.index(a) for a in _VOLUME_NAMES if a in names), None),
        spread=names.index("spread") if "spread" in names else None,
    )


def _optional_value(row: Sequence[str], index: int | None) -> tuple[float, bool]:
    """Volume or spread cell as (value, readable). An absent column is a readable 0."""
    if index is None:
        return 0.0, True
    try:
        return float(row[index]), True
    except (ValueError, IndexError):
        return 0.0, False


class _Columns:
    """Typed accumulators: 8 bytes per value instead of a Python float (about 32) per value."""

    def __init__(self) -> None:
        self.time = array.array("q")
        self.open = array.array("d")
        self.high = array.array("d")
        self.low = array.array("d")
        self.close = array.array("d")
        self.volume = array.array("d")
        self.spread = array.array("d")

    def __len__(self) -> int:
        return len(self.time)

    def candles(self) -> CandleArrays:
        return CandleArrays.from_columns(
            np.frombuffer(self.time, dtype=np.int64),
            np.frombuffer(self.open, dtype=np.float64),
            np.frombuffer(self.high, dtype=np.float64),
            np.frombuffer(self.low, dtype=np.float64),
            np.frombuffer(self.close, dtype=np.float64),
            np.frombuffer(self.volume, dtype=np.float64),
            np.frombuffer(self.spread, dtype=np.float64),
        )


def _data_rows(lines: Iterable[str], delimiter: str) -> Iterator[list[str]]:
    """Rows that contain something (blank lines and rows of empty cells are skipped)."""
    for row in csv.reader(lines, delimiter=delimiter):
        if row and any(cell.strip() for cell in row):
            yield row


def _first_content_line(handle: Iterator[str]) -> str | None:
    for line in handle:
        if line.strip():
            return line
    return None


def _read_columns(
    file: Path, max_rows: int | None
) -> tuple[_Columns, int, int]:  # columns, unreadable rows, rows with an unreadable optional cell
    with file.open("r", encoding=_encoding_of(file), newline="") as handle:
        lines = iter(handle)
        first_line = _first_content_line(lines)
        if first_line is None:
            raise BacktestDataError(f"{file.name} is empty")
        rows = _data_rows(itertools.chain([first_line], lines), _sniff_delimiter(first_line[:4096]))
        first = next(rows, None)
        if first is None:  # pragma: no cover - a content line always yields a row
            raise BacktestDataError(f"{file.name} is empty")
        header = [c.strip() for c in first]
        has_header = not (
            _looks_numeric(header[-1]) and _looks_numeric(header[-2] if len(header) > 1 else "x")
        )
        if has_header:
            layout = _header_layout(header, file.name)
            body: Iterator[list[str]] = rows
        else:  # HistData: "20240102 000000;o;h;l;c;vol"
            layout = _Layout((0,), (1, 2, 3, 4), 5 if len(first) > 5 else None, None)
            body = itertools.chain([first], rows)
        return _parse_rows(itertools.islice(body, max_rows), layout)


def _parse_rows(rows: Iterable[list[str]], layout: _Layout) -> tuple[_Columns, int, int]:
    out = _Columns()
    parse_time = _TimeParser()
    unreadable = soft = 0
    o_i, h_i, l_i, c_i = layout.ohlc
    for row in rows:
        try:
            stamp = " ".join(row[i].strip() for i in layout.time)
            o, h, lo, c = float(row[o_i]), float(row[h_i]), float(row[l_i]), float(row[c_i])
            moment = parse_time(stamp)
        except (ValueError, IndexError):
            unreadable += 1
            continue
        volume, volume_ok = _optional_value(row, layout.volume)
        spread, spread_ok = _optional_value(row, layout.spread)
        soft += not (volume_ok and spread_ok)
        out.time.append(moment)
        out.open.append(o)
        out.high.append(h)
        out.low.append(lo)
        out.close.append(c)
        out.volume.append(volume)
        out.spread.append(spread)
    return out, unreadable, soft


def load_candles_csv(path: str | Path, *, max_rows: int | None = None) -> LoadedCandles:
    file = Path(path)
    if not file.is_file():
        raise BacktestDataError(f"file not found: {file}")
    sha256, size = file_digest(file)
    try:
        columns, bad, soft = _read_columns(file, max_rows)
    except UnicodeDecodeError as exc:
        raise BacktestDataError(f"{file.name} is not valid UTF-8 or UTF-16 text: {exc}") from exc
    except csv.Error as exc:
        raise BacktestDataError(f"{file.name} is not a readable CSV file: {exc}") from exc
    if len(columns) == 0:
        raise BacktestDataError(f"{file.name}: no usable rows ({bad} unreadable)")
    clean, n_invalid, n_dupe, n_reordered = sanitize(columns.candles())
    warnings: list[str] = []
    if bad:
        warnings.append(f"{bad} unreadable row(s) skipped")
    if soft:
        warnings.append(
            f"{soft} row(s) had an unreadable volume or spread; the value was set to 0 "
            "(a spread of 0 means unknown)"
        )
    if n_invalid:
        warnings.append(f"{n_invalid} row(s) with invalid OHLC removed")
    if n_dupe:
        warnings.append(f"{n_dupe} duplicate timestamp(s) removed")
    if n_reordered:
        warnings.append("the rows were not in time order (out-of-order); they were re-sorted")
    if len(clean) == 0:
        raise BacktestDataError(f"{file.name}: every row was invalid")
    return LoadedCandles(
        clean,
        summarize(
            clean,
            removed=(n_invalid, n_dupe, n_reordered),
            source=file.name,
            file_sha256=sha256,
            file_bytes=size,
        ),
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
