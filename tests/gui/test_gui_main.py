"""The entry point: start-up order, refusal paths, clean-up, the self-check, and a real start/stop."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from binary_bot import __version__
from binary_bot import main as entry
from binary_bot.configuration.defaults import APP_NAME
from binary_bot.configuration.settings import (
    AppSettings,
    MarketSettings,
    SettingsStore,
    TerminalSettings,
)
from binary_bot.core.enums import ConnectionState, EngineState
from binary_bot.gui.app import LOCK_FILE_NAME, acquire_single_instance
from binary_bot.gui.main_window import MainWindow
from binary_bot.infrastructure.logging.logger import ROOT_LOGGER_NAME, shutdown_logging
from binary_bot.main import (
    EXIT_ALREADY_RUNNING,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_USAGE,
    Application,
    Options,
    StartupError,
    bootstrap,
    build_parser,
    run_gui,
    run_self_check,
)
from binary_bot.services.runtime import EngineRuntime
from fixtures.fake_mt5 import EXE, FakeDiscovery, FakeMt5Api
from fixtures.live_feed import ScriptedFeed

pytestmark = pytest.mark.gui

EXIT_USAGE_ERROR = EXIT_USAGE
TIMEOUT = 20_000  # long on purpose: a wait returns as soon as its condition holds


@pytest.fixture
def apps(qapp: QApplication) -> Iterator[list[Application]]:
    """Every application a test started is shut down afterwards (threads, database, lock, log file)."""
    started: list[Application] = []
    yield started
    for application in started:
        application.window._close_done = True
        application.window.close()
        application.runtime.stop(timeout_s=5)
        application.release()
    shutdown_logging()


@pytest.fixture
def boot(apps: list[Application], tmp_path: Path) -> Callable[..., Application]:
    def build(**kwargs: Any) -> Application:
        options = kwargs.pop("options", None) or Options(
            data_dir=tmp_path / "data", autostart=False, install_hooks=False
        )
        application = bootstrap(options, **kwargs)
        apps.append(application)
        return application

    return build


def waiting_api() -> FakeMt5Api:
    """TEST DOUBLE: a terminal that never comes up, so the engine just waits for it."""
    return FakeMt5Api(init_results=deque([False] * 200))


# ---------------------------------------------------------------------------------- command line


def test_version_prints_the_name_and_version_and_nothing_else(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert entry.main(["--version"]) == EXIT_OK
    assert capsys.readouterr().out == f"{APP_NAME} {__version__}\n"


def test_the_parser_knows_the_documented_flags() -> None:
    args = build_parser().parse_args(
        ["--data-dir", "D:/x", "--self-check", "--self-check-output", "out/report.json"]
    )
    assert args.self_check and str(args.data_dir).replace("\\", "/") == "D:/x"
    assert str(args.self_check_output).replace("\\", "/") == "out/report.json"
    assert build_parser().parse_args([]).self_check is False
    with pytest.raises(SystemExit) as unknown:
        build_parser().parse_args(["--no-such-flag"])
    assert unknown.value.code == 2  # argparse's usage error


def test_main_dispatches_to_the_gui_and_to_the_self_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(entry, "run_gui", lambda options: seen.append(("gui", options)) or 7)
    monkeypatch.setattr(
        entry,
        "run_self_check",
        lambda options, out, *, platform: seen.append(("check", (out, platform))) or 8,
    )
    assert entry.main([]) == 7
    assert (
        entry.main(["--data-dir", str(tmp_path), "--self-check", "--self-check-output", "r.json"])
        == 8
    )
    assert entry.main(["--self-check", "--self-check-platform", "native"]) == 8
    assert seen[0] == ("gui", Options(data_dir=None))
    assert seen[1] == ("check", (Path("r.json"), "offscreen"))  # the default is unchanged
    assert seen[2] == ("check", (None, "native"))


# ------------------------------------------------------------------------------------- bootstrap


def test_bootstrap_builds_everything_and_shows_the_window_before_any_mt5_contact(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    api = waiting_api()
    application = boot(api=api, discovery=FakeDiscovery([EXE]))
    window, data = application.window, tmp_path / "data"
    assert window.isVisible() and isinstance(window, MainWindow)
    assert window.windowTitle() == f"Binary Bot 1 Min  {__version__}"
    assert (data / "binary_bot.sqlite3").exists() and (data / "logs").is_dir()
    assert (data / LOCK_FILE_NAME).exists()  # this run owns the data folder
    assert application.runtime.state is EngineState.STOPPED  # autostart off: nothing contacted MT5
    assert api.init_calls == []  # the window opened without having contacted MetaTrader 5
    assert application.ctx.engine is application.runtime and application.ctx.version == __version__
    assert application.ctx.startup_warnings == []
    tables = {
        r["name"]
        for r in application.db.query_all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {
        "signals",
        "candidates",
        "ui_state",
    } <= tables  # migrations ran before the window opened


def test_the_first_start_up_steps_are_reported_to_the_window(
    boot: Callable[..., Application], qtbot: QtBot
) -> None:
    application = boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    panel = application.window.startup
    qtbot.waitUntil(
        lambda: len(panel.steps) == 3, timeout=TIMEOUT
    )  # steps 4-8 belong to the engine
    assert [(name, status) for name, status, _ in panel.steps.values()] == [
        ("Loading settings", "OK"),
        ("Starting logging", "OK"),
        ("Opening local database", "OK"),
    ]
    assert panel.steps[1][2] == "settings valid" and "schema up to date" in panel.steps[3][2]
    assert panel.isVisible()  # three of eight steps done: the strip stays up until the engine is up
    assert panel.title.text() == "Starting up - step 4 of 8: Continuing"


def test_release_closes_the_database_the_log_file_and_the_lock(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    application = boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    data = tmp_path / "data"
    assert logging.getLogger(ROOT_LOGGER_NAME).handlers  # logging is on for this run
    assert acquire_single_instance(data) is None  # locked while running
    application.window._close_done = True
    application.window.close()
    application.release()
    assert application.cleanups == []
    assert not [
        h
        for h in logging.getLogger(ROOT_LOGGER_NAME).handlers
        if getattr(h, "_binary_bot_handler", False)
    ]
    with pytest.raises(Exception, match="closed"):
        application.db.connection()
    lock = acquire_single_instance(data)  # released: the next start may take it
    assert lock is not None
    lock.unlock()
    application.release()  # idempotent


def test_a_second_instance_is_refused_with_its_own_exit_code(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    with pytest.raises(StartupError) as refused:
        bootstrap(
            Options(data_dir=tmp_path / "data", autostart=False, install_hooks=False),
            api=waiting_api(),
        )
    assert refused.value.exit_code == EXIT_ALREADY_RUNNING == 3
    assert str(refused.value) == f"{APP_NAME} is already running."


def test_the_lock_is_per_data_folder_not_per_machine(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    other = acquire_single_instance(tmp_path / "other")
    assert other is None  # the folder does not exist yet: nothing can be locked there
    (tmp_path / "other").mkdir()
    other = acquire_single_instance(tmp_path / "other")
    assert other is not None  # a different folder is independent
    other.unlock()


def test_a_damaged_database_stops_the_start_with_advice_and_cleans_up(
    tmp_path: Path, apps: list[Application]
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "binary_bot.sqlite3").write_text("this is not an SQLite file " * 50)
    options = Options(data_dir=data, autostart=False, install_hooks=False)
    with pytest.raises(StartupError) as failed:
        bootstrap(options, api=waiting_api())
    message = str(failed.value)
    assert failed.value.exit_code == EXIT_FAILED
    assert "binary_bot.sqlite3" in message and "cannot be opened" in message
    assert "move it away and start again" in message
    lock = acquire_single_instance(data)  # the failed start released the lock
    assert lock is not None
    lock.unlock()
    assert apps == []


def test_a_data_folder_that_cannot_be_created_is_reported(tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("not a folder")
    with pytest.raises(StartupError, match="cannot be created") as failed:
        bootstrap(Options(data_dir=blocker / "data", autostart=False, install_hooks=False))
    assert failed.value.exit_code == EXIT_FAILED


def test_a_corrupt_settings_file_is_kept_aside_and_the_user_is_told(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text('{"market": {"instruments": ["EURUSD",')  # cut off mid-write
    application = boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    warnings = application.ctx.startup_warnings
    assert warnings and "defaults loaded" in warnings[0]
    assert any("preserved as config.json.corrupt-" in w for w in warnings)
    assert list(data.glob("config.json.corrupt-*"))  # the user's file is kept, not deleted
    assert application.window.alert_pill.isVisible()
    assert application.ctx.settings == AppSettings()


def test_saved_settings_decide_which_instruments_are_monitored(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    data = tmp_path / "data"
    SettingsStore(data / "config.json").save(
        AppSettings(market=MarketSettings(instruments=["USDJPY", "AUDUSD"]))
    )
    application = boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    assert list(application.window.dashboard.cards) == ["USDJPY", "AUDUSD"]


def test_uncaught_errors_are_routed_to_the_log_and_the_window(
    boot: Callable[..., Application], qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)  # restored by monkeypatch afterwards
    monkeypatch.setattr("threading.excepthook", __import__("threading").excepthook)
    options = Options(data_dir=tmp_path / "data", autostart=False, install_hooks=True)
    application = boot(options=options, api=waiting_api(), discovery=FakeDiscovery([EXE]))
    try:
        raise ValueError("boom in a worker")
    except ValueError:
        sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]
    qtbot.waitUntil(lambda: application.window.alert_pill.isVisible(), timeout=TIMEOUT)
    assert "ValueError: boom in a worker" in application.window.footer_label.text()


# ----------------------------------------------------------------- a real start and a real shutdown


def test_the_engine_starts_connects_shows_live_state_and_stops_through_the_window(
    boot: Callable[..., Application], qtbot: QtBot, tmp_path: Path
) -> None:
    """main -> engine threads -> event bridge -> window, then a clean shutdown (doubles for MT5 only)."""
    data = tmp_path / "data"
    SettingsStore(data / "config.json").save(
        AppSettings(
            market=MarketSettings(instruments=["EURUSD"]),
            terminal=TerminalSettings(auto_launch=False),
        )
    )
    feed = ScriptedFeed(broker="EURUSDm")
    discovery = FakeDiscovery([EXE])
    discovery.running = [(4242, EXE)]  # the user's own terminal is already running: it is reused
    application = boot(
        options=Options(data_dir=data, autostart=True, install_hooks=False),
        api=feed.api,
        clock=feed.clock,
        discovery=discovery,
    )
    window, runtime = application.window, application.runtime
    qtbot.waitUntil(
        lambda: runtime.connection().state is ConnectionState.CONNECTED, timeout=TIMEOUT
    )
    qtbot.waitUntil(
        lambda: window.header.connection_pill.text() == "MT5 connected", timeout=TIMEOUT
    )
    qtbot.waitUntil(
        lambda: window.dashboard.cards["EURUSD"].chip_text == "WAITING", timeout=TIMEOUT
    )  # history loaded, waiting for the next candle
    assert window.dashboard.cards["EURUSD"].broker_label.full_text().startswith("EURUSDm")
    assert window.header.engine_pill.text() in {"Engine running", "Engine degraded"}

    window.close()  # shutdown stops the engine off the GUI thread, then really closes
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=TIMEOUT)
    assert runtime.state is EngineState.STOPPED
    assert feed.api.shutdowns >= 1  # detached from MT5
    application.release()


# ------------------------------------------------------------------------------------ run_gui


def test_run_gui_runs_the_event_loop_until_the_window_closes_then_releases_everything(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)  # no real terminal in a test
    shutdowns: list[bool] = []
    monkeypatch.setattr(logging, "shutdown", lambda: shutdowns.append(True))

    def close_the_window() -> None:
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, MainWindow):
                widget.close()

    QTimer.singleShot(400, close_the_window)
    QTimer.singleShot(20000, qapp.quit)  # safety net
    code = run_gui(Options(data_dir=tmp_path / "data", install_hooks=False))
    assert code == EXIT_OK and shutdowns == [True]
    lock = acquire_single_instance(tmp_path / "data")
    assert lock is not None  # everything was released
    lock.unlock()
    shutdown_logging()


def test_run_gui_explains_a_refused_start_and_returns_its_exit_code(
    qapp: QApplication, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "data").mkdir()
    held = acquire_single_instance(tmp_path / "data")
    assert held is not None
    try:
        assert (
            run_gui(Options(data_dir=tmp_path / "data", install_hooks=False))
            == EXIT_ALREADY_RUNNING
        )
    finally:
        held.unlock()
    err = capsys.readouterr().err
    assert f"{APP_NAME} cannot start: {APP_NAME} is already running." in err


def test_a_start_up_dialog_is_shown_on_a_real_display_and_never_breaks_the_exit_path(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shown: list[tuple[str, str]] = []

    class Box:
        @staticmethod
        def critical(_parent: object, title: str, message: str) -> None:
            shown.append((title, message))

    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox", Box)
    entry._report_failure("T", "offscreen: stderr only")
    assert shown == []  # headless runs (CI, tests, --self-check) never block on a dialog
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    entry._report_failure("Binary Bot 1 Min cannot start", "the reason")
    assert shown == [("Binary Bot 1 Min cannot start", "the reason")]

    def explode(*_a: object) -> None:
        raise RuntimeError("no display")

    Box.critical = staticmethod(explode)  # type: ignore[assignment]
    entry._report_failure("T2", "still reported on stderr")  # must not raise
    err = capsys.readouterr().err
    assert "T: offscreen: stderr only" in err and "T2: still reported on stderr" in err


# ----------------------------------------------------------------------------------- self-check


def test_the_self_check_starts_and_stops_the_real_application_headless(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: False)  # as on Linux
    report_file = tmp_path / "reports" / "self-check.json"
    code = run_self_check(Options(), report_file)
    assert code == EXIT_OK
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["ok"] is True and report["version"] == __version__
    checks = report["checks"]
    assert checks["window_created"] is True and checks["engine_started"] is True
    assert checks["clean_shutdown"] is True and checks["engine_stopped"] is True
    assert checks["mt5_package"].startswith("not applicable on ")
    assert checks["database_file"] == "binary_bot.sqlite3"
    assert json.loads(capsys.readouterr().out) == report  # also printed for the build log
    assert not [
        h
        for h in logging.getLogger(ROOT_LOGGER_NAME).handlers
        if getattr(h, "_binary_bot_handler", False)
    ]  # the scratch folder's log file was released


def test_the_self_check_never_launches_the_users_metatrader(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[Options] = []
    real_bootstrap = entry.bootstrap

    def spy(options: Options, **kwargs: Any) -> Application:
        seen.append(options)
        settings = SettingsStore(options.data_dir / "config.json").load().settings  # type: ignore[operator]
        assert (
            settings.terminal.auto_launch is False
        )  # it may attach to a running terminal, not start one
        return real_bootstrap(options, **kwargs)

    monkeypatch.setattr(entry, "bootstrap", spy)
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    assert run_self_check(Options(), None) == EXIT_OK
    assert len(seen) == 1 and seen[0].install_hooks is False
    assert not seen[0].data_dir.exists()  # type: ignore[union-attr]  # the scratch folder is deleted again


def test_the_self_check_fails_when_the_metatrader_package_is_missing_from_a_build(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: True)  # a Windows build

    def missing(name: str) -> object:
        raise ImportError(f"No module named {name!r}")

    monkeypatch.setattr(entry.importlib, "import_module", missing)
    assert run_self_check(Options(), None) == EXIT_FAILED
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["checks"]["mt5_package"].startswith("MISSING: ")


def test_the_self_check_reports_a_refused_or_crashing_start_instead_of_raising(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "busy").mkdir()
    held = acquire_single_instance(tmp_path / "busy")
    assert held is not None
    try:
        code = run_self_check(Options(data_dir=tmp_path / "busy"), None)
    finally:
        held.unlock()
    assert code == EXIT_ALREADY_RUNNING
    assert json.loads(capsys.readouterr().out)["checks"]["error"].endswith("is already running.")

    def crash(*_a: object, **_k: object) -> Application:
        raise RuntimeError("boom")

    monkeypatch.setattr(entry, "bootstrap", crash)
    assert run_self_check(Options(), None) == EXIT_FAILED
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["checks"]["error"] == "RuntimeError: boom"


def test_the_self_check_notes_that_a_missing_terminal_proves_nothing_about_mt5(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from binary_bot.core.exceptions import MT5NotAvailableError

    class NoMt5Package(FakeMt5Api):
        def initialize(self, path: str | None, *, timeout_ms: int) -> bool:
            raise MT5NotAvailableError("the MetaTrader5 package is not available on this platform")

    monkeypatch.setattr(entry, "RealMt5Api", NoMt5Package)
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: False)
    assert run_self_check(Options(), None) == EXIT_OK
    report = json.loads(capsys.readouterr().out)
    assert report["checks"]["connection_state"] == "ERROR"
    assert "MetaTrader 5 was not found on this machine" in report["checks"]["note"]
    assert report["ok"] is True  # the application started and stopped; MT5 itself was not exercised


def test_the_self_check_waits_for_the_connection_to_settle_instead_of_reporting_a_transient_state(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The engine reports "started" while it is still looking for the terminal; a slow search (a busy
    build machine) used to leave DISCOVERING in the report, and a CI run failed on exactly that."""
    from binary_bot.infrastructure.mt5.discovery import TerminalDiscovery

    original = TerminalDiscovery.discover

    def slow_search(self: TerminalDiscovery, manual_path: str | None = None) -> object:
        time.sleep(0.8)  # long enough for the engine to be "started" while still discovering
        return original(self, manual_path)

    monkeypatch.setattr(TerminalDiscovery, "discover", slow_search)
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: False)
    assert run_self_check(Options(), None) == EXIT_OK
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["connection_state"] == "ERROR"  # settled, not DISCOVERING
    assert "was not found on this machine" in checks["note"]


