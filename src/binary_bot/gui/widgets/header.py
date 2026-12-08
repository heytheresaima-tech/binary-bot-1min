"""Top bar: product name, MT5 connection, engine state, server-clock status, UTC and local time."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QPushButton, QWidget

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import ClockStatus, ConnectionState, EngineState
from binary_bot.gui import formatting as fmt
from binary_bot.gui.widgets.common import Pill, label

_ENGINE_TEXT = {
    EngineState.STOPPED: "Engine stopped",
    EngineState.STARTING: "Engine starting",
    EngineState.WAITING_FOR_MT5: "Waiting for MT5",
    EngineState.RUNNING: "Engine running",
    EngineState.DEGRADED: "Engine degraded",
    EngineState.STOPPING: "Engine stopping",
    EngineState.ERROR: "Engine error",
}

_CLOCK_TEXT = {
    ClockStatus.VERIFIED: "Clock verified",
    ClockStatus.DRIFT_WARNING: "Clock drift warning",
    ClockStatus.DRIFT_EXCESSIVE: "Clock drift excessive",
    ClockStatus.UNVERIFIED: "Clock unverified",
}


class HeaderBar(QFrame):
    retry_requested = Signal()

    def __init__(self, version: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("header")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.setSpacing(10)

        self.title = label("Binary Bot 1 Min", "title")
        self.subtitle = label(
            f"v{version}  \u00b7  manual signal analysis, no automatic trading", "small"
        )
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)
        layout.addStretch(1)

        self.connection_pill = Pill("MT5 disconnected", "neutral")
        self.engine_pill = Pill("Engine stopped", "neutral")
        self.clock_pill = Pill("Clock unverified", "neutral")
        self.retry_button = QPushButton("Retry connection")
        self.retry_button.setProperty("role", "primary")
        self.retry_button.setToolTip("Try to reach MetaTrader 5 again right now.")
        self.retry_button.clicked.connect(self.retry_requested.emit)
        self.retry_button.hide()
        self.utc_label = label("UTC --:--:--", "mono")
        self.local_label = label("Local --:--:--", "mono")
        for widget in (
            self.connection_pill, self.engine_pill, self.clock_pill, self.retry_button,
            self.utc_label, self.local_label,
        ):  # fmt: skip
            layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_connection(
        self, state: ConnectionState, detail: str = "", path: str | None = None
    ) -> None:
        tooltip = detail + (f"\nTerminal: {path}" if path else "")
        self.connection_pill.set_state(
            f"MT5 {state.value.replace('_', ' ').lower()}",
            fmt.tone_for_connection(state),
            tooltip.strip(),
        )
        self.retry_button.setVisible(state is ConnectionState.ERROR)

    def set_engine(self, state: EngineState, message: str = "") -> None:
        self.engine_pill.set_state(_ENGINE_TEXT[state], fmt.tone_for_engine(state), message)

    def set_clock(self, diag: ClockDiagnostics) -> None:
        text = _CLOCK_TEXT[diag.status]
        if diag.server_offset_seconds is not None:
            text += f"  \u00b7  server {fmt.fmt_offset(diag.server_offset_seconds)}"
        tip = [f"{diag.sample_count} fresh tick sample(s)"]
        if diag.skew_ms is not None:
            tip.append(f"estimated skew {diag.skew_ms:.0f} ms")
        tip.extend(diag.warnings)
        self.clock_pill.set_state(text, fmt.tone_for_clock(diag.status), "\n".join(tip))

    def tick(self, now_utc: datetime) -> None:
        self.utc_label.setText(f"UTC {fmt.fmt_utc(now_utc)}")
        self.local_label.setText(f"Local {fmt.fmt_local(now_utc)}")
