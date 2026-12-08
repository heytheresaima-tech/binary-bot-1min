"""History: every stored signal with search, filters, sorting, paging, evidence and CSV export."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

from PySide6.QtCore import QItemSelection, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from binary_bot.core.clock import Clock
from binary_bot.core.enums import Direction
from binary_bot.gui import formatting as fmt
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.styles.theme import DARK, Palette
from binary_bot.gui.viewmodels.periods import hours_of_days, span_from_data
from binary_bot.gui.viewmodels.signal_table_model import (
    COLUMN_WIDTHS,
    HISTORY_COLUMNS,
    SignalRow,
    SignalTableModel,
)
from binary_bot.gui.widgets.common import (
    Card,
    ElidedLabel,
    EmptyState,
    configure_columns,
    hbox,
    label,
)
from binary_bot.gui.widgets.signal_detail import SignalDetailView
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    SignalQuery,
    SignalRepository,
    SortColumn,
)

PAGE_SIZE = 100
EXPORT_LIMIT = 200_000
SEARCH_DEBOUNCE_MS = 250
PERIODS: tuple[tuple[str, int | None], ...] = (  # hours; see viewmodels.periods
    ("All time", None),
    ("Last 24 hours", 24),
    ("Last 7 days", hours_of_days(7)),
    ("Last 30 days", hours_of_days(30)),
)
OUTCOMES: tuple[tuple[str, str | None], ...] = (
    ("Any outcome", None),
    ("Pending", "PENDING"),
    ("Win (proxy)", "WIN"),
    ("Loss (proxy)", "LOSS"),
    ("Tie (proxy)", "TIE"),
    ("Unresolved", "UNRESOLVED"),
)
NO_MATCH = "No stored signal matches these filters."
NONE_YET = (
    "No signal has been published yet.\n\nSignals appear here with the evidence behind them as soon as "
    "one passes every validation layer."
)

_CSV_HEADER = (
    "signal_id", "symbol", "broker_symbol", "direction", "generated_at_utc", "target_candle_open_utc",
    "signal_quality_score", "strategies", "market_regime", "publication_latency_ms",
    "outcome_proxy", "entry_price", "expiry_price",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class _Page:
    rows: list[SignalRow]
    total: int
    offset: int


def fetch_rows(db: Database, query: SignalQuery) -> _Page:
    repo = SignalRepository(db)
    signals = repo.query(query)
    outcomes = repo.outcomes_for([s.signal_id for s in signals])
    return _Page(
        [SignalRow(s, outcomes.get(s.signal_id)) for s in signals], repo.count(query), query.offset
    )


def write_csv(path: Path, rows: list[SignalRow]) -> int:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(_CSV_HEADER)
        for r in rows:
            s, o = r.signal, r.outcome
            writer.writerow(
                [
                    s.signal_id, s.symbol, s.broker_symbol, s.direction.value,
                    s.generated_at_utc.astimezone(UTC).isoformat(),
                    "" if s.target_candle_open_utc is None else s.target_candle_open_utc.astimezone(UTC).isoformat(),
                    f"{s.signal_quality_score:.4f}",
                    "|".join(x.value for x in s.contributing_strategies),
                    s.market_regime,
                    "" if s.publication_latency_ms is None else f"{s.publication_latency_ms:.0f}",
                    "PENDING" if o is None else o.result.value,
                    "" if o is None or o.entry_price is None else o.entry_price,
                    "" if o is None or o.expiry_price is None else o.expiry_price,
                ]
            )  # fmt: skip
    return len(rows)


class HistoryPage(QWidget):
    export_finished = Signal(str, int)  # path, rows
    loaded = Signal(int)  # total rows matching the current filters

    def __init__(
        self,
        db: Database,
        runner: BackgroundRunner,
        symbols: list[str],
        clock: Clock,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db, self._runner, self._clock = db, runner, clock
        self._palette: Palette = DARK
        self._offset = 0
        self._total = 0
        self._sort_by: SortColumn = "generated_at_utc"
        self._sort_column = HISTORY_COLUMNS.index("time")
        self._descending = True
        self._dirty = False
        self._select_after_load: str | None = None
        self._loaded_once = False

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)
        root.addWidget(label("Signal history", "title"))

        self.search = QLineEdit()
        self.search.setPlaceholderText(
            "Search signal id, instrument, strategy, regime or explanation"
        )
        self.search.setClearButtonEnabled(True)
        self.symbol_combo = QComboBox()
        self.symbol_combo.addItem("All instruments", None)
        for s in symbols:
            self.symbol_combo.addItem(s, s)
        self.direction_combo = QComboBox()
        self.direction_combo.addItem("CALL and PUT", None)
        self.direction_combo.addItem("CALL only", Direction.CALL.value)
        self.direction_combo.addItem("PUT only", Direction.PUT.value)
        self.period_combo = QComboBox()
        for text, span in PERIODS:
            self.period_combo.addItem(text, span)
        self.outcome_combo = QComboBox()
        for text, value in OUTCOMES:
            self.outcome_combo.addItem(text, value)
        self.refresh_button = QPushButton("Refresh")
        self.reset_button = QPushButton("Reset filters")
        self.export_button = QPushButton("Export CSV")
        self.export_button.setToolTip(
            "Write every signal matching the current filters to a CSV file."
        )
        filters = Card(margins=10, spacing=8, flat=True)
        filters.body.addWidget(self.search)
        filters.body.addLayout(
            hbox(self.symbol_combo, self.direction_combo, self.period_combo, self.outcome_combo, 1,
                 self.reset_button, self.refresh_button, self.export_button)
        )  # fmt: skip
        root.addWidget(filters)

        self.model = SignalTableModel(HISTORY_COLUMNS, max_rows=PAGE_SIZE)
        self.view = QTableView()
        self.view.setModel(self.model)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.view.setAlternatingRowColors(True)
        self.view.verticalHeader().hide()
        configure_columns(self.view, HISTORY_COLUMNS, COLUMN_WIDTHS, stretch="strategies")
        header = self.view.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSortIndicator(HISTORY_COLUMNS.index("time"), Qt.SortOrder.DescendingOrder)
        header.sectionClicked.connect(self._on_header_clicked)
        self.empty = EmptyState(NONE_YET)
        self.empty.hide()
        self.detail = SignalDetailView()
        self.detail_scroll = self._scroll(self.detail)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)
        left_layout.addWidget(self.view, 1)
        left_layout.addWidget(self.empty, 1)
        self.status = ElidedLabel("", "small")
        self.prev_button = QPushButton("\u25c0 Previous")
        self.next_button = QPushButton("Next \u25b6")
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.addWidget(self.status, 1)
        footer.addWidget(self.prev_button)
        footer.addWidget(self.next_button)
        left_layout.addLayout(footer)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(left)
        self.splitter.addWidget(self.detail_scroll)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizes([700, 420])
        left.setMinimumWidth(460)
        self.detail_scroll.setMinimumWidth(300)
        root.addWidget(self.splitter, 1)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(SEARCH_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._refresh_from_filters)
        self.search.textChanged.connect(lambda _text: self._debounce.start())
        for combo in (
            self.symbol_combo,
            self.direction_combo,
            self.period_combo,
            self.outcome_combo,
        ):
            combo.currentIndexChanged.connect(lambda _i: self._refresh_from_filters())
        self.refresh_button.clicked.connect(self.refresh)
        self.reset_button.clicked.connect(self.reset_filters)
        self.export_button.clicked.connect(self._choose_export_file)
        self.prev_button.clicked.connect(lambda: self._page(-1))
        self.next_button.clicked.connect(lambda: self._page(+1))
        self.view.selectionModel().selectionChanged.connect(self._on_selection)
        self._update_paging()

    @staticmethod
    def _scroll(widget: QWidget) -> QWidget:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(widget)
        return area

    # ------------------------------------------------------------------ query
    def current_query(self, *, offset: int | None = None, limit: int = PAGE_SIZE) -> SignalQuery:
        span = span_from_data(self.period_combo.currentData())
        direction_value: str | None = self.direction_combo.currentData()
        return SignalQuery(
            symbol=self.symbol_combo.currentData(),
            direction=None if direction_value is None else Direction(direction_value),
            since=None if span is None else self._clock.now_utc() - span,
            text=self.search.text().strip() or None,
            outcome=self.outcome_combo.currentData(),
            sort_by=self._sort_by,
            descending=self._descending,
            limit=limit,
            offset=self._offset if offset is None else offset,
        )

    def refresh(self) -> None:
        self._dirty = False
        query = self.current_query()
        db = self._db
        self._runner.submit(
            "history", lambda: fetch_rows(db, query), self._apply_page, self._on_error
        )

    def _refresh_from_filters(self) -> None:
        self._offset = 0
        self.refresh()

    def reset_filters(self) -> None:
        for combo in (
            self.symbol_combo,
            self.direction_combo,
            self.period_combo,
            self.outcome_combo,
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._debounce.stop()
        self._refresh_from_filters()

    def _apply_page(self, page: object) -> None:
        if not isinstance(page, _Page):
            return
        self._loaded_once = True
        self._total = page.total
        self.model.set_rows(page.rows)
        self.detail.clear()
        has_filters = self._filters_active()
        self.empty.setText(NO_MATCH if has_filters else NONE_YET)
        self.empty.setVisible(page.total == 0)
        self.view.setVisible(page.total != 0)
        self._update_paging()
        if self._select_after_load is not None:
            row = self.model.row_of(self._select_after_load)
            self._select_after_load = None
            if row is not None:
                self.view.selectRow(row)
        self.loaded.emit(page.total)

    def _on_error(self, exc: Exception) -> None:
        self.status.set_full_text(f"Could not read the history: {exc}")

    def _filters_active(self) -> bool:
        return bool(
            self.search.text().strip()
            or self.symbol_combo.currentIndex()
            or self.direction_combo.currentIndex()
            or self.period_combo.currentIndex()
            or self.outcome_combo.currentIndex()
        )

    # ------------------------------------------------------------------ sorting and paging
    def _on_header_clicked(self, section: int) -> None:
        key = self.model.sort_key(section)
        if key is not None:
            if key == self._sort_by:
                self._descending = not self._descending
            else:
                self._sort_by, self._sort_column = key, section
                self._descending = key in ("generated_at_utc", "signal_quality_score")
        # Columns SQL cannot sort by (strategies, regime, latency, outcome) keep the current order.
        self.view.horizontalHeader().setSortIndicator(
            self._sort_column,
            Qt.SortOrder.DescendingOrder if self._descending else Qt.SortOrder.AscendingOrder,
        )
        if key is not None:
            self._refresh_from_filters()

    def _page(self, step: int) -> None:
        offset = max(0, self._offset + step * PAGE_SIZE)
        if offset >= self._total and step > 0:
            return
        self._offset = offset
        self.refresh()

    def _update_paging(self) -> None:
        shown = self.model.rowCount()
        if self._total == 0:
            self.status.set_full_text("0 signals" if self._loaded_once else "Loading...")
        else:
            self.status.set_full_text(
                f"Showing {self._offset + 1}-{self._offset + shown} of {self._total} signal(s). "
                f"Outcomes are {fmt.PROXY_NOTE}."
            )
        self.prev_button.setEnabled(self._offset > 0)
        self.next_button.setEnabled(self._offset + shown < self._total)

    # ------------------------------------------------------------------ selection
    def _on_selection(self, selected: QItemSelection, _deselected: QItemSelection) -> None:
        indexes = selected.indexes()
        row = self.model.row_at(indexes[0].row()) if indexes else None
        if row is None:
            self.detail.clear()
        else:
            self.detail.show_signal(row.signal, row.outcome)

    def show_signal(self, signal_id: str) -> None:
        """Jump to one signal (from the dashboard): filters are cleared and the id is searched."""
        for combo in (
            self.symbol_combo,
            self.direction_combo,
            self.period_combo,
            self.outcome_combo,
        ):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self.search.blockSignals(True)
        self.search.setText(signal_id)
        self.search.blockSignals(False)
        self._debounce.stop()
        self._select_after_load = signal_id
        self._refresh_from_filters()

    # ------------------------------------------------------------------ live changes
    def notify_changed(self) -> None:
        """A signal or outcome changed in the background: reload now if visible, else when shown."""
        if self.isVisible():
            self.refresh()
        else:
            self._dirty = True

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        if self._dirty or not self._loaded_once:
            self.refresh()

    def set_palette(self, palette: Palette) -> None:
        self._palette = palette
        self.model.set_palette(palette)

    # ------------------------------------------------------------------ export
    def _choose_export_file(self) -> None:
        stamp = self._clock.now_utc().strftime("%Y%m%d-%H%M%S")
        name, _ = QFileDialog.getSaveFileName(
            self, "Export signals", f"binary-bot-signals-{stamp}.csv", "CSV files (*.csv)"
        )
        if name:
            self.export_csv(Path(name))

    def export_csv(self, path: Path) -> None:
        query = self.current_query(offset=0, limit=EXPORT_LIMIT)
        db = self._db

        def job() -> int:
            return write_csv(path, fetch_rows(db, query).rows)

        self._runner.submit(
            "history-export",
            job,
            lambda count: self._export_done(path, int(count)),
            lambda exc: self.status.set_full_text(f"Export failed: {exc}"),
        )

    def _export_done(self, path: Path, count: int) -> None:
        self.status.set_full_text(f"Exported {count} signal(s) to {path}")
        self.export_finished.emit(str(path), count)
