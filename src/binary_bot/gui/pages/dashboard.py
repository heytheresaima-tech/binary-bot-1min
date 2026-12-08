"""Dashboard: five instrument cards and the live signal feed."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from PySide6.QtCore import QModelIndex, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QScrollArea,
    QStackedLayout,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from binary_bot.core.clock import Clock
from binary_bot.core.events import AnalysisCompleted, InstrumentSnapshot, SignalOutcomeResolved
from binary_bot.core.models import Signal as SignalModel
from binary_bot.gui.styles.theme import DARK, Palette
from binary_bot.gui.viewmodels.signal_table_model import (
    COLUMN_WIDTHS,
    FEED_COLUMNS,
    SignalRow,
    SignalTableModel,
)
from binary_bot.gui.widgets.common import (
    Card,
    EmptyState,
    ResponsiveGrid,
    configure_columns,
    label,
)
from binary_bot.gui.widgets.instrument_card import InstrumentCard

FEED_EMPTY = (
    "No signal yet.\n\nNO SIGNAL is the normal state: a signal is published only when every validation "
    "layer agrees, and never just because a minute has passed."
)
DISCLAIMER = (
    "Analytical aid for MANUAL decisions only. The Signal Quality Score is not a win probability and "
    "nothing here guarantees a profit. Outcomes shown are a proxy computed on MT5 candles, not broker results."
)
CARD_MIN_WIDTH = 196


class DashboardPage(QWidget):
    signal_activated = Signal(str)  # signal id: open it in the history
    instrument_selected = Signal(str)  # symbol: open its live analysis

    def __init__(
        self,
        symbols: Sequence[str],
        clock: Clock,
        *,
        feed_rows: int = 200,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette: Palette = DARK
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(18, 10, 18, 14)
        root.setSpacing(10)
        root.addWidget(label(DISCLAIMER, "banner", wrap=True))

        self.cards: dict[str, InstrumentCard] = {s: InstrumentCard(s, clock) for s in symbols}
        for card in self.cards.values():
            card.activated.connect(self.instrument_selected.emit)
        self.grid = ResponsiveGrid(min_item_width=CARD_MIN_WIDTH, spacing=10)
        self.grid.set_widgets(list(self.cards.values()))
        root.addWidget(self.grid)

        self.model = SignalTableModel(FEED_COLUMNS, max_rows=feed_rows, utc=False)
        self.feed_view = QTableView()
        self.feed_view.setModel(self.model)
        self.feed_view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.feed_view.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.feed_view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.feed_view.setAlternatingRowColors(True)
        self.feed_view.verticalHeader().hide()
        configure_columns(self.feed_view, FEED_COLUMNS, COLUMN_WIDTHS, stretch="strategies")
        self.feed_view.doubleClicked.connect(self._on_feed_double_click)

        self.feed_empty = EmptyState(FEED_EMPTY)
        holder = QWidget()
        self._feed_stack = QStackedLayout(holder)
        self._feed_stack.addWidget(self.feed_empty)
        self._feed_stack.addWidget(self.feed_view)
        feed_card = Card(margins=14, spacing=8)
        feed_card.body.addWidget(label("Signal feed (newest first)", "h2"))
        feed_card.body.addWidget(
            label("Double-click a row to open its full evidence in the history.", "small")
        )
        feed_card.body.addWidget(holder, 1)
        feed_card.setMinimumHeight(260)
        root.addWidget(feed_card, 1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)
        self._refresh_feed_state()

    # ------------------------------------------------------------------ updates from the bridge
    def apply_snapshot(self, snapshot: InstrumentSnapshot) -> None:
        card = self.cards.get(snapshot.symbol)
        if card is not None:
            card.apply_snapshot(snapshot)

    def apply_analysis(self, event: AnalysisCompleted) -> None:
        card = self.cards.get(event.symbol)
        if card is not None:
            card.apply_analysis(event)

    def apply_signal(self, signal: SignalModel) -> None:
        card = self.cards.get(signal.symbol)
        if card is not None:
            card.apply_signal(signal)
        self.model.add_signal(SignalRow(signal))
        self._refresh_feed_state()

    def apply_outcome(self, event: SignalOutcomeResolved) -> None:
        self.model.set_outcome(event.outcome)
        card = self.cards.get(event.symbol)
        if card is not None:
            card.apply_outcome(event)

    def set_initial_rows(self, rows: Iterable[SignalRow]) -> None:
        """Recent signals from earlier sessions, newest first."""
        ordered = sorted(rows, key=lambda r: r.signal.generated_at_utc, reverse=True)
        self.model.set_rows(ordered)
        self._refresh_feed_state()

    def tick(self, now: datetime) -> None:
        for card in self.cards.values():
            card.tick(now)

    def set_palette(self, palette: Palette) -> None:
        self._palette = palette
        self.model.set_palette(palette)

    # ------------------------------------------------------------------ interaction
    def _on_feed_double_click(self, index: QModelIndex) -> None:
        row = self.model.row_at(index.row())
        if row is not None:
            self.signal_activated.emit(row.signal.signal_id)

    def _refresh_feed_state(self) -> None:
        self._feed_stack.setCurrentWidget(
            self.feed_view if self.model.rowCount() else self.feed_empty
        )

    @property
    def feed_is_empty(self) -> bool:
        return self._feed_stack.currentWidget() is self.feed_empty