def test_a_connection_that_never_settles_is_reported_as_such_not_as_a_failure(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(entry, "SELF_CHECK_SETTLE_SECONDS", 1.0)
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: False)
    discovery = FakeDiscovery([EXE])
    discovery.running = [(4242, EXE)]  # a terminal that is running but never accepts the connection
    real_bootstrap = entry.bootstrap
    monkeypatch.setattr(
        entry,
        "bootstrap",
        lambda options, **kw: real_bootstrap(options, api=waiting_api(), discovery=discovery, **kw),
    )
    assert run_self_check(Options(), None) == EXIT_OK  # the application itself started and stopped
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["connection_state"] not in ("CONNECTED", "ERROR")
    assert "had not settled" in checks["note"] and "after 1 s" in checks["note"]


def test_create_application_sets_the_identity_the_style_and_fractional_scaling() -> None:
    """The factory runs in a fresh interpreter: the test session already owns a QApplication."""
    code = (
        "from binary_bot.gui.app import create_application\n"
        "from PySide6.QtGui import QGuiApplication\n"
        "app = create_application()\n"
        "assert create_application() is app\n"
        "print(app.applicationName(), '|', app.organizationName(), '|', app.applicationVersion(), '|',\n"
        "      app.style().objectName(), '|', QGuiApplication.highDpiScaleFactorRoundingPolicy().name, '|',\n"
        "      app.windowIcon().isNull())\n"
    )
    env = _python_env()
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    name, org, version, style, policy, icon_missing = [
        p.strip() for p in result.stdout.strip().split("|")
    ]
    assert (name, org, version) == (APP_NAME, "BinaryBot1Min", __version__)
    assert style.lower() == "fusion"  # the same base look on every Windows version
    assert policy == "PassThrough"  # sharp text at 125 % / 150 % scaling
    assert icon_missing == "False"  # the window and task bar show the application icon


