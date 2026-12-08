"""Table model for signals with their (proxy) outcome; used by the live feed and the history."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtGui import QBrush, QColor

from binary_bot.core.models import Signal, SignalOutcome
from binary_bot.gui import formatting as fmt
from binary_bot.gui.styles.theme import DARK, Palette, tone_color
from binary_bot.infrastructure.database.repositories import SortColumn

_Index = QModelIndex | QPersistentModelIndex
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


@dataclass(slots=True)
class SignalRow:
    signal: Signal
    outcome: SignalOutcome | None = None


@dataclass(frozen=True, slots=True)
class Column:
    key: str
    title: str
    sort_key: SortColumn | None = None  # SignalQuery.sort_by value if SQL can sort by this column


ALL_COLUMNS: dict[str, Column] = {
    c.key: c
    for c in (
        Column("time", "Time", "generated_at_utc"),
        Column("symbol", "Symbol", "symbol"),
        Column("direction", "Direction", "direction"),
        Column("quality", "Quality", "signal_quality_score"),
        Column("strategies", "Strategies"),
        Column("outcome", "Outcome"),
    )
}
#: Starting widths in pixels (the strategies column takes whatever is left; users can still resize).
COLUMN_WIDTHS: dict[str, int] = {
    "time": 172,
    "symbol": 84,
    "direction": 96,
    "quality": 76,
    "outcome": 122,
}
FEED_COLUMNS = ("time", "symbol", "direction", "quality", "strategies", "outcome")
HISTORY_COLUMNS = ("time", "symbol", "direction", "quality", "strategies", "outcome")


class SignalTableModel(QAbstractTableModel):
    def __init__(
        self,
        columns: Sequence[str],
        *,
        max_rows: int = 5000,
        palette: Palette = DARK,
        utc: bool = False,
    ) -> None:
        super().__init__()
        self._columns = [ALL_COLUMNS[c] for c in columns]
        self._rows: list[SignalRow] = []
        self._max_rows = max_rows
        self._palette = palette
        self._utc = utc

    # ------------------------------------------------------------------ data access
    @property
    def rows(self) -> list[SignalRow]:
        return self._rows

    def column_key(self, column: int) -> str:
        return self._columns[column].key

    def sort_key(self, column: int) -> SortColumn | None:
        return self._columns[column].sort_key

    def row_at(self, row: int) -> SignalRow | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def row_of(self, signal_id: str) -> int | None:
        for i, r in enumerate(self._rows):
            if r.signal.signal_id == signal_id:
                return i
        return None

    def set_palette(self, palette: Palette) -> None:
        self._palette = palette
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._rows) - 1, len(self._columns) - 1)
            )

    def set_rows(self, rows: Sequence[SignalRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)[: self._max_rows]
        self.endResetModel()

    def add_signal(self, row: SignalRow) -> None:
        """Newest first. Re-delivery of a known signal id is ignored."""
        if self.row_of(row.signal.signal_id) is not None:
            return
        self.beginInsertRows(QModelIndex(), 0, 0)
        self._rows.insert(0, row)
        self.endInsertRows()
        if len(self._rows) > self._max_rows:
            self.beginRemoveRows(QModelIndex(), self._max_rows, len(self._rows) - 1)
            del self._rows[self._max_rows :]
            self.endRemoveRows()

    def set_outcome(self, outcome: SignalOutcome) -> bool:
        i = self.row_of(outcome.signal_id)
        if i is None:
            return False
        self._rows[i].outcome = outcome
        self.dataChanged.emit(self.index(i, 0), self.index(i, len(self._columns) - 1))
        return True

    # ------------------------------------------------------------------ Qt model API
    def rowCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: _Index = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._columns)

    def headerData(
        self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        column = self._columns[section]
        if role == Qt.ItemDataRole.DisplayRole:
            return column.title
        if role == Qt.ItemDataRole.TextAlignmentRole:  # the header sits above its cells
            return int(_RIGHT if column.key == "quality" else _LEFT)
        if role == Qt.ItemDataRole.ToolTipRole:
            return {"quality": fmt.SCORE_TOOLTIP, "outcome": f"Outcome: {fmt.PROXY_NOTE}"}.get(
                column.key
            )
        return None

    def data(self, index: _Index, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        key = self._columns[index.column()].key
        if role == Qt.ItemDataRole.DisplayRole:
            return self._text(row, key)
        if role == Qt.ItemDataRole.ForegroundRole:
            tone = self._tone(row, key)
            return None if tone is None else QBrush(QColor(tone_color(self._palette, tone)))
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(row, key)
        if role == Qt.ItemDataRole.TextAlignmentRole and key == "quality":
            return int(_RIGHT)
        return None

    # ------------------------------------------------------------------ presentation
    def _text(self, row: SignalRow, key: str) -> str:
        s = row.signal
        if key == "time":
            return (
                fmt.fmt_utc(s.generated_at_utc, date=True)
                if self._utc
                else fmt.fmt_local(s.generated_at_utc, date=True)
            )
        if key == "symbol":
            return s.symbol
        if key == "direction":
            return fmt.direction_text(s.direction)
        if key == "quality":
            return f"{s.signal_quality_score:.2f}"
        if key == "strategies":
            return ", ".join(fmt.strategy_name(x) for x in s.contributing_strategies)
        if key == "outcome":
            return fmt.outcome_text(row.outcome.result if row.outcome else None)
        return ""

    def _tone(self, row: SignalRow, key: str) -> str | None:
        if key == "direction":
            return fmt.tone_for_direction(row.signal.direction)
        if key == "outcome":
            return fmt.tone_for_outcome(row.outcome.result if row.outcome else None)
        return None

    def _tooltip(self, row: SignalRow, key: str) -> str | None:
        if key == "quality":
            return fmt.SCORE_TOOLTIP
        if key == "outcome":
            note = row.outcome.note if row.outcome and row.outcome.note else ""
            return f"{fmt.PROXY_NOTE}{(chr(10) + note) if note else ''}"
        if key == "strategies":
            return self._text(row, key)
        return None
