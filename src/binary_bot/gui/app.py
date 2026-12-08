"""Qt application factory and the single-instance guard."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QCoreApplication, QLockFile, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from binary_bot import __version__
from binary_bot.configuration.defaults import APP_NAME
from binary_bot.gui.icon import app_icon

ORGANISATION = "BinaryBot1Min"
LOCK_FILE_NAME = "binary_bot.lock"
STALE_LOCK_MS = 30_000


def create_application(argv: list[str] | None = None) -> QApplication:
    """Return the process-wide QApplication (creating it with sharp, fractional-DPI scaling once)."""
    existing = QCoreApplication.instance()
    if isinstance(existing, QApplication):
        return existing
    # Crisp text at 125 % / 150 % Windows scaling instead of rounding to whole factors.
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(argv if argv is not None else [APP_NAME])
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(ORGANISATION)
    app.setStyle("Fusion")  # the same base look on every Windows version; the theme builds on it
    app.setWindowIcon(app_icon())
    return app


def acquire_single_instance(data_dir: Path) -> QLockFile | None:
    """Take the per-user lock; None means another Binary Bot is already using this data folder.

    Two instances would share one database and fight over one MetaTrader 5 terminal. A lock left
    behind by a crashed process is detected as stale and taken over.
    """
    lock = QLockFile(str(data_dir / LOCK_FILE_NAME))
    lock.setStaleLockTime(STALE_LOCK_MS)
    return lock if lock.tryLock(100) else None
