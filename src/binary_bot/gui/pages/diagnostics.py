"""Diagnostics: connection, server clock, scheduler/analysis timing, resources, recent events, export."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHeaderView,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import ConnectionState
from binary_bot.core.events import AnalysisCompleted, HealthReport, InstrumentSnapshot
from binary_bot.diagnostics.report import DiagnosticReport, write_report
from binary_bot.gui import formatting as fmt
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.widgets.common import (
    Card,
    ElidedLabel,
    MetricTile,
    Pill,
    hbox,
    label,
    make_table,
    size_table_to_rows,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    CandidateRepository,
    ConnectionEventRepository,
    OperationalEventRepository,
)
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot


@dataclass(frozen=True, slots=True)
class ReportExport:
    """How the page offers "Export diagnostics report": how to build one and where to suggest saving it."""

    build: Callable[[], DiagnosticReport]  # runs on a worker thread; only reads engine state
    folder: Path
    now: Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class RecentEvents:
    connection: list[dict[str, Any]]
    operational: list[dict[str, Any]]
    accepted: int
    rejected: int
    top_rejections: list[tuple[str, int]]


def load_events(db: Database) -> RecentEvents:
    candidates = CandidateRepository(db)
    counts = candidates.counts()
    return RecentEvents(
        connection=ConnectionEventRepository(db).recent(30),
        operational=OperationalEventRepository(db).recent(50),
        accepted=counts["accepted"],
        rejected=counts["rejected"],
        top_rejections=candidates.rejection_reason_counts(8),
    )


def _table(headers: list[str], stretch_last: bool = True) -> QTableWidget:
    return make_table(headers, stretch_last=stretch_last)


def _fill(table: QTableWidget, rows: list[list[str]], max_height_rows: int = 8) -> None:
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            table.setItem(r, c, item)
    size_table_to_rows(table, max_rows=max_height_rows)


def cell_text(table: QTableWidget, row: int, column: int) -> str:
    item = table.item(row, column)
    return "" if item is None else item.text()


EXPORT_HINT = (
    "Export a report to send to whoever helps you: connection, server clock, candle times and freshness, "
    "MetaTrader 5 call speed and per-pair health. It never contains your login, password, balance or other "
    "account data, and your Windows user name is removed from paths. It does name your broker's company "
    "and the terminal's folder, as MetaTrader 5 reports them."
)


class DiagnosticsPage(QWidget):
    retry_requested = Signal()
    events_loaded = (
        Signal()
    )  # the stored events (or the reason they could not be read) are on screen
    export_finished = Signal(str)  # the JSON report was written (its path)
    export_failed = Signal(str)  # why the report could not be written

    def __init__(
        self,
        db: Database,
        runner: BackgroundRunner,
        symbols: list[str],
        parent: QWidget | None = None,
        *,
        export: ReportExport,
    ) -> None:
        super().__init__(parent)
        self._db, self._runner = db, runner
        self._export = export
        self._exporting = False
        self._symbols = symbols
        self._last_analysis: dict[str, AnalysisCompleted] = {}
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # ---- connection
        self.connection_pill = Pill("MT5 disconnected", "neutral")
        self.connection_detail = label("", "muted", wrap=True, selectable=True)
        # shown only while there is something to say, e.g. the configured terminal path is not used
        self.connection_notice = label("", "banner", wrap=True, selectable=True)
        self.connection_notice.setVisible(False)
        self.terminal_label = ElidedLabel(fmt.DASH)
        self.attempt_label = label(fmt.DASH)
        self.retry_button = QPushButton("Retry connection now")
        self.retry_button.clicked.connect(self.retry_requested.emit)
        card = Card(margins=14, spacing=6)
        card.body.addLayout(
            hbox(label("MetaTrader 5 connection", "h2"), 1, self.connection_pill, self.retry_button)
        )
        card.body.addWidget(self.connection_detail)
        card.body.addWidget(self.connection_notice)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.addWidget(label("Terminal", "small"), 0, 0)
        grid.addWidget(self.terminal_label, 0, 1)
        grid.addWidget(label("Reconnect attempt", "small"), 1, 0)
        grid.addWidget(self.attempt_label, 1, 1)
        grid.setColumnStretch(1, 1)
        card.body.addLayout(grid)
        layout.addWidget(card)

        # ---- clock and timing
        self.tiles = {
            "clock": MetricTile("Server clock"),
            "offset": MetricTile("Server offset from UTC"),
            "skew": MetricTile("Estimated clock skew"),
            "scheduler": MetricTile("Scheduler delay (last analysis)"),
            "processing": MetricTile("Processing time (last analysis)"),
            "p50": MetricTile("Analysis time, median"),
            "p95": MetricTile("Analysis time, 95th percentile"),
            "mt5": MetricTile("MT5 response time"),
            "queue": MetricTile("Analysis queue"),
            "workers": MetricTile("Worker threads alive"),
            "cpu": MetricTile("CPU (this app)"),
            "memory": MetricTile("Memory (this app)"),
        }
        timing = Card(margins=14, spacing=8)
        timing.body.addWidget(label("Timing and resources", "h2"))
        timing.body.addWidget(
            label(
                "Candle timestamps come from MT5 and are authoritative. Delays below are measured, "
                "never assumed; a signal is rejected when it would be published too late.",
                "small",
                wrap=True,
            )
        )
        tile_grid = QGridLayout()
        tile_grid.setSpacing(8)
        for i, tile in enumerate(self.tiles.values()):
            tile_grid.addWidget(tile, i // 4, i % 4)
        for c in range(4):
            tile_grid.setColumnStretch(c, 1)
        timing.body.addLayout(tile_grid)
        self.health_messages = label("", "muted", wrap=True)
        timing.body.addWidget(self.health_messages)
        layout.addWidget(timing)

        # ---- instruments
        self.instrument_table = _table(["Instrument", "Health", "Data", "Detail"])
        inst = Card(margins=14, spacing=6)
        inst.body.addWidget(label("Instruments (monitored independently)", "h2"))
        inst.body.addWidget(self.instrument_table)
        layout.addWidget(inst)

        # ---- funnel
        self.funnel_label = label("", wrap=True)
        self.rejection_table = _table(
            ["Most frequent rejection reason", "Candidates"], stretch_last=False
        )
        self.rejection_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        funnel = Card(margins=14, spacing=6)
        funnel.body.addWidget(label("Why signals were not published", "h2"))
        funnel.body.addWidget(self.funnel_label)
        funnel.body.addWidget(self.rejection_table)
        layout.addWidget(funnel)

        # ---- events
        self.connection_events = _table(["Time (UTC)", "From", "To", "Why"])
        self.operational_events = _table(["Time (UTC)", "Severity", "Source", "Message"])
        self.refresh_button = QPushButton("Refresh events")
        self.refresh_button.clicked.connect(self.refresh)
        events = Card(margins=14, spacing=6)
        events.body.addLayout(hbox(label("Recent events", "h2"), 1, self.refresh_button))
        events.body.addWidget(label("Connection changes", "small"))
        events.body.addWidget(self.connection_events)
        events.body.addWidget(label("Warnings and errors", "small"))
        events.body.addWidget(self.operational_events)
        layout.addWidget(events)
        layout.addStretch(1)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(content)
        self.export_button = QPushButton("Export diagnostics report\u2026")
        self.export_button.setToolTip(EXPORT_HINT)
        self.export_button.clicked.connect(self._choose_export_file)
        self.export_pill = Pill("", "neutral")
        self.export_pill.setVisible(False)
        self.export_status = ElidedLabel("", "small")
        self.export_status.setVisible(False)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        outer.addLayout(hbox(label("Diagnostics", "title"), 1, self.export_button))
        outer.addWidget(label(EXPORT_HINT, "small", wrap=True))
        outer.addLayout(hbox(self.export_pill, self.export_status))
        outer.addWidget(area, 1)
        self._instrument_rows: dict[str, InstrumentSnapshot] = {}

    # ------------------------------------------------------------------ live updates
    def apply_connection(self, snap: ConnectionSnapshot) -> None:
        self.set_connection(
            snap.state, snap.detail or snap.reason, snap.terminal_path, snap.attempt, snap.notice
        )

    def set_connection(
        self,
        state: ConnectionState,
        detail: str,
        path: str | None,
        attempt: int = 0,
        notice: str = "",
    ) -> None:
        self.connection_pill.set_state(
            state.value.replace("_", " "), fmt.tone_for_connection(state)
        )
        self.connection_detail.setText(detail or fmt.DASH)
        self.connection_notice.setText(notice)
        self.connection_notice.setVisible(bool(notice))
        self.terminal_label.set_full_text(path or fmt.DASH)
        self.attempt_label.setText(str(attempt) if attempt else fmt.DASH)
        self.retry_button.setEnabled(state is not ConnectionState.CONNECTED)

    def apply_clock(self, diag: ClockDiagnostics) -> None:
        self.tiles["clock"].set_value(diag.status.value.replace("_", " ").title(), fmt.tone_for_clock(diag.status),
                                      "; ".join(diag.warnings))  # fmt: skip
        self.tiles["offset"].set_value(
            fmt.fmt_offset(diag.server_offset_seconds),
            hint=f"{diag.sample_count} fresh tick sample(s)",
        )
        self.tiles["skew"].set_value(
            fmt.fmt_ms(diag.skew_ms) if diag.skew_ms is not None else fmt.DASH
        )

    def apply_analysis(self, event: AnalysisCompleted) -> None:
        self._last_analysis[event.symbol] = event
        self.tiles["scheduler"].set_value(
            fmt.fmt_ms(event.timing.scheduler_delay_ms), hint=event.symbol
        )
        self.tiles["processing"].set_value(
            fmt.fmt_ms(event.timing.processing_ms), hint=event.symbol
        )

    def apply_health(self, report: HealthReport) -> None:
        self.tiles["p50"].set_value(fmt.fmt_ms(report.analysis_ms_p50))
        self.tiles["p95"].set_value(fmt.fmt_ms(report.analysis_ms_p95))
        self.tiles["mt5"].set_value(fmt.fmt_ms(report.mt5_response_ms))
        full = report.queue_depth >= report.queue_capacity > 0
        self.tiles["queue"].set_value(
            f"{report.queue_depth} / {report.queue_capacity}", "bad" if full else ""
        )
        dead = report.workers_alive < report.workers_expected
        self.tiles["workers"].set_value(
            f"{report.workers_alive} / {report.workers_expected}", "bad" if dead else ""
        )
        self.tiles["cpu"].set_value(f"{report.cpu_percent:.0f}%")
        self.tiles["memory"].set_value(
            f"{report.rss_mb:.0f} MB", hint=f"{report.thread_count} threads"
        )
        self.health_messages.setText("\n".join(f"\u2022 {m}" for m in report.messages))
        self.health_messages.setVisible(bool(report.messages))

    def apply_instruments(self, snapshots: Mapping[str, InstrumentSnapshot]) -> None:
        self._instrument_rows = dict(snapshots)
        order = [s for s in self._symbols if s in snapshots] + [
            s for s in snapshots if s not in self._symbols
        ]
        _fill(
            self.instrument_table,
            [
                [
                    s, snapshots[s].health.value, snapshots[s].data_status.value.replace("_", " "),
                    snapshots[s].health_detail or snapshots[s].data_status_detail,
                ]
                for s in order
            ],
        )  # fmt: skip

    def apply_instrument(self, snap: InstrumentSnapshot) -> None:
        merged = dict(self._instrument_rows)
        merged[snap.symbol] = snap
        self.apply_instruments(merged)

    # ------------------------------------------------------------------ stored events
    def refresh(self) -> None:
        db = self._db
        self._runner.submit(
            "diagnostics", lambda: load_events(db), self._apply_events, self._on_events_error
        )

    def _on_events_error(self, exc: Exception) -> None:
        self.funnel_label.setText(f"Could not read the stored events: {exc}")
        self.events_loaded.emit()

    def _apply_events(self, data: object) -> None:
        if not isinstance(data, RecentEvents):
            return
        _fill(
            self.connection_events,
            [
                [str(r["occurred_at_utc"])[:19].replace("T", " "), r["old_state"], r["new_state"], r["detail"] or r["reason"]]
                for r in data.connection
            ],
        )  # fmt: skip
        _fill(
            self.operational_events,
            [
                [str(r["occurred_at_utc"])[:19].replace("T", " "), r["severity"], r["source"] + (f" / {r['symbol']}" if r["symbol"] else ""), r["message"]]
                for r in data.operational
            ],
        )  # fmt: skip
        total = data.accepted + data.rejected
        self.funnel_label.setText(
            "No candidate has been evaluated yet."
            if total == 0
            else f"{total} candidate(s) evaluated since the retention window began: {data.accepted} passed every layer, "
            f"{data.rejected} were rejected. Rejected candidates are kept so you can see why."
        )
        _fill(self.rejection_table, [[reason, str(n)] for reason, n in data.top_rejections])
        self.events_loaded.emit()

    # ------------------------------------------------------------------ export
    def _choose_export_file(self) -> None:
        stamp = self._export.now().strftime("%Y%m%dT%H%M%SZ")
        suggested = self._export.folder / f"diagnostics-{stamp}.json"
        name, _ = QFileDialog.getSaveFileName(
            self, "Export diagnostics report", str(suggested), "Diagnostics report (*.json)"
        )
        if name:
            self.export_report(Path(name))

    def export_report(self, path: Path) -> None:
        """Build the report and write it (JSON and text) on a worker thread; the window stays usable."""
        if self._exporting:
            return
        self._exporting = True
        self.export_button.setEnabled(False)
        self._show_export_status("", "Building the report\u2026", "info")
        build = self._export.build
        self._runner.submit(
            "diagnostics-export",
            lambda: write_report(build(), path),
            self._export_done,
            self._export_error,
        )

    def _export_done(self, written: tuple[Path, Path]) -> None:
        json_path, text_path = written
        self._finish_export()
        self._show_export_status(
            "Saved", f"{json_path}  (and {text_path.name} next to it)", "ok", tooltip=str(json_path)
        )
        self.export_finished.emit(str(json_path))

    def _export_error(self, exc: Exception) -> None:
        self._finish_export()
        reason = str(exc) or type(exc).__name__
        self._show_export_status("Not saved", f"The report could not be written: {reason}", "bad")
        self.export_failed.emit(reason)

    def _finish_export(self) -> None:
        self._exporting = False
        self.export_button.setEnabled(True)

    def _show_export_status(
        self, pill: str, text: str, tone: str, tooltip: str | None = None
    ) -> None:
        self.export_pill.set_state(pill, tone)
        self.export_pill.setVisible(bool(pill))
        self.export_status.set_full_text(text, tooltip)
        self.export_status.setVisible(True)

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self.refresh()
