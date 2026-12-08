from __future__ import annotations

import gc
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from shiboken6 import Shiboken

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import AppPaths, AppSettings, SettingsStore
from binary_bot.gui.app_context import AppContext
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.bridge import EventBridge
from binary_bot.gui.main_window import MainWindow
from binary_bot.gui.styles.theme import apply_appearance
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from fixtures.clocks import ManualClock
from fixtures.gui_support import GuiEnv, StubEngine


@pytest.fixture(autouse=True)
def _theme(qapp: QApplication) -> Iterator[None]:
    """Every GUI test runs under the real style sheet, like the application."""
    apply_appearance(qapp, "dark", 100)
    yield
    qapp.setStyleSheet("")


@pytest.fixture(autouse=True)
def _deterministic_qt_cleanup(qapp: QApplication) -> Iterator[None]:
    """Qt objects are destroyed on the GUI thread, at a known point, never by a worker thread.

    Python's cyclic garbage collector runs on whichever thread happens to allocate memory. A widget
    that Python owns (it has no parent) and that is only reachable through a reference cycle would
    then be destroyed on an engine or Qt pool thread, which crashes Qt (reproducible: a segfault) or
    hangs it; the suite showed it once as a rare timeout. So the collector is paused during each GUI
    test, the widgets the test left behind are deleted explicitly (this also stops the style sheet
    from re-polishing windows nobody uses any more), and the cyclic garbage is collected right here.
    """
    collector_was_on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        for widget in QApplication.topLevelWidgets():
            if Shiboken.ownedByPython(widget):
                widget.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        gc.collect()
        if collector_was_on:
            gc.enable()


@pytest.fixture
def gui_db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "gui.sqlite3")
    apply_migrations(database)
    yield database
    database.close()


@pytest.fixture
def runner(qtbot: QtBot) -> Iterator[BackgroundRunner]:
    instance = BackgroundRunner()
    yield instance
    instance.close()


@pytest.fixture
def make_window(
    qtbot: QtBot, tmp_path: Path, gui_db: Database
) -> Iterator[Callable[..., tuple[MainWindow, GuiEnv, EventBridge]]]:
    """Factory for a fully wired main window around a stub engine (closed again afterwards)."""
    opened: list[tuple[MainWindow, BackgroundRunner, EventBridge]] = []

    def build(
        settings: AppSettings | None = None,
        engine: StubEngine | None = None,
        warnings: list[str] | None = None,
    ) -> tuple[MainWindow, GuiEnv, EventBridge]:
        settings = settings or AppSettings()
        paths = AppPaths(tmp_path / "data")
        paths.ensure()
        store = SettingsStore(paths.config_file)
        bus = EventBus()
        clock = ManualClock()
        engine = engine or StubEngine()
        ctx = AppContext(
            settings=settings,
            settings_store=store,
            paths=paths,
            db=gui_db,
            bus=bus,
            engine=engine,
            clock=clock,
            version="9.9.9",
            startup_warnings=list(warnings or []),
            application_info={"version": "9.9.9", "frozen": False},
        )
        bridge = EventBridge(bus)
        background = BackgroundRunner()
        window = MainWindow(ctx, bridge, background)
        qtbot.addWidget(window)
        window.show()
        window.activateWindow()  # keyboard shortcuts only fire in the active window
        qtbot.waitUntil(lambda: QApplication.activeWindow() is window, timeout=20_000)
        opened.append((window, background, bridge))
        env = GuiEnv(ctx, bus, engine, clock, gui_db, paths, store, paths.data_dir, settings)
        return window, env, bridge

    yield build
    for window, background, bridge in opened:
        window._close_done = True  # the tests that exercise closing do so explicitly
        window.close()
        bridge.close()
        background.close()


def settle(qtbot: QtBot, ms: int = 30) -> None:
    """Let queued cross-thread signals and zero-delay timers run."""
    qtbot.wait(ms)
