"""One card per instrument: live quote, current verdict (CALL / PUT / NO SIGNAL) and data health."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QGridLayout, QWidget

from binary_bot.core.clock import Clock
from binary_bot.core.enums import InstrumentPhase
from binary_bot.core.events import AnalysisCompleted, InstrumentSnapshot, SignalOutcomeResolved
from binary_bot.core.models import Signal as SignalModel
from binary_bot.gui import formatting as fmt
from binary_bot.gui.styles.theme import repolish, set_tone
from binary_bot.gui.widgets.common import Card, ElidedLabel, Pill, hbox, label

NO_SIGNAL = "NO SIGNAL"
#: Phases in which the instrument cannot currently give a verdict: the card says so instead.
_OVERRIDING = {
    InstrumentPhase.INACTIVE: ("INACTIVE", "neutral", "Not connected to a broker symbol yet."),
    InstrumentPhase.LOADING_HISTORY: (
        "LOADING HISTORY",
        "info",
        "Reading M1 history from MetaTrader 5.",
    ),
    InstrumentPhase.DATA_BLOCKED: ("DATA BLOCKED", "warn", "Market data failed validation."),
}
_IDLE = {
    InstrumentPhase.WAITING_FOR_CANDLE: (
        "WAITING",
        "neutral",
        "Waiting for the next candle to close.",
    ),
    InstrumentPhase.ANALYZING: ("ANALYZING", "info", "Analysing the candle that just closed."),
    InstrumentPhase.NO_SIGNAL: (NO_SIGNAL, "neutral", ""),
    InstrumentPhase.SIGNAL: ("SIGNAL", "info", ""),
}


class InstrumentCard(Card):
    """Shows the latest state of one instrument; all updates arrive as already-built events."""

    activated = Signal(str)  # symbol: the user clicked the card

    def __init__(self, symbol: str, clock: Clock, parent: QWidget | None = None) -> None:
        super().__init__(parent, margins=12, spacing=5)
        self.symbol = symbol
        self._clock = clock
        self._phase = InstrumentPhase.INACTIVE
        self._verdict: tuple[str, str] | None = None  # (chip text, tone) of the latest analysis
        self._verdict_headline = ""
        self._data_detail = ""
        self._active: tuple[str, datetime] | None = None  # (signal id, expiry moment UTC)
        self._last_signal_id: str | None = None
        self._last_signal_text = ""
        self.setMinimumWidth(196)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName(f"card_{symbol}")
        self.setAccessibleName(f"{symbol} instrument card")
        self.setToolTip("Click to open the live analysis of this instrument.")

        self.symbol_label = label(symbol, "symbol")
        self.health_pill = Pill("WAITING", "neutral")
        self.body.addLayout(hbox(self.symbol_label, 1, self.health_pill))
        self.broker_label = ElidedLabel("not mapped yet", "small")
        self.body.addWidget(self.broker_label)

        self.bid_label = label(fmt.DASH, "price")
        self.ask_label = label(fmt.DASH, "price")
        self.spread_label = label("", "small")
        quote = QGridLayout()
        quote.setContentsMargins(0, 2, 0, 0)
        quote.setHorizontalSpacing(8)
        quote.setVerticalSpacing(0)
        quote.addWidget(label("Bid", "small"), 0, 0)
        quote.addWidget(label("Ask", "small"), 0, 1)
        quote.addWidget(self.bid_label, 1, 0)
        quote.addWidget(self.ask_label, 1, 1)
        quote.addWidget(self.spread_label, 2, 0, 1, 2)
        quote.setColumnStretch(0, 1)
        quote.setColumnStretch(1, 1)
        self.body.addLayout(quote)

        self.chip = label(NO_SIGNAL, "chip")
        self.chip.setProperty("tone", "neutral")
        self.chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.addWidget(self.chip)
        self.headline = ElidedLabel("Waiting for the first candle.", "small")
        self.body.addWidget(self.headline)
        self.countdown_label = label("", "small")
        self.countdown_label.hide()
        self.body.addWidget(self.countdown_label)

        grid = QGridLayout()
        grid.setContentsMargins(0, 4, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self.regime_label = ElidedLabel(fmt.DASH)
        self.data_pill = Pill("PENDING", "neutral")
        self.tick_label = ElidedLabel(fmt.DASH)
        self.candle_label = ElidedLabel(fmt.DASH)
        self.last_signal_label = ElidedLabel("none yet")
        rows: list[tuple[str, QWidget]] = [
            ("Regime", self.regime_label),
            ("Data", self.data_pill),
            ("Tick", self.tick_label),
            ("Candle", self.candle_label),
            ("Signal", self.last_signal_label),
        ]
        for r, (caption, widget) in enumerate(rows):
            grid.addWidget(label(caption, "small"), r, 0)
            align = (
                Qt.AlignmentFlag.AlignLeft
                if isinstance(widget, Pill)
                else Qt.AlignmentFlag.AlignVCenter
            )
            grid.addWidget(widget, r, 1, align)
        grid.setColumnStretch(1, 1)
        self.body.addLayout(grid)
        self.body.addStretch(1)
        self._render_chip()

    # ------------------------------------------------------------------ interaction
    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(self.symbol)
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------ updates
    def apply_snapshot(self, snap: InstrumentSnapshot) -> None:
        self.broker_label.set_full_text(
            "not mapped to a broker symbol"
            if snap.broker_symbol is None
            else f"{snap.broker_symbol}  \u00b7  {snap.digits} digits"
        )
        self.bid_label.setText(fmt.fmt_price(snap.bid, snap.digits))
        self.ask_label.setText(fmt.fmt_price(snap.ask, snap.digits))
        spread = fmt.fmt_spread_points(snap.bid, snap.ask, snap.digits)
        self.spread_label.setText("" if spread == fmt.DASH else f"Spread {spread}")
        regime = fmt.humanize(snap.regime_label) if snap.regime_label != "n/a" else fmt.DASH
        self.regime_label.set_full_text(regime)
        self.data_pill.set_state(
            snap.data_status.value.replace("_", " "),
            fmt.tone_for_data(snap.data_status),
            snap.data_status_detail,
        )
        self._data_detail = snap.data_status_detail
        self.tick_label.set_full_text(
            fmt.DASH
            if snap.tick_age_seconds is None
            else f"{fmt.fmt_age(snap.tick_age_seconds)} ago"
        )
        if snap.last_closed_candle_utc is not None:
            self.candle_label.set_full_text(f"{fmt.fmt_utc(snap.last_closed_candle_utc)} UTC")
        else:
            self.candle_label.set_full_text(fmt.DASH)
        self.health_pill.set_state(
            snap.health.value, fmt.tone_for_health(snap.health), snap.health_detail
        )
        if self._last_signal_id is None:
            self.last_signal_label.set_full_text(snap.last_signal)
        try:
            phase = InstrumentPhase(snap.analysis_state)
        except ValueError:
            phase = InstrumentPhase.INACTIVE
        if phase in (InstrumentPhase.INACTIVE, InstrumentPhase.LOADING_HISTORY):
            self._verdict, self._active = None, None  # a stale verdict must not outlive the binding
        self._phase = phase
        self._render_chip()

    def apply_analysis(self, event: AnalysisCompleted) -> None:
        """A finished analysis. For a published signal :meth:`apply_signal` adds countdown and details."""
        if event.data_blocked:
            self._phase = InstrumentPhase.DATA_BLOCKED
        elif self._phase is InstrumentPhase.DATA_BLOCKED:
            self._phase = InstrumentPhase.NO_SIGNAL
        self._active = None
        if event.published and event.direction is not None:
            score = "" if event.quality_score is None else f"   {event.quality_score:.2f}"
            self._phase = InstrumentPhase.SIGNAL
            self._verdict = (
                f"{fmt.direction_text(event.direction)}{score}",
                fmt.tone_for_direction(event.direction),
            )
            self._verdict_headline = event.headline
        else:
            self._verdict = (NO_SIGNAL, "neutral")
            self._verdict_headline = fmt.reason_text(event.headline) or NO_SIGNAL
        self._render_chip(tooltip=event.note or event.headline)

    def apply_signal(self, signal: SignalModel) -> None:
        self._phase = InstrumentPhase.SIGNAL
        self._verdict = (
            f"{fmt.direction_text(signal.direction)}   {signal.signal_quality_score:.2f}",
            fmt.tone_for_direction(signal.direction),
        )
        strategies = ", ".join(fmt.strategy_name(s) for s in signal.contributing_strategies)
        self._verdict_headline = f"Quality score, not a win probability. {strategies}"
        expiry = fmt.expiry_moment(signal.target_candle_open_utc, signal.expiry_seconds)
        self._active = None if expiry is None else (signal.signal_id, expiry)
        self._last_signal_id = signal.signal_id
        self._last_signal_text = (
            f"{signal.direction.value} {signal.signal_quality_score:.2f} "
            f"{fmt.fmt_utc(signal.generated_at_utc)}"
        )
        self.last_signal_label.set_full_text(self._last_signal_text)
        self._render_chip(tooltip=signal.explanation)
        self.tick(self._clock.now_utc())

    def apply_outcome(self, event: SignalOutcomeResolved) -> None:
        if event.outcome.signal_id != self._last_signal_id:
            return
        text = f"{self._last_signal_text} \u2192 {fmt.outcome_text(event.outcome.result)}"
        self.last_signal_label.set_full_text(text, f"{text}\n{fmt.PROXY_NOTE}")

    def tick(self, now: datetime) -> None:
        """Once a second: update the expiry countdown of the active signal."""
        if self._active is None:
            self.countdown_label.hide()
            return
        remaining = fmt.seconds_until(self._active[1], now)
        if remaining > 0:
            self.countdown_label.setText(f"Expires in {fmt.fmt_countdown(remaining)}")
        else:
            self.countdown_label.setText("Expired - awaiting proxy settlement")
        self.countdown_label.show()

    # ------------------------------------------------------------------ presentation
    def _render_chip(self, tooltip: str = "") -> None:
        if self._phase in _OVERRIDING:
            text, tone, headline = _OVERRIDING[self._phase]
            if self._phase is InstrumentPhase.DATA_BLOCKED and self._data_detail:
                headline = self._data_detail
        elif self._verdict is not None:
            (text, tone), headline = self._verdict, self._verdict_headline
        else:
            text, tone, headline = _IDLE.get(self._phase, (NO_SIGNAL, "neutral", ""))
        self.chip.setText(text)
        self.chip.setProperty("tone", tone)
        repolish(self.chip)
        set_tone(self, tone if tone in ("call", "put") else "")
        self.headline.set_full_text(headline, tooltip or headline)
        if self._active is None:
            self.countdown_label.hide()

    @property
    def chip_text(self) -> str:
        return self.chip.text()

    @property
    def chip_tone(self) -> str:
        return str(self.chip.property("tone"))