_LOCK_HOLDER = """
import sys, time
from pathlib import Path
from binary_bot.gui.app import acquire_single_instance

lock = acquire_single_instance(Path(sys.argv[1]))
print("locked" if lock else "refused", flush=True)
time.sleep(120)
"""


def _python_env() -> dict[str, str]:
    src = str(Path(entry.__file__).resolve().parents[1])
    return {
        **os.environ,
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join(filter(None, [src, os.environ.get("PYTHONPATH")])),
    }


def test_a_lock_left_behind_by_a_crashed_process_is_taken_over(tmp_path: Path) -> None:
    """A real second process holds the lock, then dies without releasing it (a crash or a kill)."""
    data = tmp_path / "data"
    data.mkdir()
    holder = subprocess.Popen(
        [sys.executable, "-c", _LOCK_HOLDER, str(data)],
        stdout=subprocess.PIPE,
        text=True,
        env=_python_env(),
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "locked"
        assert acquire_single_instance(data) is None  # held by a live process: refused
        holder.kill()  # no chance to unlock
        holder.wait(timeout=20)
        assert (data / LOCK_FILE_NAME).exists()  # the dead process left its lock file behind
        lock = acquire_single_instance(data)
        assert lock is not None  # ... which is recognised as stale, so the user is not locked out
        lock.unlock()
    finally:
        if holder.poll() is None:
            holder.kill()
            holder.wait(timeout=20)
        if holder.stdout is not None:
            holder.stdout.close()


# ------------------------------------------------------------------------ clean-up and failure paths


def test_a_failing_clean_up_step_does_not_stop_the_remaining_ones(
    boot: Callable[..., Application], tmp_path: Path
) -> None:
    application = boot(api=waiting_api(), discovery=FakeDiscovery([EXE]))
    ran: list[str] = []

    def failing() -> None:
        ran.append("failing")
        raise OSError("file is in use")

    application.cleanups.append(lambda: ran.append("last registered"))
    application.cleanups.append(failing)
    application.window._close_done = True
    application.window.close()
    application.release()
    assert ran == ["failing", "last registered"]  # reverse order; one failure does not matter
    assert application.cleanups == []
    lock = acquire_single_instance(tmp_path / "data")  # ... and the earlier steps still ran
    assert lock is not None
    lock.unlock()
    log = (tmp_path / "data" / "logs" / "binary_bot.log").read_text(encoding="utf-8")
    records = [json.loads(line) for line in log.splitlines()]
    (warning,) = [r for r in records if r["message"] == "clean-up step failed"]
    assert warning["severity"] == "WARNING" and warning["exception"]["type"] == "OSError"


def test_a_start_that_fails_late_hides_its_window_and_releases_everything(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(self: EngineRuntime) -> None:
        raise RuntimeError("the engine refused to start")

    monkeypatch.setattr(EngineRuntime, "start", refuse)
    data = tmp_path / "data"
    with pytest.raises(RuntimeError, match="the engine refused to start"):
        bootstrap(Options(data_dir=data, autostart=True, install_hooks=False), api=waiting_api())
    windows = [w for w in QApplication.topLevelWidgets() if isinstance(w, MainWindow)]
    assert windows and not any(w.isVisible() for w in windows)  # no half-working window stays up
    lock = acquire_single_instance(data)
    assert lock is not None  # the next start is not locked out
    lock.unlock()
    assert not [
        h
        for h in logging.getLogger(ROOT_LOGGER_NAME).handlers
        if getattr(h, "_binary_bot_handler", False)
    ]


def test_a_clean_up_step_that_fails_during_a_failed_start_never_hides_the_real_error(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(self: EngineRuntime) -> None:
        raise RuntimeError("the real problem")

    def broken_cleanup() -> None:
        raise OSError("clean-up problem")

    monkeypatch.setattr(EngineRuntime, "start", refuse)
    monkeypatch.setattr(entry, "shutdown_logging", broken_cleanup)  # registered as a clean-up step
    data = tmp_path / "data"
    with pytest.raises(RuntimeError, match="the real problem"):  # not the clean-up's OSError
        bootstrap(Options(data_dir=data, autostart=True, install_hooks=False), api=waiting_api())
    lock = acquire_single_instance(data)
    assert lock is not None  # the steps after the broken one still ran
    lock.unlock()
    monkeypatch.undo()
    shutdown_logging()


def test_the_metatrader_package_status_distinguishes_unsupported_importable_and_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: False)
    assert entry._mt5_package_status() == f"not applicable on {sys.platform}"
    monkeypatch.setattr(entry, "mt5_package_supported", lambda: True)
    monkeypatch.setattr(entry.importlib, "import_module", lambda name: object())
    assert entry._mt5_package_status() == "importable"

    def missing(name: str) -> object:
        raise ImportError(f"No module named {name!r}")

    monkeypatch.setattr(entry.importlib, "import_module", missing)
    assert entry._mt5_package_status() == "MISSING: No module named 'MetaTrader5'"


# --------------------------------------------------------------- self-check: what it proves about the build


def test_the_parser_offers_the_native_platform_for_the_self_check() -> None:
    assert build_parser().parse_args(["--self-check"]).self_check_platform == "offscreen"
    args = build_parser().parse_args(["--self-check", "--self-check-platform", "native"])
    assert args.self_check_platform == "native"
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--self-check-platform", "wayland"])


def test_the_qt_platform_is_prepared_as_requested() -> None:
    env: dict[str, str] = {}
    assert entry.prepare_qt_platform("offscreen", env) == "offscreen" and env == {
        "QT_QPA_PLATFORM": "offscreen"
    }
    env = {"QT_QPA_PLATFORM": "minimal"}  # an explicit choice of the caller is respected
    assert entry.prepare_qt_platform("offscreen", env) == "minimal"
    env = {"QT_QPA_PLATFORM": "offscreen"}  # e.g. a CI-wide setting must not defeat a native check
    assert entry.prepare_qt_platform("native", env) == "native" and env == {}


@pytest.mark.parametrize(
    ("requested", "system", "expected"),
    [
        ("offscreen", "win32", "offscreen"),
        ("offscreen", "linux", "offscreen"),
        (
            "native",
            "win32",
            "windows",
        ),  # the real plugin, qwindows.dll, must be the one that loaded
        ("native", "darwin", "cocoa"),
        ("native", "linux", None),  # X11 or Wayland: nothing to assert
    ],
)
def test_the_expected_qt_platform_for_each_request(
    requested: str, system: str, expected: str | None
) -> None:
    assert entry.expected_qt_platform(requested, system) == expected


def test_the_self_check_report_describes_the_runtime_and_the_install_layout(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    assert run_self_check(Options(), None, platform="offscreen") == EXIT_OK
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["qt_platform"] == "offscreen" and checks["qt_platform_matches_request"] is True
    assert checks["qt_platform_requested"] == "offscreen"
    assert checks["frozen"] is False and checks["data_dir_outside_install_dir"] is True
    assert checks["qt_version"] and checks["pyside_version"]
    assert any("offscreen" in name for name in checks["qt_plugins"]["platforms"])
    assert isinstance(checks["startup_seconds"], float) and checks["startup_seconds"] >= 0
    assert isinstance(checks["shutdown_seconds"], float) and checks["shutdown_seconds"] >= 0
    assert checks["default_data_dir"] and checks["install_dir"] and checks["working_directory"]


def test_the_self_check_fails_when_the_default_data_folder_would_be_inside_the_install_folder(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    install = Path(entry.__file__).resolve().parent
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    real_resolve = entry.resolve_data_dir
    # Only the *default* location is moved into the install folder; an explicit override (the scratch
    # folder the self-check really uses) is untouched, so nothing is created inside the source tree.
    monkeypatch.setattr(
        entry,
        "resolve_data_dir",
        lambda override=None: real_resolve(override) if override else install / "data",
    )
    assert run_self_check(Options(), None, platform="offscreen") == EXIT_FAILED
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["data_dir_outside_install_dir"] is False


def test_the_self_check_fails_when_the_requested_platform_is_not_the_one_that_loaded(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Simulates "native requested, but the Windows plugin did not load": the report must say so."""
    monkeypatch.setattr(entry, "RealMt5Api", waiting_api)
    monkeypatch.setattr(entry, "EXPECTED_NATIVE_PLATFORM", {sys.platform: "windows"})
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)  # restored afterwards by monkeypatch
    # The QApplication of this test session already exists (offscreen), so nothing new is loaded.
    assert run_self_check(Options(), None, platform="native") == EXIT_FAILED
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert checks["qt_platform"] == "offscreen" and checks["qt_platform_matches_request"] is False


def test_paths_in_the_report_never_contain_the_windows_user_name() -> None:
    layout = entry.install_layout(
        executable=Path(r"C:\Users\Alice\Apps\BinaryBot1Min\BinaryBot1Min.exe"),
        frozen=True,
        data_dir=Path(r"C:\Users\Alice\AppData\Local\BinaryBot1Min"),
        cwd=Path(r"C:\Users\Alice\Desktop"),
    )
    text = json.dumps(layout)
    assert "Alice" not in text and "<user>" in text
    assert layout["frozen"] is True


def test_the_install_layout_check_handles_case_and_separators() -> None:
    inside = entry.is_within(Path("/opt/App/Data"), Path("/opt/app"))
    assert inside is (
        sys.platform == "win32"
    )  # Windows paths are case-insensitive, Linux ones are not
    assert entry.is_within(Path("/opt/app/_internal/x"), Path("/opt/app")) is True
    assert (
        entry.is_within(Path("/opt/application"), Path("/opt/app")) is False
    )  # a sibling, not a child
    assert entry.is_within(Path("/opt/app"), Path("/opt/app")) is True


# ------------------------------------------------------------------------------------ --diagnose


def test_the_parser_knows_the_diagnose_flags_and_their_defaults() -> None:
    plain = build_parser().parse_args([])
    assert plain.diagnose is False and plain.diagnose_allow_launch is False
    assert (
        plain.diagnose_duration == entry.DIAGNOSE_DEFAULT_SECONDS and plain.diagnose_output is None
    )
    args = build_parser().parse_args(
        [
            "--diagnose",
            "--diagnose-duration",
            "30",
            "--diagnose-output",
            "r.json",
            "--diagnose-allow-launch",
        ]
    )
    assert args.diagnose and args.diagnose_duration == 30.0 and args.diagnose_allow_launch
    assert str(args.diagnose_output) == "r.json"


def test_main_dispatches_diagnose_with_its_options(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake(options: Options, **kwargs: Any) -> int:
        seen.append({"data_dir": options.data_dir, **kwargs})
        return 5

    monkeypatch.setattr(entry, "run_diagnose", fake)
    code = entry.main(
        [
            "--diagnose",
            "--data-dir",
            "D:/x",
            "--diagnose-duration",
            "45",
            "--diagnose-output",
            "o.json",
        ]
    )
    assert code == 5
    assert seen == [
        {
            "data_dir": Path("D:/x"),
            "duration_s": 45.0,
            "output": Path("o.json"),
            "allow_launch": False,
        }
    ]


def test_main_passes_allow_launch_through_to_the_diagnose_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bool] = []
    monkeypatch.setattr(
        entry, "run_diagnose", lambda options, **kwargs: seen.append(kwargs["allow_launch"]) or 0
    )
    entry.main(["--diagnose", "--diagnose-allow-launch"])
    entry.main(["--diagnose"])
    assert seen == [True, False]


@pytest.mark.parametrize("seconds", ["0", "4.9", "3601", "-10"])
def test_a_diagnose_duration_outside_the_allowed_range_is_a_usage_error(
    seconds: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as refused:
        entry.main(["--diagnose", "--diagnose-duration", seconds])
    assert refused.value.code == EXIT_USAGE_ERROR
    assert "--diagnose-duration must be between" in capsys.readouterr().err
