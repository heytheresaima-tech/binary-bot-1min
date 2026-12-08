"""Application entry point (``binary-bot``).

Start-up order (each step is reported to the window as it completes):

1. resolve the per-user data folder and take the single-instance lock
2. load settings (a corrupt file is preserved and defaults are used)
3. start logging (rotating, redacted) and the uncaught-exception hooks
4. open the SQLite database and apply migrations
5. build the analysis engine, the event bus and the window
6. start the engine, which connects to MetaTrader 5 in the background

The window appears before MetaTrader 5 is contacted. Caveat (docs/AUDIT_2026-12-08.md, finding F1): the
MetaTrader5 package very probably holds the GIL during its calls, so a long call can still stall the window.
Shut-down is the reverse: stop the scheduler, drain the workers, disconnect MT5, close the database.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import platform as platform_info
import sys
import tempfile
import time
from collections.abc import Callable, MutableMapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from binary_bot import __version__
from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.defaults import APP_NAME
from binary_bot.configuration.settings import (
    AppPaths,
    AppSettings,
    SettingsStore,
    TerminalSettings,
    resolve_data_dir,
)
from binary_bot.core.clock import Clock, SystemClock
from binary_bot.core.enums import ConnectionState, EngineState
from binary_bot.core.events import ErrorOccurred, StartupProgress
from binary_bot.core.exceptions import DatabaseError
from binary_bot.diagnostics.redact import redact_path
from binary_bot.diagnostics.report import build_report, write_report
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from binary_bot.infrastructure.logging.logger import (
    configure_logging,
    install_exception_hooks,
    shutdown_logging,
)
from binary_bot.infrastructure.mt5.api import Mt5Api, RealMt5Api, mt5_package_supported
from binary_bot.infrastructure.mt5.discovery import TerminalDiscovery

if TYPE_CHECKING:  # imported lazily at run time so ``--version`` does not load Qt
    from binary_bot.gui.app_context import AppContext
    from binary_bot.gui.background import BackgroundRunner
    from binary_bot.gui.main_window import MainWindow
    from binary_bot.services.runtime import EngineRuntime

_log = logging.getLogger("binary_bot.main")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_ALREADY_RUNNING = 3
#: How long the self-check waits for the MetaTrader 5 connection to reach CONNECTED or ERROR.
SELF_CHECK_SETTLE_SECONDS = 15.0
#: ``offscreen`` needs no display (CI, servers); ``native`` uses the real windowing system, which on Windows
#: loads ``qwindows.dll``, the platform plugin every user's window depends on.
SELF_CHECK_PLATFORMS = ("offscreen", "native")
#: The Qt platform name that proves the real plugin loaded, per operating system.
EXPECTED_NATIVE_PLATFORM = {"win32": "windows", "darwin": "cocoa"}
QT_PLUGIN_FOLDERS = ("platforms", "styles", "imageformats", "iconengines")
DIAGNOSE_DEFAULT_SECONDS = 150.0  # covers two candle boundaries
DIAGNOSE_MIN_SECONDS, DIAGNOSE_MAX_SECONDS = 5.0, 3600.0
#: A connection that stays in ERROR (no terminal, unreadable path, ...) for this long will not fix itself.
DIAGNOSE_ERROR_GRACE_SECONDS = 20.0
_FIRST_STEPS = (
    "Loading settings",
    "Starting logging",
    "Opening local database",
)


class StartupError(Exception):
    """A problem that prevents the application from starting; the message is shown to the user."""

    def __init__(self, message: str, exit_code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True, slots=True)
class Options:
    data_dir: Path | None = None
    autostart: bool = True
    install_hooks: bool = True


@dataclass(slots=True)
class Application:
    """Everything that lives for the duration of one run (for orderly clean-up)."""

    ctx: AppContext
    runtime: EngineRuntime
    window: MainWindow
    runner: BackgroundRunner
    db: Database
    cleanups: list[Callable[[], None]] = field(default_factory=list)

    def release(self) -> None:
        """Release resources after the window has closed (the engine is already stopped)."""
        for cleanup in reversed(self.cleanups):
            try:
                cleanup()
            except Exception:
                _log.warning("clean-up step failed", exc_info=True)
        self.cleanups.clear()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="binary-bot",
        description=f"{APP_NAME}: quantitative M1 signal analysis for MANUAL trading assistance.",
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    parser.add_argument("--data-dir", type=Path, help="folder for settings, database and logs")
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="start headless, verify that the application starts and stops cleanly, then exit",
    )
    parser.add_argument(
        "--self-check-output",
        type=Path,
        help="also write the self-check report (JSON) to this file",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help=(
            "observe MetaTrader 5 with the real engine for a while, without any window, and write a "
            "shareable diagnostics report (JSON and text). Attach-only: it never launches a terminal"
        ),
    )
    parser.add_argument(
        "--diagnose-duration",
        type=float,
        default=DIAGNOSE_DEFAULT_SECONDS,
        metavar="SECONDS",
        help=f"how long to observe (default {DIAGNOSE_DEFAULT_SECONDS:g}, enough for two candle boundaries)",
    )
    parser.add_argument(
        "--diagnose-output",
        type=Path,
        metavar="FILE",
        help="where to write the JSON report (the text report goes next to it); default: the reports "
        "folder of the data directory",
    )
    parser.add_argument(
        "--diagnose-allow-launch",
        action="store_true",
        help="let --diagnose start a terminal if none is running (by default it only attaches)",
    )
    parser.add_argument(
        "--self-check-platform",
        choices=SELF_CHECK_PLATFORMS,
        default="offscreen",
        help=(
            "Qt platform for --self-check: 'offscreen' (default, needs no display) or 'native' "
            "(the real windowing system; on Windows this proves the qwindows plugin is in the build)"
        ),
    )
    return parser


def bootstrap(
    options: Options,
    *,
    api: Mt5Api | None = None,
    clock: Clock | None = None,
    discovery: TerminalDiscovery | None = None,
) -> Application:
    """Build the whole application and show the window. Raises :class:`StartupError`."""
    # Qt and the engine are imported here so ``--version`` and ``--help`` start instantly.
    from binary_bot.gui.app import acquire_single_instance, create_application
    from binary_bot.gui.app_context import AppContext
    from binary_bot.gui.background import BackgroundRunner
    from binary_bot.gui.bridge import EventBridge
    from binary_bot.gui.main_window import MainWindow
    from binary_bot.gui.styles.theme import apply_appearance
    from binary_bot.services.runtime import STARTUP_STEPS, EngineRuntime

    app = create_application()
    paths = AppPaths(resolve_data_dir(options.data_dir))
    try:
        paths.ensure()
    except OSError as exc:
        raise StartupError(f"The data folder {paths.data_dir} cannot be created: {exc}") from exc
    lock = acquire_single_instance(paths.data_dir)
    if lock is None:
        raise StartupError(f"{APP_NAME} is already running.", EXIT_ALREADY_RUNNING)

    cleanups: list[Callable[[], None]] = [lock.unlock]
    window: MainWindow | None = None
    try:
        store = SettingsStore(paths.config_file)
        loaded = store.load()
        settings = loaded.settings
        configure_logging(settings.logging, paths.log_dir)
        cleanups.append(
            shutdown_logging
        )  # runs after the database closes: the log file is released
        bus = EventBus()
        if options.install_hooks:

            def report_uncaught(origin: str, exc: BaseException) -> None:
                bus.publish(ErrorOccurred(source=origin, message=f"{type(exc).__name__}: {exc}"))

            install_exception_hooks(report_uncaught)
        _log.info("%s %s starting; data folder %s", APP_NAME, __version__, paths.data_dir)
        try:
            db = Database(paths.database_file)
            cleanups.append(db.close)
            apply_migrations(db)
        except DatabaseError as exc:
            raise StartupError(
                f"The local database {paths.database_file} cannot be opened: {exc}\n"
                "If the file is damaged, close Binary Bot, move it away and start again."
            ) from exc

        clock = clock or SystemClock()
        runtime = EngineRuntime(settings, db, bus, clock, api or RealMt5Api(), discovery=discovery)
        apply_appearance(app, settings.ui.theme, settings.ui.ui_scale_percent)
        bridge = EventBridge(bus)
        cleanups.append(bridge.close)
        runner = BackgroundRunner()
        cleanups.append(runner.close)
        ctx = AppContext(
            settings=settings,
            settings_store=store,
            paths=paths,
            db=db,
            bus=bus,
            engine=runtime,
            clock=clock,
            version=__version__,
            startup_warnings=list(loaded.warnings),
            application_info=_application_info(),
        )
        window = MainWindow(ctx, bridge, runner)
        window.show()
        details = (
            f"{len(loaded.warnings)} warning(s)" if loaded.warnings else "settings valid",
            f"{paths.log_dir}",
            f"{paths.database_file.name}, schema up to date",
        )
        for index, (name, detail) in enumerate(zip(_FIRST_STEPS, details, strict=True), start=1):
            bus.publish(
                StartupProgress(
                    step_index=index,
                    step_total=len(STARTUP_STEPS),
                    step_name=name,
                    status="OK",
                    detail=detail,
                )
            )
        if options.autostart:
            runtime.start()
        return Application(ctx, runtime, window, runner, db, cleanups)
    except BaseException:
        if window is not None:
            window.hide()  # a start that failed must not leave a half-working window on screen
        for cleanup in reversed(cleanups):
            try:
                cleanup()
            except Exception:
                _log.warning("clean-up after a failed start failed", exc_info=True)
        raise


def _report_failure(title: str, message: str) -> None:
    """Tell the user why the program cannot start (a dialog when possible, else stderr)."""
    print(f"{title}: {message}", file=sys.stderr)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        if QApplication.instance() is not None and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QMessageBox.critical(None, title, message)
    except Exception:  # never let the error reporter itself crash the exit path
        _log.debug("could not show the start-up error dialog", exc_info=True)


def run_gui(options: Options) -> int:
    try:
        application = bootstrap(options)
    except StartupError as exc:
        _report_failure(f"{APP_NAME} cannot start", str(exc))
        return exc.exit_code
    from binary_bot.gui.app import create_application

    try:
        return int(create_application().exec())
    finally:
        application.release()
        logging.shutdown()


def _mt5_package_status() -> str:
    """Whether the MetaTrader5 Python package can be imported (it only exists for 64-bit Windows)."""
    if not mt5_package_supported():
        return f"not applicable on {sys.platform}"
    try:
        importlib.import_module("MetaTrader5")
    except ImportError as exc:
        return f"MISSING: {exc}"
    return "importable"


def prepare_qt_platform(requested: str, env: MutableMapping[str, str]) -> str:
    """Set up ``QT_QPA_PLATFORM`` for a self-check and return the platform that will be used.

    ``offscreen`` is only a default: an explicit choice of the caller wins. ``native`` removes a forced
    ``offscreen`` (for example a CI-wide setting) so the real windowing system is what gets tested.
    """
    if requested == "native":
        env.pop("QT_QPA_PLATFORM", None)
        return "native"
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    return env["QT_QPA_PLATFORM"]


def expected_qt_platform(requested: str, system: str) -> str | None:
    """The Qt platform name the request must end up with, or None when nothing can be asserted."""
    if requested == "offscreen":
        return "offscreen"
    return EXPECTED_NATIVE_PLATFORM.get(system)


def is_within(path: Path, parent: Path) -> bool:
    """Whether ``path`` is ``parent`` or lies below it (case-insensitive on Windows)."""
    child = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(parent)).rstrip(os.sep)
    return child == root or child.startswith(root + os.sep)


def install_layout(
    *, executable: Path, frozen: bool, data_dir: Path, cwd: Path
) -> dict[str, object]:
    """Where the program lives and where it would keep its data (paths with the user name removed)."""
    install_dir = executable.parent if frozen else Path(__file__).resolve().parent
    return {
        "frozen": frozen,
        "executable": redact_path(str(executable)),
        "install_dir": redact_path(str(install_dir)),
        "default_data_dir": redact_path(str(data_dir)),
        "data_dir_outside_install_dir": not is_within(data_dir, install_dir),
        "working_directory": redact_path(str(cwd)),
    }


def qt_runtime_report(qt_app: object) -> dict[str, object]:
    """Which Qt this is, which platform plugin it loaded and which plugins the build contains."""
    import PySide6
    from PySide6.QtCore import QLibraryInfo, qVersion
    from PySide6.QtGui import QGuiApplication

    plugins_root = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath))
    plugins: dict[str, list[str]] = {}
    for folder in QT_PLUGIN_FOLDERS:
        directory = plugins_root / folder
        plugins[folder] = (
            sorted(f.stem for f in directory.iterdir() if f.is_file()) if directory.is_dir() else []
        )
    platform = qt_app.platformName() if isinstance(qt_app, QGuiApplication) else "unknown"
    return {
        "qt_version": qVersion(),
        "pyside_version": PySide6.__version__,
        "qt_platform": platform,
        "qt_plugins_path": redact_path(str(plugins_root)),
        "qt_plugins": plugins,
    }


def run_self_check(
    options: Options, report_path: Path | None = None, *, platform: str = "offscreen"
) -> int:
    """Start the real application headless, watch it come up and go down, report what happened.

    This proves the installed program (all libraries, the database, the window, the engine threads)
    starts and stops cleanly on this machine. It deliberately does NOT claim MetaTrader 5 works:
    without a terminal it reports the engine waiting for / failing to find one.
    """
    requested = prepare_qt_platform(platform, os.environ)
    from PySide6.QtWidgets import QApplication

    report: dict[str, object] = {"version": __version__, "checks": {}, "ok": False}
    checks: dict[str, object] = {}
    report["checks"] = checks
    exit_code = EXIT_FAILED
    scratch: tempfile.TemporaryDirectory[str] | None = None
    try:
        if options.data_dir is None:
            scratch = tempfile.TemporaryDirectory(
                prefix="binary-bot-selfcheck-", ignore_cleanup_errors=True
            )
            # A self-check must never start the user's MetaTrader 5: it may attach to a terminal
            # that is already running (read-only) but will not launch one.
            SettingsStore(Path(scratch.name) / "config.json").save(
                AppSettings(terminal=TerminalSettings(auto_launch=False))
            )
            options = Options(data_dir=Path(scratch.name), autostart=True, install_hooks=False)
        checks["mt5_package"] = _mt5_package_status()
        started_at = time.monotonic()
        application = bootstrap(options)
        qt_app = QApplication.instance()
        if qt_app is None:  # pragma: no cover - bootstrap just created it
            raise StartupError("no Qt application")
        runtime = application.runtime
        window = application.window
        checks["window_created"] = window.isVisible()
        checks["startup_seconds"] = round(time.monotonic() - started_at, 3)
        checks.update(qt_runtime_report(qt_app))
        checks["qt_platform_requested"] = requested
        wanted = expected_qt_platform(platform, sys.platform)
        checks["qt_platform_matches_request"] = wanted is None or checks["qt_platform"] == wanted
        checks.update(
            install_layout(
                executable=Path(sys.executable),
                frozen=bool(getattr(sys, "frozen", False)),
                data_dir=resolve_data_dir(),  # where a normal start would keep its data (not used here)
                cwd=Path.cwd(),
            )
        )
        # The engine reports "started" while it is still looking for the terminal, so wait until the
        # connection has settled (connected, or an error that needs the user); otherwise the report
        # would show whichever transient state happened to be current.
        deadline = time.monotonic() + SELF_CHECK_SETTLE_SECONDS
        while time.monotonic() < deadline:
            qt_app.processEvents()
            started = runtime.state not in (EngineState.STOPPED, EngineState.STARTING)
            if started and runtime.connection().state in (
                ConnectionState.CONNECTED,
                ConnectionState.ERROR,
            ):
                break
            time.sleep(0.02)
        state = runtime.state
        connection = runtime.connection()
        checks["engine_state"] = state.value
        checks["connection_state"] = connection.state.value
        checks["connection_detail"] = connection.detail or connection.reason
        checks["engine_started"] = state not in (EngineState.STOPPED, EngineState.STARTING)
        checks["database_file"] = Path(application.db.path).name
        closing_at = time.monotonic()
        window.close()
        stop_deadline = time.monotonic() + 20.0
        while window.isVisible() and time.monotonic() < stop_deadline:
            qt_app.processEvents()
            time.sleep(0.02)
        checks["clean_shutdown"] = not window.isVisible()
        checks["engine_stopped"] = runtime.state is EngineState.STOPPED
        checks["shutdown_seconds"] = round(time.monotonic() - closing_at, 3)
        application.release()
        ok = all(
            bool(checks[k])
            for k in (
                "window_created",
                "engine_started",
                "clean_shutdown",
                "engine_stopped",
                "qt_platform_matches_request",
                "data_dir_outside_install_dir",
            )
        ) and not str(checks["mt5_package"]).startswith("MISSING")
        report["ok"] = ok
        exit_code = EXIT_OK if ok else EXIT_FAILED
        if connection.state is ConnectionState.ERROR:
            checks["note"] = (
                "MetaTrader 5 was not found on this machine (expected on a build server); "
                "the application itself started and stopped cleanly."
            )
        elif connection.state is not ConnectionState.CONNECTED:
            checks["note"] = (
                f"The MetaTrader 5 connection had not settled ({connection.state.value}) after "
                f"{SELF_CHECK_SETTLE_SECONDS:g} s; the application itself started and stopped cleanly."
            )
    except StartupError as exc:
        checks["error"] = str(exc)
        exit_code = exc.exit_code
    except Exception as exc:
        checks["error"] = f"{type(exc).__name__}: {exc}"
        exit_code = EXIT_FAILED
    finally:
        shutdown_logging()  # an open log file would keep the scratch folder from being deleted
        if scratch is not None:
            scratch.cleanup()
    text = json.dumps(report, indent=2)
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(text, encoding="utf-8")
    if sys.stdout is not None:
        print(text)
    return exit_code


def _application_info() -> dict[str, object]:
    layout = install_layout(
        executable=Path(sys.executable),
        frozen=bool(getattr(sys, "frozen", False)),
        data_dir=resolve_data_dir(),
        cwd=Path.cwd(),
    )
    return {
        "version": __version__,
        "python": platform_info.python_version(),
        "platform": platform_info.platform(),
        "machine": platform_info.machine(),
        **layout,
    }


def run_diagnose(
    options: Options,
    *,
    duration_s: float = DIAGNOSE_DEFAULT_SECONDS,
    output: Path | None = None,
    allow_launch: bool = False,
    api: Mt5Api | None = None,
    discovery: TerminalDiscovery | None = None,
    clock: Clock | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    error_grace_s: float = DIAGNOSE_ERROR_GRACE_SECONDS,
) -> int:
    """Observe MetaTrader 5 with the real engine for a while (no window) and write a shareable report.

    Safe by construction: it only attaches (auto-launch is forced off unless ``allow_launch``), it never
    closes a terminal, it reads the user's settings without touching the file, and the engine's database
    lives in a scratch folder that is deleted again. Exit codes: 0 no check failed, 1 at least one check
    FAILED (the report says which), 2 the report could not be written.
    """
    from binary_bot.services.runtime import EngineRuntime

    paths = AppPaths(resolve_data_dir(options.data_dir))
    loaded = SettingsStore(paths.config_file).load_readonly()
    settings = loaded.settings
    terminal = settings.terminal.model_copy(
        update={"auto_launch": allow_launch, "close_terminal_on_exit": False}
    )
    settings = settings.model_copy(update={"terminal": terminal})
    notes = [
        "launching a terminal was allowed (--diagnose-allow-launch)"
        if allow_launch
        else "attach-only: auto-launch was switched off for this run, so no terminal was started",
        "the user's settings were read without changing the file",
        *loaded.warnings,
    ]
    scratch = tempfile.TemporaryDirectory(prefix="binary-bot-diagnose-", ignore_cleanup_errors=True)
    db = Database(Path(scratch.name) / "diagnose.sqlite3")
    runtime: EngineRuntime | None = None
    started = monotonic()
    try:
        apply_migrations(db)
        runtime = EngineRuntime(
            settings,
            db,
            EventBus(),
            clock or SystemClock(),
            api or RealMt5Api(),
            discovery=discovery,
        )
        runtime.start()
        error_since: float | None = None
        try:
            while (elapsed := monotonic() - started) < duration_s:
                connection = runtime.connection()
                if connection.state is ConnectionState.ERROR:
                    error_since = monotonic() if error_since is None else error_since
                    if monotonic() - error_since >= error_grace_s:
                        notes.append(
                            f"stopped early after {elapsed:.0f} s: the connection is in ERROR "
                            f"({connection.reason}) and needs your action"
                        )
                        break
                else:
                    error_since = None
                sleep(0.25)
        except KeyboardInterrupt:
            notes.append(f"interrupted by the user after {monotonic() - started:.0f} s")
        report = build_report(
            runtime.diagnostics_inputs(
                mode="headless diagnose run", duration_s=monotonic() - started
            ),
            datetime.now(UTC),
            application=_application_info(),
            notes=notes,
        )
    finally:
        if runtime is not None:
            runtime.stop(timeout_s=15.0)
        db.close()
        scratch.cleanup()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = output or paths.reports_dir / f"diagnostics-{stamp}.json"
    try:
        json_file, text_file = write_report(report, target)
    except OSError as exc:
        print(f"error: cannot write the report to {target}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if sys.stdout is not None:
        print(report.to_text())
        print(f"report files: {json_file} and {text_file}")
    return EXIT_FAILED if report.verdict["failed"] else EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"{APP_NAME} {__version__}")
        return EXIT_OK
    options = Options(data_dir=args.data_dir)
    if args.diagnose:
        if not DIAGNOSE_MIN_SECONDS <= args.diagnose_duration <= DIAGNOSE_MAX_SECONDS:
            parser.error(
                f"--diagnose-duration must be between {DIAGNOSE_MIN_SECONDS:g} and "
                f"{DIAGNOSE_MAX_SECONDS:g} seconds"
            )
        return run_diagnose(
            options,
            duration_s=args.diagnose_duration,
            output=args.diagnose_output,
            allow_launch=args.diagnose_allow_launch,
        )
    if args.self_check:
        return run_self_check(options, args.self_check_output, platform=args.self_check_platform)
    return run_gui(options)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
