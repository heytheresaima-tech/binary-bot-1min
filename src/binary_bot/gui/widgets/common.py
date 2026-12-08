"""Small reusable widgets shared by every page."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QFontMetrics, QResizeEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QSizePolicy,
    QTableView,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from binary_bot.gui.styles.theme import repolish, set_tone


def label(
    text: str = "", role: str | None = None, *, wrap: bool = False, selectable: bool = False
) -> QLabel:
    """A styled label. Selectable labels (for text users may copy) swallow mouse clicks."""
    widget = QLabel(text)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    if selectable:
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return widget


class Pill(QLabel):
    """Rounded status badge whose colour follows its tone."""

    def __init__(
        self, text: str = "", tone: str = "neutral", parent: QWidget | None = None
    ) -> None:
        super().__init__(text, parent)
        self.setProperty("role", "pill")
        self.setProperty("tone", tone)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    @property
    def tone(self) -> str:
        return str(self.property("tone"))

    def set_state(self, text: str, tone: str, tooltip: str = "") -> None:
        self.setText(text)
        self.setToolTip(tooltip)
        set_tone(self, tone)


class ElidedLabel(QLabel):
    """Single-line label that shortens long text with an ellipsis and keeps the full text as tooltip."""

    def __init__(
        self, text: str = "", role: str | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._full = ""
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full

    def set_full_text(self, text: str, tooltip: str | None = None) -> None:
        self._full = text
        self.setToolTip(text if tooltip is None else tooltip)
        self._elide()

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        metrics = QFontMetrics(self.font())
        width = max(0, self.width() - 2)
        super().setText(metrics.elidedText(self._full, Qt.TextElideMode.ElideRight, width))


class Card(QFrame):
    """Rounded surface; put content into ``body``."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        flat: bool = False,
        margins: int = 14,
        spacing: int = 8,
    ) -> None:
        super().__init__(parent)
        self.setProperty("role", "card")
        self.setProperty("flat", flat)
        self.setProperty("tone", "")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(margins, margins, margins, margins)
        self.body.setSpacing(spacing)


class MetricTile(Card):
    """A small caption + value pair (e.g. 'Scheduler delay' / '212 ms')."""

    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent, flat=True, margins=10, spacing=2)
        self.caption = label(caption, "small")
        self.value = label("\u2014", "value")
        self.hint = label("", "small", wrap=True)
        self.hint.hide()
        for widget in (self.caption, self.value, self.hint):
            self.body.addWidget(widget)

    def set_value(self, text: str, tone: str = "", hint: str = "") -> None:
        self.value.setText(text)
        self.value.setProperty("tone", tone or "")
        repolish(self.value)
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))


class EmptyState(QLabel):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setProperty("role", "muted")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setMinimumHeight(80)


def hbox(*widgets: QWidget | int, spacing: int = 8) -> QHBoxLayout:
    """Horizontal layout; an int adds that much stretch."""
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    for item in widgets:
        if isinstance(item, int):
            layout.addStretch(item)
        else:
            layout.addWidget(item)
    return layout


class ResponsiveGrid(QWidget):
    """Lays widgets out in as many columns as fit (each at least ``min_item_width`` wide)."""

    def __init__(
        self, min_item_width: int = 280, spacing: int = 12, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._min_width = min_item_width
        self._items: list[QWidget] = []
        self._columns = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(spacing)
        # The layout must not dictate a minimum width from the *current* column count, otherwise the
        # widget could never become narrower again and the columns would never reflow.
        self._grid.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

    @property
    def columns(self) -> int:
        return self._columns

    def set_widgets(self, widgets: list[QWidget]) -> None:
        self._items = list(widgets)
        for w in self._items:
            w.setParent(self)
        self._columns = 0
        self._relayout()

    def minimumSizeHint(self) -> QSize:
        return QSize(self._min_width, super().minimumSizeHint().height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _wanted_columns(self) -> int:
        spacing = self._grid.spacing()
        fit = max(1, (self.width() + spacing) // (self._min_width + spacing))
        return min(fit, max(1, len(self._items)))

    def _relayout(self) -> None:
        columns = self._wanted_columns()
        if columns == self._columns:
            return
        self._columns = columns
        while self._grid.count():
            self._grid.takeAt(0)
        for i, widget in enumerate(self._items):
            self._grid.addWidget(widget, i // columns, i % columns)
            widget.show()
        for c in range(columns):
            self._grid.setColumnStretch(c, 1)
        self.updateGeometry()  # the height changes with the number of rows


ALIGN_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
ALIGN_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def align_headers(view: QTableView, right: Iterable[int] = ()) -> None:
    """Header text sits above its cells: left for text columns, right for the numeric ones.

    Qt centres header text by default and ignores ``text-align`` in a style sheet for headers, so the
    alignment is set on the header itself (``right`` lists the columns whose cells are right-aligned).
    """
    view.horizontalHeader().setDefaultAlignment(ALIGN_LEFT)
    model = view.model()
    for column in right:
        model.setHeaderData(
            column,
            Qt.Orientation.Horizontal,
            int(ALIGN_RIGHT),
            Qt.ItemDataRole.TextAlignmentRole,
        )


def make_table(headers: list[str], *, stretch_last: bool = False) -> QTableWidget:
    """A read-only, borderless-scroll table sized by :func:`size_table_to_rows`."""
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setAlternatingRowColors(True)
    table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    if stretch_last:
        header.setSectionResizeMode(len(headers) - 1, QHeaderView.ResizeMode.Stretch)
    align_headers(table)
    return table


def size_table_to_rows(table: QTableWidget, *, max_rows: int = 10, min_rows: int = 1) -> None:
    """Give the table exactly the height of its rows (no inner scrollbar), within the row limits."""
    table.resizeRowsToContents()
    rows = table.rowCount()
    shown = max(min_rows, min(rows, max_rows))
    row_height = table.verticalHeader().defaultSectionSize()
    body = 0
    for r in range(min(rows, shown)):
        body += table.rowHeight(r)
    body += row_height * max(0, shown - min(rows, shown))
    height = table.horizontalHeader().height() + body + 2 * table.frameWidth() + 2
    table.setMinimumHeight(height)
    table.setMaximumHeight(height)


def configure_columns(
    view: QTableView, keys: Sequence[str], widths: Mapping[str, int], stretch: str
) -> None:
    """Fixed starting widths (still user-resizable) with one column taking the remaining space."""
    header = view.horizontalHeader()
    header.setMinimumSectionSize(60)
    align_headers(view)  # (the signal model right-aligns the quality header itself)
    for index, key in enumerate(keys):
        if key == stretch:
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(index, widths.get(key, 100))
    header.setStretchLastSection(False)
