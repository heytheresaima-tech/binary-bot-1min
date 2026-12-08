"""The application window: header, navigation, pages, footer and the wiring of live events."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QByteArray, QTimer
from PySide6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QMainWindow,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from binary_bot.configuration.settings import AppSettings
from binary_bot.core.events import (
    AnalysisCompleted,
    ConnectionStateChanged,
    EngineStateChanged,
    ErrorOccurred,
    InstrumentSnapshot,
    SignalOutcomeResolved,
)
from binary_bot.core.models import Signal as SignalModel
from binary_bot.diagnostics.report import DiagnosticReport, build_report
from binary_bot.gui import formatting as fmt
from binary_bot.gui.app_context import AppContext
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.bridge import EventBridge
from binary_bot.gui.pages.analytics import AnalyticsPage
from binary_bot.gui.pages.dashboard import DashboardPage
from binary_bot.gui.pages.diagnostics import DiagnosticsPage, ReportExport
from binary_bot.gui.pages.history import HistoryPage, fetch_rows
from binary_bot.gui.pages.live_analysis import LiveAnalysisPage
from binary_bot.gui.pages.settings import SettingsPage
from binary_bot.gui.styles.theme import apply_appearance, palette_for
from binary_bot.gui.widgets.common import Pill, label
from binary_bot.gui.widgets.header import HeaderBar
from binary_bot.gui.widgets.startup_panel import StartupPanel
from binary_bot.infrastructure.database.repositories import SignalQuery, UiStateRepository

_log = logging.getLogger("binary_bot.gui")

PAGES: tuple[tuple[str, str], ...] = (
    ("dashboard", "Dashboard"),
    ("analysis", "Live analysis"),
    ("history", "History"),
    ("analytics", "Analytics"),
    ("diagnostics", "Diagnostics"),
    ("settings", "Settings"),
)
GEOMETRY_KEY = "window.geometry"
PAGE_KEY = "window.page"
FOOTER_DEFAULT = (
    "Manual-trading aid only: Binary Bot never places orders and has no connection to any broker."
)


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, bridge: EventBridge, runner: BackgroundRunner) -> None:
        super().__init__()
        self.ctx = ctx
        self._bridge = bridge
        self._runner = runner
        self._ui_state = UiStateRepository(ctx.db)
        self._closing = False
        self._close_done = False
        self.setWindowTitle(f"Binary Bot 1 Min  {ctx.version}")
        self.setMinimumSize(980, 640)
        self.resize(1360, 860)

        symbols = list(ctx.settings.market.instruments)
        self.symbols = symbols
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.header = HeaderBar(ctx.version)
        outer.addWidget(self.header)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        outer.addLayout(body, 1)

        self.dashboard = DashboardPage(symbols, ctx.clock, feed_rows=ctx.settings.ui.feed_max_rows)
        self.analysis = LiveAnalysisPage(ctx.db, runner, symbols)
        self.history = HistoryPage(ctx.db, runner, symbols, ctx.clock)
        self.analytics = AnalyticsPage(
            ctx.db, runner, symbols, lambda: self.ctx.settings.settlement, ctx.clock
        )
        self.diagnostics = DiagnosticsPage(ctx.db, runner, symbols, export=self._report_export())
        self.settings_page = SettingsPage(ctx.settings_store, ctx.settings)
        self.pages: dict[str, QWidget] = {
            "dashboard": self.dashboard,
            "analysis": self.analysis,
            "history": self.history,
            "analytics": self.analytics,
            "diagnostics": self.diagnostics,
            "settings": self.settings_page,
        }
        self.stack = QStackedWidget()
        for key, _ in PAGES:
            self.stack.addWidget(self.pages[key])

        self.sidebar = self._build_sidebar()
        body.addWidget(self.sidebar)
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.startup = StartupPanel()
        panel_holder = QWidget()
        holder_layout = QVBoxLayout(panel_holder)
        holder_layout.setContentsMargins(18, 10, 18, 0)
        holder_layout.addWidget(self.startup)
        right.addWidget(panel_holder)
        right.addWidget(self.stack, 1)
        body.addLayout(right, 1)
        outer.addWidget(self._build_footer())

        self._wire()
        self._populate_initial()
        self._restore_state()

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._tick)
        self._clock_timer.start()
        self._tick()

    # ------------------------------------------------------------------ construction
    def _report_export(self) -> ReportExport:
        """What the Diagnostics page needs to export a report: built from the live engine on demand."""
        ctx = self.ctx

        def build() -> DiagnosticReport:
            return build_report(
                ctx.engine.diagnostics_inputs(mode="interactive window"),
                ctx.clock.now_utc(),
                application=ctx.application_info,
                notes=["exported from the Diagnostics page of the running window"],
            )

        return ReportExport(build=build, folder=ctx.paths.reports_dir, now=ctx.clock.now_utc)

    def _build_sidebar(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("sidebar")
        frame.setFixedWidth(176)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(10, 14, 10, 14)
        layout.setSpacing(4)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        for index, (key, title) in enumerate(PAGES):
            button = QPushButton(title)
            button.setProperty("role", "nav")
            button.setCheckable(True)
            button.setAccessibleName(f"Open {title}")
            button.setToolTip(f"{title}  (Ctrl+{index + 1})")
            button.clicked.connect(partial(self._on_nav_clicked, index))
            self.nav_group.addButton(button, index)
            self.nav_buttons[key] = button
            layout.addWidget(button)
            self._shortcut(f"Ctrl+{index + 1}", partial(self.show_page_index, index))
        layout.addStretch(1)
        layout.addWidget(label("Quality scores are not\nwin probabilities.", "small"))
        return frame

    def _on_nav_clicked(self, index: int, _checked: bool = False) -> None:
        self.show_page_index(index)

    def _shortcut(self, keys: str, handler: Callable[[], None]) -> None:
        shortcut = QShortcut(QKeySequence(keys), self)
        shortcut.activated.connect(handler)

    def _build_footer(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("footer")
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(18, 6, 18, 6)
        self.footer_label = label(FOOTER_DEFAULT, "small", wrap=False)
        self.alert_pill = Pill("", "neutral")
        self.alert_pill.hide()
        layout.addWidget(self.footer_label, 1)
        layout.addWidget(self.alert_pill)
        return frame

    def _wire(self) -> None:
        b = self._bridge
        b.startup_progress.connect(self.startup.apply)
        b.connection_changed.connect(self._on_connection)
        b.engine_state_changed.connect(self._on_engine_state)
        b.clock_updated.connect(self._on_clock)
        b.health_updated.connect(self.diagnostics.apply_health)
        b.instrument_updated.connect(self._on_instrument)
        b.analysis_completed.connect(self._on_analysis)
        b.signal_published.connect(self._on_signal)
        b.outcome_resolved.connect(self._on_outcome)
        b.error_occurred.connect(self._on_error)
        self.header.retry_requested.connect(self.ctx.engine.retry_connection)
        self.diagnostics.retry_requested.connect(self.ctx.engine.retry_connection)
        self.dashboard.signal_activated.connect(self.open_signal)
        self.dashboard.instrument_selected.connect(self.open_instrument)
        self.settings_page.settings_saved.connect(self._on_settings_saved)
        self._shortcut("F5", self._refresh_current)

    def _populate_initial(self) -> None:
        engine = self.ctx.engine
        conn = engine.connection()
        self.header.set_connection(conn.state, conn.detail or conn.reason, conn.terminal_path)
        self.diagnostics.apply_connection(conn)
        self.header.set_engine(engine.state)
        self.header.set_clock(engine.clock_diagnostics())
        self.diagnostics.apply_clock(engine.clock_diagnostics())
        snapshots = engine.instrument_snapshots()
        for snap in snapshots.values():
            self.dashboard.apply_snapshot(snap)
        self.diagnostics.apply_instruments(snapshots)
        self.diagnostics.apply_health(engine.health_report())
        for warning in self.ctx.startup_warnings:
            self._show_alert(warning, "warn")
        palette = palette_for(self.ctx.settings.ui.theme)
        self.dashboard.set_palette(palette)
        self.analysis.set_palette(palette)
        self.history.set_palette(palette)
        db, limit = self.ctx.db, self.ctx.settings.ui.feed_max_rows
        self._runner.submit(
            "initial-feed",
            lambda: fetch_rows(db, SignalQuery(limit=limit)).rows,
            lambda rows: self.dashboard.set_initial_rows(rows) if isinstance(rows, list) else None,
        )

    # ------------------------------------------------------------------ navigation
    def show_page(self, key: str) -> None:
        self.show_page_index([k for k, _ in PAGES].index(key))

    def show_page_index(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        key = PAGES[index][0]
        self.nav_buttons[key].setChecked(True)

    @property
    def current_page(self) -> str:
        return PAGES[self.stack.currentIndex()][0]

    def open_instrument(self, symbol: str) -> None:
        self.analysis.select_symbol(symbol)
        self.show_page("analysis")

    def open_signal(self, signal_id: str) -> None:
        self.show_page("history")
        self.history.show_signal(signal_id)

    def _refresh_current(self) -> None:
        page = self.pages[self.current_page]
        refresh = getattr(page, "refresh", None)
        if callable(refresh):
            refresh()

    # ------------------------------------------------------------------ live events (GUI thread)
    def _on_connection(self, event: ConnectionStateChanged) -> None:
        conn = self.ctx.engine.connection()
        self.header.set_connection(event.new, event.detail or event.reason, conn.terminal_path)
        self.diagnostics.set_connection(
            event.new, event.detail or event.reason, conn.terminal_path, conn.attempt, conn.notice
        )

    def _on_engine_state(self, event: EngineStateChanged) -> None:
        self.header.set_engine(event.new, event.message)

    def _on_clock(self, event: object) -> None:
        diag = getattr(event, "diagnostics", None)
        if diag is not None:
            self.header.set_clock(diag)
            self.diagnostics.apply_clock(diag)

    def _on_instrument(self, snapshot: object) -> None:
        if isinstance(snapshot, InstrumentSnapshot):
            self.dashboard.apply_snapshot(snapshot)
            self.diagnostics.apply_instrument(snapshot)

    def _on_analysis(self, event: AnalysisCompleted) -> None:
        self.dashboard.apply_analysis(event)
        self.analysis.apply_analysis(event)
        self.diagnostics.apply_analysis(event)

    def _on_signal(self, signal: SignalModel) -> None:
        self.dashboard.apply_signal(signal)
        self.history.notify_changed()
        self.footer_label.setText(
            f"New signal: {signal.symbol} {signal.direction.value}, quality score "
            f"{signal.signal_quality_score:.2f} - for the 1-minute candle opening "
            f"{fmt.fmt_utc(signal.target_candle_open_utc)} UTC. Decide manually."
        )
        QApplication.alert(self, 4000)

    def _on_outcome(self, event: SignalOutcomeResolved) -> None:
        self.dashboard.apply_outcome(event)
        self.history.notify_changed()

    def _on_error(self, event: ErrorOccurred) -> None:
        where = f"{event.source}" + (f" / {event.symbol}" if event.symbol else "")
        self._show_alert(f"{where}: {event.message}", "bad" if event.fatal else "warn")

    def _show_alert(self, message: str, tone: str) -> None:
        self.alert_pill.set_state("Attention" if tone == "warn" else "Error", tone, message)
        self.alert_pill.show()
        self.footer_label.setText(message)

    def _on_settings_saved(self, settings: object) -> None:
        if not isinstance(settings, AppSettings):
            return
        self.ctx.settings = settings
        app = QApplication.instance()
        if isinstance(app, QApplication):
            palette = apply_appearance(app, settings.ui.theme, settings.ui.ui_scale_percent)
            self.dashboard.set_palette(palette)
            self.analysis.set_palette(palette)
            self.history.set_palette(palette)

    def _tick(self) -> None:
        now = self.ctx.clock.now_utc()
        self.header.tick(now)
        self.dashboard.tick(now)

    # ------------------------------------------------------------------ persistence and shutdown
    def _restore_state(self) -> None:
        try:
            geometry = self._ui_state.get(GEOMETRY_KEY)
            if geometry:
                self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
            page = self._ui_state.get(PAGE_KEY, "dashboard")
        except Exception:
            _log.warning("could not restore window state", exc_info=True)
            page = "dashboard"
        keys = [k for k, _ in PAGES]
        self.show_page_index(keys.index(page) if page in keys else 0)

    def _save_state(self) -> None:
        try:
            self._ui_state.set(
                GEOMETRY_KEY, bytes(self.saveGeometry().toBase64().data()).decode("ascii")
            )
            self._ui_state.set(PAGE_KEY, self.current_page)
        except Exception:
            _log.warning("could not save window state", exc_info=True)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._close_done:
            event.accept()
            return
        event.ignore()  # stop the engine first (off the GUI thread), then close for real
        if self._closing:
            return
        self._closing = True
        self._clock_timer.stop()
        self._save_state()
        self._show_alert(
            "Shutting down - stopping analysis and disconnecting from MetaTrader 5...", "warn"
        )
        self.setEnabled(False)
        engine = self.ctx.engine
        self._runner.submit(
            "shutdown",
            engine.stop,
            lambda _r: self._finish_close(),
            lambda _e: self._finish_close(),
        )

    def _finish_close(self) -> None:
        self._close_done = True
        self._bridge.close()
        self.close()
