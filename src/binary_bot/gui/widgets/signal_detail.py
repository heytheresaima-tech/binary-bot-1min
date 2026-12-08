"""Everything known about one signal: why it was published, what it rests on, how it turned out."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QGridLayout, QLabel, QPushButton, QWidget

from binary_bot.core.models import Signal, SignalOutcome
from binary_bot.gui import formatting as fmt
from binary_bot.gui.styles.theme import repolish
from binary_bot.gui.widgets.common import Card, EmptyState, label

EMPTY_TEXT = "Select a signal to see its evidence."


class SignalDetailView(Card):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, margins=14, spacing=8)
        self._signal: Signal | None = None
        self.empty = EmptyState(EMPTY_TEXT)
        self.body.addWidget(self.empty)

        self.content = QWidget()
        grid = QGridLayout(self.content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        self.chip = label("", "chip")
        self.chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        grid.addWidget(self.chip, 0, 0, 1, 2)
        self._fields: dict[str, QLabel] = {}
        self._grid = grid
        self._next_row = 1
        for key, caption in (
            ("symbol", "Instrument"),
            ("score", "Score"),
            ("target", "Target candle (UTC)"),
            ("generated", "Generated"),
            ("published", "Published"),
            ("latency", "Publication latency"),
            ("clock", "Server clock"),
            ("strategies", "Strategies"),
            ("regime", "Market regime"),
            ("outcome", "Outcome"),
            ("id", "Signal ID"),
        ):
            self._add_field(key, caption)
        self.id_copy = QPushButton("Copy ID")
        self.id_copy.setProperty("role", "link")
        self.id_copy.clicked.connect(self._copy_id)
        grid.addWidget(self.id_copy, self._next_row - 1, 2)
        self.explanation = label("", "muted", wrap=True, selectable=True)
        self.passed = label("", "muted", wrap=True, selectable=True)
        self.components = label("", "muted", wrap=True, selectable=True)
        for caption, widget in (
            ("Why", self.explanation),
            ("Filters passed", self.passed),
            ("Score components", self.components),
        ):
            grid.addWidget(label(caption, "small"), self._next_row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(widget, self._next_row, 1, 1, 2)
            self._next_row += 1
        self.proxy_note = label(f"Outcome: {fmt.PROXY_NOTE}.", "banner", wrap=True)
        grid.addWidget(self.proxy_note, self._next_row, 0, 1, 3)
        self.body.addWidget(self.content)
        self.content.hide()

    def _add_field(self, key: str, caption: str) -> None:
        widget = label("", selectable=True, wrap=True)
        self._fields[key] = widget
        self._grid.addWidget(label(caption, "small"), self._next_row, 0, Qt.AlignmentFlag.AlignTop)
        self._grid.addWidget(widget, self._next_row, 1)
        self._next_row += 1

    def _set(self, key: str, text: str) -> None:
        self._fields[key].setText(text)

    @property
    def signal_id(self) -> str | None:
        return None if self._signal is None else self._signal.signal_id

    def field_text(self, key: str) -> str:
        return self._fields[key].text()

    def clear(self) -> None:
        self._signal = None
        self.content.hide()
        self.empty.show()

    def show_signal(self, signal: Signal, outcome: SignalOutcome | None) -> None:
        self._signal = signal
        self.empty.hide()
        self.content.show()
        self.chip.setText(fmt.direction_text(signal.direction))
        self.chip.setProperty("tone", fmt.tone_for_direction(signal.direction))
        repolish(self.chip)
        self._set(
            "symbol",
            f"{signal.symbol}  ({signal.broker_symbol}),  M1, {signal.expiry_seconds} s expiry",
        )
        self._set("score", f"{signal.signal_quality_score:.2f}   \u2014   {fmt.SCORE_TOOLTIP}")
        self._set("target", fmt.fmt_utc(signal.target_candle_open_utc, date=True))
        self._set(
            "generated",
            f"{fmt.fmt_utc(signal.generated_at_utc, date=True)} UTC  /  "
            f"{fmt.fmt_local(signal.generated_at_local, date=True)} local",
        )
        self._set("published", fmt.fmt_utc(signal.published_at_utc, date=True))
        self._set(
            "latency", fmt.fmt_ms(signal.publication_latency_ms) + " after the target candle opened"
        )
        self._set(
            "clock", f"{signal.clock_status}, offset {fmt.fmt_offset(signal.server_offset_seconds)}"
        )
        self._set(
            "strategies", ", ".join(fmt.strategy_name(s) for s in signal.contributing_strategies)
        )
        self._set("regime", signal.market_regime)
        self._set("id", signal.signal_id)
        if outcome is None:
            self._set("outcome", "Pending - settled one minute after the target candle opens")
        else:
            text = fmt.outcome_text(outcome.result)
            if outcome.entry_price is not None and outcome.expiry_price is not None:
                text += (
                    f"   entry {outcome.entry_price:.5g} \u2192 expiry {outcome.expiry_price:.5g}"
                )
            self._set("outcome", text + (f"\n{outcome.note}" if outcome.note else ""))
        self.explanation.setText(signal.explanation)
        self.passed.setText(", ".join(signal.passed_filters) or fmt.DASH)
        parts = [
            f"{name.replace('_', ' ')} {value:.2f}"
            for name, value in signal.quality_components.items()
            if value is not None
        ]
        self.components.setText("; ".join(parts) or fmt.DASH)

    def _copy_id(self) -> None:
        if self._signal is not None:
            QApplication.clipboard().setText(self._signal.signal_id)
