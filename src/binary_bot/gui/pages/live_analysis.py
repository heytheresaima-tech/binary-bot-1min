"""Live analysis: what the latest candle-close analysis of one instrument looked at and concluded."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from binary_bot.core.events import AnalysisCompleted
from binary_bot.core.models import StrategyStateView
from binary_bot.gui import formatting as fmt
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.styles.theme import DARK, Palette, repolish, tone_color
from binary_bot.gui.widgets.common import (
    Card,
    ElidedLabel,
    hbox,
    label,
    make_table,
    size_table_to_rows,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import CandidateRepository

NO_ANALYSIS = "No analysis yet - the first one runs when the next M1 candle closes."
NO_REJECTIONS = "No rejected candidate has been stored for this instrument yet."
REJECTION_LIMIT = 15
REFRESH_DEBOUNCE_MS = 400


def bullets(text: str) -> str:
    parts = [p.strip() for p in text.split("; ") if p.strip()]
    return "\n".join(f"\u2022 {p}" for p in parts)


class LiveAnalysisPage(QWidget):
    def __init__(
        self,
        db: Database,
        runner: BackgroundRunner,
        symbols: Iterable[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db, self._runner = db, runner
        self._palette: Palette = DARK
        self._latest: dict[str, AnalysisCompleted] = {}
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        self.symbol_combo = QComboBox()
        self.symbol_combo.addItems(list(symbols))
        self.symbol_combo.setToolTip("Instrument shown on this page")
        self.symbol_combo.setMinimumWidth(130)
        self.target_label = label("", "muted")
        root.addLayout(
            hbox(label("Live analysis", "title"), 1, self.target_label, self.symbol_combo)
        )

        # ---- verdict
        self.verdict_chip = label("NO ANALYSIS YET", "chip")
        self.verdict_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.verdict_chip.setProperty("tone", "neutral")
        self.verdict_chip.setMinimumWidth(230)
        self.verdict_chip.setMaximumWidth(300)
        self.reasons = label(NO_ANALYSIS, wrap=True, selectable=True)
        verdict = Card(margins=14, spacing=10)
        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(self.verdict_chip, 0, Qt.AlignmentFlag.AlignTop)
        why = QVBoxLayout()
        why.setSpacing(4)
        why.addWidget(label("Why", "h2"))
        why.addWidget(self.reasons)
        row.addLayout(why, 1)
        verdict.body.addLayout(row)
        self.funnel = label("", "small", wrap=True)
        verdict.body.addWidget(self.funnel)
        root.addWidget(verdict)

        # ---- strategies | regime + timing
        self.strategy_table = make_table(["Strategy", "Status", "Detail"], stretch_last=True)
        self.strategy_table.setWordWrap(True)
        strategies = Card(margins=14, spacing=8)
        strategies.body.addWidget(label("Strategies (five independent modules)", "h2"))
        strategies.body.addWidget(self.strategy_table)
        strategies.body.addStretch(1)

        self.regime_line = label(fmt.DASH, wrap=True, selectable=True)
        self.regime_reasons = label("", "muted", wrap=True, selectable=True)
        regime = Card(margins=14, spacing=6)
        regime.body.addWidget(label("Market regime", "h2"))
        regime.body.addWidget(self.regime_line)
        regime.body.addWidget(self.regime_reasons)

        self._timing: dict[str, ElidedLabel] = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(3)
        for r, (key, caption) in enumerate(
            (
                ("target", "Target candle opens"),
                ("detected", "Candle detected"),
                ("started", "Analysis started"),
                ("finished", "Analysis finished"),
                ("scheduler", "Scheduler delay"),
                ("processing", "Processing time"),
                ("latency", "Data latency"),
            )
        ):
            grid.addWidget(label(caption, "small"), r, 0)
            value = ElidedLabel(fmt.DASH)
            self._timing[key] = value
            grid.addWidget(value, r, 1)
        grid.setColumnStretch(1, 1)
        timing = Card(margins=14, spacing=6)
        timing.body.addWidget(label("Timing of this analysis", "h2"))
        timing.body.addLayout(grid)

        right = QVBoxLayout()
        right.setSpacing(12)
        right.addWidget(regime)
        right.addWidget(timing)
        right.addStretch(1)
        middle = QHBoxLayout()
        middle.setSpacing(12)
        middle.addWidget(strategies, 3)
        middle.addLayout(right, 2)
        root.addLayout(middle)

        # ---- recent rejections (from the database)
        self.rejection_table = make_table(
            ["Evaluated (UTC)", "Strategy", "Direction", "Raw score", "Rejected because"],
            stretch_last=True,
        )
        self.rejection_note = label(NO_REJECTIONS, "muted", wrap=True)
        rejections = Card(margins=14, spacing=6)
        rejections.body.addWidget(label("Recent candidates that did not become a signal", "h2"))
        rejections.body.addWidget(
            label(
                "Kept so you can see why this instrument was quiet. A candidate must pass all ten "
                "validation layers before it is published.",
                "small",
                wrap=True,
            )
        )
        self.rejection_table.hide()  # shown once there is something to list
        rejections.body.addWidget(self.rejection_table)
        rejections.body.addWidget(self.rejection_note)
        root.addWidget(rejections)
        root.addStretch(1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(REFRESH_DEBOUNCE_MS)
        self._debounce.timeout.connect(self.refresh_rejections)
        self.symbol_combo.currentTextChanged.connect(self._on_symbol_changed)
        self._render(None)

    # ------------------------------------------------------------------ public
    @property
    def symbol(self) -> str:
        return self.symbol_combo.currentText()

    def select_symbol(self, symbol: str) -> None:
        index = self.symbol_combo.findText(symbol)
        if index >= 0:
            self.symbol_combo.setCurrentIndex(index)

    def set_palette(self, palette: Palette) -> None:
        self._palette = palette
        self._render(self._latest.get(self.symbol))

    def apply_analysis(self, event: AnalysisCompleted) -> None:
        self._latest[event.symbol] = event
        if event.symbol == self.symbol:
            self._render(event)
            self._debounce.start()

    def strategy_rows(self) -> list[tuple[str, str, str]]:
        return [
            (self._cell(self.strategy_table, r, 0), self._cell(self.strategy_table, r, 1), self._cell(self.strategy_table, r, 2))
            for r in range(self.strategy_table.rowCount())
        ]  # fmt: skip

    def rejection_rows(self) -> list[list[str]]:
        table = self.rejection_table
        return [
            [self._cell(table, r, c) for c in range(table.columnCount())]
            for r in range(table.rowCount())
        ]

    def timing_text(self, key: str) -> str:
        return self._timing[key].full_text()

    @staticmethod
    def _cell(table: QTableWidget, row: int, column: int) -> str:
        item = table.item(row, column)
        return "" if item is None else item.text()

    # ------------------------------------------------------------------ rejections (database)
    def refresh_rejections(self) -> None:
        db, symbol = self._db, self.symbol
        self._runner.submit(
            f"live-rejections-{symbol}",
            lambda: CandidateRepository(db).recent(
                REJECTION_LIMIT, rejected_only=True, symbol=symbol
            ),
            lambda rows: self._apply_rejections(symbol, rows),
        )

    def _apply_rejections(self, symbol: str, rows: object) -> None:
        if symbol != self.symbol or not isinstance(rows, list):
            return  # the user switched instrument while the query ran
        table = self.rejection_table
        table.setRowCount(len(rows))
        for r, rec in enumerate(rows):
            reasons = self._reasons(rec)
            cells = [
                str(rec["evaluated_at_utc"])[11:19],
                fmt.strategy_name(str(rec["strategy_id"])),
                str(rec["direction"]),
                f"{float(rec['raw_score']):.2f}",
                reasons[0] if reasons else "rejected",
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip("\n".join(reasons) if c == 4 and reasons else text)
                table.setItem(r, c, item)
        size_table_to_rows(table, max_rows=REJECTION_LIMIT)
        table.setVisible(bool(rows))
        self.rejection_note.setVisible(not rows)

    @staticmethod
    def _reasons(record: dict[str, Any]) -> list[str]:
        try:
            parsed = json.loads(record.get("rejection_reasons") or "[]")
        except (TypeError, ValueError):
            return []
        return [str(x) for x in parsed] if isinstance(parsed, list) else []

    # ------------------------------------------------------------------ rendering
    def _on_symbol_changed(self, symbol: str) -> None:
        self._render(self._latest.get(symbol))
        self.refresh_rejections()

    def _set_verdict(self, text: str, tone: str) -> None:
        self.verdict_chip.setText(text)
        self.verdict_chip.setProperty("tone", tone)
        repolish(self.verdict_chip)

    def _render(self, event: AnalysisCompleted | None) -> None:
        if event is None:
            self._set_verdict("NO ANALYSIS YET", "neutral")
            self.reasons.setText(NO_ANALYSIS)
            self.target_label.setText("")
            self.regime_line.setText(fmt.DASH)
            self.regime_reasons.setText("")
            self._fill_strategies(())
            self.funnel.setText("")
            for widget in self._timing.values():
                widget.set_full_text(fmt.DASH)
            return
        if event.published and event.direction is not None:
            score = f"   {event.quality_score:.2f}" if event.quality_score is not None else ""
            self._set_verdict(
                f"{fmt.direction_text(event.direction)}{score}",
                fmt.tone_for_direction(event.direction),
            )
            self.reasons.setText(f"{event.headline}\n{fmt.SCORE_TOOLTIP}")
        elif event.data_blocked:
            self._set_verdict("DATA BLOCKED", "warn")
            self.reasons.setText(
                bullets(event.note) or "Market data failed validation; no strategy was consulted."
            )
        else:
            self._set_verdict("NO SIGNAL", "neutral")
            self.reasons.setText(
                bullets(event.note) or event.headline or "No setup passed validation."
            )
        target = (
            fmt.fmt_utc(event.target_open_utc, date=True)
            if event.target_open_utc
            else "server clock unverified"
        )
        self.target_label.setText(
            f"Analysed for the candle opening {target} UTC" if event.target_open_utc else ""
        )
        score_text = (
            ""
            if event.regime_score is None
            else f"   (classification score {event.regime_score:.2f})"
        )
        self.regime_line.setText(
            f"{event.regime_detail or fmt.humanize(event.regime_label)}{score_text}"
        )
        self.regime_reasons.setText("\n".join(f"\u2022 {r}" for r in event.regime_reasons))
        self._fill_strategies(event.strategy_states)
        self.funnel.setText(
            f"{event.candidates_total} candidate(s) proposed, {event.rejected_count} rejected by the validation layers."
        )
        t = event.timing
        self._timing["target"].set_full_text(target + (" UTC" if event.target_open_utc else ""))
        self._timing["detected"].set_full_text(fmt.fmt_utc(t.candle_detected_utc) + " UTC")
        self._timing["started"].set_full_text(fmt.fmt_utc(t.started_utc) + " UTC")
        self._timing["finished"].set_full_text(fmt.fmt_utc(t.finished_utc) + " UTC")
        self._timing["scheduler"].set_full_text(fmt.fmt_ms(t.scheduler_delay_ms))
        self._timing["processing"].set_full_text(fmt.fmt_ms(t.processing_ms))
        self._timing["latency"].set_full_text(
            fmt.fmt_ms(t.data_latency_ms)
            if t.data_latency_ms is not None
            else "not measurable (clock unverified)"
        )

    def _fill_strategies(self, states: Iterable[StrategyStateView]) -> None:
        states = list(states)
        table = self.strategy_table
        table.setRowCount(len(states))
        for r, state in enumerate(states):
            status = QTableWidgetItem(fmt.humanize(state.status.value))
            status.setForeground(
                QBrush(QColor(tone_color(self._palette, fmt.tone_for_strategy(state.status))))
            )
            detail = QTableWidgetItem(state.reason)
            detail.setToolTip(state.reason)
            for c, item in enumerate(
                (QTableWidgetItem(fmt.strategy_name(state.strategy_id)), status, detail)
            ):
                table.setItem(r, c, item)
        table.resizeRowsToContents()
        size_table_to_rows(table, max_rows=8, min_rows=5)
