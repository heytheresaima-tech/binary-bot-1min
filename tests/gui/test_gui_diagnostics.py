"""Diagnostics page: connection, server clock, timing, resources, per-instrument health, stored events."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtWidgets import QFileDialog, QLabel
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    DataQualityStatus,
    Direction,
    HealthStatus,
    StrategyId,
)
from binary_bot.diagnostics.report import DiagnosticReport, build_report
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.pages.diagnostics import DiagnosticsPage, ReportExport, cell_text
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    CandidateRepository,
    ConnectionEventRepository,
    OperationalEventRepository,
)
from fixtures.diagnostics_inputs import make_inputs
from fixtures.gui_support import (
    NOW,
    SYMBOLS,
    make_analysis,
    make_clock_diag,
    make_connection,
    make_health,
    make_rejected,
    make_snapshot,
)

pytestmark = pytest.mark.gui

TIMEOUT = 20_000  # long on purpose: a wait returns as soon as its condition holds


def sample_export(folder: Path) -> ReportExport:
    """TEST DOUBLE of the main window's export hook: a report built from the sample inputs."""
    return ReportExport(
        build=lambda: build_report(make_inputs(), NOW), folder=folder, now=lambda: NOW
    )


def make_page(
    qtbot: QtBot,
    db: Database,
    runner: BackgroundRunner,
    export: ReportExport | None = None,
) -> DiagnosticsPage:
    page = DiagnosticsPage(db, runner, list(SYMBOLS), export=export or sample_export(Path(".")))
    qtbot.addWidget(page)
    page.resize(1200, 900)
    return page


def load(qtbot: QtBot, page: DiagnosticsPage) -> None:
    with qtbot.waitSignal(page.events_loaded, timeout=TIMEOUT):
        page.refresh()


def rows_of(table: Any) -> list[list[str]]:
    return [
        [cell_text(table, r, c) for c in range(table.columnCount())]
        for r in range(table.rowCount())
    ]


def test_connection_details_and_the_retry_button_follow_the_connection_state(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.show()
    page.apply_connection(
        make_connection(
            ConnectionState.RECONNECTING,
            detail="terminal closed unexpectedly",
            path=r"C:\Program Files\MetaTrader 5\terminal64.exe",
            attempt=3,
        )
    )
    assert page.connection_pill.text() == "RECONNECTING" and page.connection_pill.tone == "warn"
    assert page.connection_detail.text() == "terminal closed unexpectedly"
    assert (
        page.terminal_label.full_text().endswith("terminal64.exe")
        and page.attempt_label.text() == "3"
    )
    assert page.retry_button.isEnabled()
    with qtbot.waitSignal(page.retry_requested, timeout=20_000):
        page.retry_button.click()
    page.apply_connection(make_connection(ConnectionState.CONNECTED))
    assert page.connection_pill.tone == "ok" and not page.retry_button.isEnabled()
    assert page.connection_detail.text() == "connected"  # no detail: the reason is shown
    assert page.attempt_label.text() == "\u2014" and page.terminal_label.full_text() == "\u2014"
    page.apply_connection(
        make_connection(ConnectionState.ERROR, detail="No MetaTrader 5 terminal found")
    )
    assert page.connection_pill.tone == "bad" and page.retry_button.isEnabled()


NOTICE = (
    r"Configured MT5 path does not exist: D:\gone\terminal64.exe. Using C:\MT5\terminal64.exe "
    "instead. Fix or clear the terminal path in Settings."
)


def test_a_terminal_path_that_was_not_used_shows_a_notice_until_it_is_gone(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    """Audit finding F18: the fallback to another terminal must be visible in the window."""
    page = make_page(qtbot, gui_db, runner)
    page.show()
    assert not page.connection_notice.isVisible() and page.connection_notice.text() == ""
    page.apply_connection(
        make_connection(ConnectionState.CONNECTED, path=r"C:\MT5\terminal64.exe", notice=NOTICE)
    )
    assert page.connection_notice.isVisible() and page.connection_notice.text() == NOTICE
    assert page.connection_notice.property("role") == "banner"  # the amber warning style
    assert page.connection_pill.tone == "ok"  # it works; the notice is not an error
    page.apply_connection(make_connection(ConnectionState.CONNECTED, path=r"C:\MT5\terminal64.exe"))
    assert not page.connection_notice.isVisible() and page.connection_notice.text() == ""
    page.set_connection(
        ConnectionState.CONNECTED, "x", None, 0, NOTICE
    )  # also through the live path
    assert page.connection_notice.isVisible()
    page.set_connection(ConnectionState.CONNECTED, "x", None)  # the notice argument is optional
    assert not page.connection_notice.isVisible()


def test_the_clock_tiles_show_the_measured_offset_and_never_a_guess(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_clock(make_clock_diag(ClockStatus.VERIFIED, 7200))
    assert (
        page.tiles["clock"].value.text() == "Verified"
        and page.tiles["clock"].value.property("tone") == "ok"
    )
    assert page.tiles["offset"].value.text() == "UTC+02:00"
    assert page.tiles["offset"].hint.text() == "22 fresh tick sample(s)"
    assert page.tiles["skew"].value.text() == "140 ms"
    page.apply_clock(make_clock_diag(ClockStatus.UNVERIFIED, None))
    assert (
        page.tiles["offset"].value.text() == "unverified"
        and page.tiles["skew"].value.text() == "\u2014"
    )
    page.apply_clock(make_clock_diag(ClockStatus.DRIFT_EXCESSIVE, 7200))
    assert page.tiles["clock"].value.text() == "Drift Excessive"
    assert page.tiles["clock"].value.property("tone") == "bad"


def test_the_latest_analysis_timing_is_shown_with_its_instrument(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(make_analysis("GBPUSD", scheduler_delay_ms=230.0))
    assert (
        page.tiles["scheduler"].value.text() == "230 ms"
        and page.tiles["scheduler"].hint.text() == "GBPUSD"
    )
    assert page.tiles["processing"].value.text() == "38 ms"


def test_resource_tiles_flag_a_full_queue_and_dead_workers(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.show()
    page.apply_health(make_health())
    t = page.tiles
    assert (t["p50"].value.text(), t["p95"].value.text(), t["mt5"].value.text()) == (
        "41 ms",
        "88 ms",
        "7 ms",
    )
    assert t["queue"].value.text() == "0 / 32" and t["queue"].value.property("tone") == ""
    assert t["workers"].value.text() == "6 / 6" and t["cpu"].value.text() == "4%"
    assert t["memory"].value.text() == "212 MB" and t["memory"].hint.text() == "14 threads"
    assert not page.health_messages.isVisible()
    page.apply_health(
        make_health(
            queue_depth=32,
            workers_alive=4,
            messages=("GBPUSD: stale tick", "worker bb-analysis-2 stopped"),
            mt5_response_ms=None,
        )
    )
    assert (
        t["queue"].value.property("tone") == "bad" and t["workers"].value.property("tone") == "bad"
    )
    assert t["mt5"].value.text() == "\u2014"
    assert page.health_messages.isVisible()
    assert (
        page.health_messages.text()
        == "\u2022 GBPUSD: stale tick\n\u2022 worker bb-analysis-2 stopped"
    )
    page.apply_health(make_health())  # recovered: the tone and the messages clear again
    assert t["queue"].value.property("tone") == "" and not page.health_messages.isVisible()


def test_each_instrument_is_listed_in_configured_order_with_its_own_health(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_instruments(
        {
            "USDJPY": make_snapshot(
                "USDJPY",
                health=HealthStatus.DEGRADED,
                health_detail="no tick for 45 s",
                data=DataQualityStatus.STALE,
            ),
            "EURUSD": make_snapshot("EURUSD"),
            "XAUUSD": make_snapshot(
                "XAUUSD", health=HealthStatus.FAILED, health_detail="history failed"
            ),
        }
    )
    assert rows_of(page.instrument_table) == [
        ["EURUSD", "OK", "OK", "Data healthy."],
        ["USDJPY", "DEGRADED", "STALE", "no tick for 45 s"],
        ["XAUUSD", "FAILED", "OK", "history failed"],  # unknown to the configuration: listed last
    ]
    page.apply_instrument(
        make_snapshot(
            "GBPUSD",
            health_detail="",
            data_detail="gap of 2 candles",
            data=DataQualityStatus.GAP_DETECTED,
        )
    )
    rows = rows_of(page.instrument_table)
    assert [r[0] for r in rows] == ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
    assert rows[1] == [
        "GBPUSD",
        "OK",
        "GAP DETECTED",
        "gap of 2 candles",
    ]  # the data reason when no health text


def test_stored_events_and_the_candidate_funnel_are_loaded_from_the_database(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    connections = ConnectionEventRepository(gui_db)
    connections.add("DISCONNECTED", "CONNECTING", "start")
    connections.add("CONNECTING", "ERROR", "failed", "No MetaTrader 5 terminal found")
    OperationalEventRepository(gui_db).add("WARNING", "scheduler", "late candle", symbol="EURUSD")
    OperationalEventRepository(gui_db).add("ERROR", "storage", "disk full")
    reasons_a = ("L5_volatility_validation: spread too wide",)
    reasons_b = ("L7_strategy_agreement: single strategy",)
    CandidateRepository(gui_db).insert_many(
        [
            make_rejected(target=1_800_000_060, reasons=reasons_a),
            make_rejected(target=1_800_000_120, reasons=reasons_a),
            make_rejected(target=1_800_000_180, reasons=reasons_b),
            make_rejected(
                "GBPUSD",
                StrategyId.ADVANCED_PRICE_ACTION,
                Direction.PUT,
                1_800_000_060,
                reasons=reasons_a,
            ),
        ]
    )
    page = make_page(qtbot, gui_db, runner)
    load(qtbot, page)
    connection_rows = rows_of(page.connection_events)
    assert [r[1:] for r in connection_rows] == [  # newest first
        ["CONNECTING", "ERROR", "No MetaTrader 5 terminal found"],
        ["DISCONNECTED", "CONNECTING", "start"],
    ]
    assert connection_rows[0][0][:2] == "20" and "T" not in connection_rows[0][0]
    assert [r[1:] for r in rows_of(page.operational_events)] == [
        ["ERROR", "storage", "disk full"],
        ["WARNING", "scheduler / EURUSD", "late candle"],
    ]
    assert page.funnel_label.text().startswith("4 candidate(s) evaluated")
    assert "0 passed every layer, 4 were rejected" in page.funnel_label.text()
    assert rows_of(page.rejection_table) == [
        ["L5_volatility_validation", "3"],
        ["L7_strategy_agreement", "1"],
    ]


def test_an_empty_database_says_nothing_has_been_evaluated(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    load(qtbot, page)
    assert page.funnel_label.text() == "No candidate has been evaluated yet."
    assert page.connection_events.rowCount() == 0 and page.rejection_table.rowCount() == 0


def test_opening_the_page_refreshes_the_stored_events(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    ConnectionEventRepository(gui_db).add("A", "B", "why")
    page = make_page(qtbot, gui_db, runner)
    with qtbot.waitSignal(page.events_loaded, timeout=TIMEOUT):
        page.show()
    assert page.connection_events.rowCount() == 1


class _BrokenDb:
    """TEST DOUBLE: every read fails like a locked database file."""

    def query_all(self, *_a: object, **_k: object) -> list[Any]:
        raise sqlite3.OperationalError("database is locked")

    def query_one(self, *_a: object, **_k: object) -> Any:
        raise sqlite3.OperationalError("database is locked")


def test_unreadable_events_are_reported_not_hidden(qtbot: QtBot, runner: BackgroundRunner) -> None:
    page = DiagnosticsPage(
        _BrokenDb(),  # type: ignore[arg-type]
        runner,
        list(SYMBOLS),
        export=sample_export(Path(".")),
    )
    qtbot.addWidget(page)
    load(qtbot, page)
    assert page.funnel_label.text().startswith("Could not read the stored events: ")
    assert "database is locked" in page.funnel_label.text()


# ------------------------------------------------------------------------------ export


def choose_file(monkeypatch: pytest.MonkeyPatch, answer: Path | None) -> list[str]:
    """Stands in for the native save dialog; records the file name it was offered."""
    offered: list[str] = []

    def fake_dialog(_parent: object, _title: str, suggested: str, _filter: str) -> tuple[str, str]:
        offered.append(suggested)
        return (str(answer) if answer else "", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_dialog))
    return offered


def test_exporting_writes_the_report_where_the_user_chose(
    qtbot: QtBot,
    gui_db: Database,
    runner: BackgroundRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = make_page(qtbot, gui_db, runner, sample_export(tmp_path / "reports"))
    target = tmp_path / "elsewhere" / "mine.json"
    offered = choose_file(monkeypatch, target)
    with qtbot.waitSignal(page.export_finished, timeout=TIMEOUT) as finished:
        page.export_button.click()
    # the dialog opens in the reports folder with a time-stamped name
    assert offered == [str(tmp_path / "reports" / "diagnostics-20261207T100000Z.json")]
    assert finished.args == [str(target)]
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["mode"] == "headless diagnose run" and len(data["symbols"]) == 5
    assert target.with_suffix(".txt").read_text(encoding="utf-8").startswith("Binary Bot 1 Min")
    # the user is told what happened, and can export again
    assert page.export_pill.text() == "Saved" and page.export_pill.tone == "ok"
    assert page.export_pill.isVisibleTo(page) and page.export_status.isVisibleTo(page)
    assert (
        str(target) in page.export_status.full_text()
        and "mine.txt" in page.export_status.full_text()
    )
    assert page.export_button.isEnabled()


def test_an_exported_report_holds_no_user_name_or_account_data(
    qtbot: QtBot,
    gui_db: Database,
    runner: BackgroundRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sample terminal lives under C:\\Users\\Alice; what reaches the disk must not say so."""
    page = make_page(qtbot, gui_db, runner, sample_export(tmp_path))
    target = tmp_path / "r.json"
    choose_file(monkeypatch, target)
    with qtbot.waitSignal(page.export_finished, timeout=TIMEOUT):
        page.export_button.click()
    written = target.read_text(encoding="utf-8") + target.with_suffix(".txt").read_text(
        encoding="utf-8"
    )
    assert "Alice" not in written and "<user>" in written
    for forbidden in ("password", "login", "balance", "equity"):
        assert forbidden not in written.lower()


def test_cancelling_the_save_dialog_exports_nothing(
    qtbot: QtBot,
    gui_db: Database,
    runner: BackgroundRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[int] = []

    def build() -> DiagnosticReport:
        built.append(1)
        return build_report(make_inputs(), NOW)

    folder = tmp_path / "reports"
    page = make_page(qtbot, gui_db, runner, ReportExport(build, folder, lambda: NOW))
    choose_file(monkeypatch, None)
    with qtbot.assertNotEmitted(page.export_finished), qtbot.assertNotEmitted(page.export_failed):
        page.export_button.click()
        qtbot.wait(150)
    assert built == [] and not folder.exists()
    assert not page.export_status.isVisibleTo(page) and page.export_button.isEnabled()


def test_the_report_is_built_off_the_window_thread_and_the_button_waits(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner, tmp_path: Path
) -> None:
    """Building reads the engine and the database: it must never run on, or freeze, the window."""
    started, release = threading.Event(), threading.Event()
    threads: list[int] = []

    def slow_build() -> DiagnosticReport:
        threads.append(threading.get_ident())
        started.set()
        assert release.wait(timeout=20)
        return build_report(make_inputs(), NOW)

    page = make_page(qtbot, gui_db, runner, ReportExport(slow_build, tmp_path, lambda: NOW))
    page.show()
    page.export_report(tmp_path / "a.json")
    assert started.wait(timeout=20)
    # still building: the window answers, the button is off, a second request is ignored
    assert not page.export_button.isEnabled()
    assert page.export_status.full_text().startswith("Building the report")
    assert page.export_status.isVisibleTo(page) and not page.export_pill.isVisibleTo(page)
    page.export_report(tmp_path / "b.json")
    with qtbot.waitSignal(page.export_finished, timeout=TIMEOUT):
        release.set()
    assert threads and threads[0] != threading.get_ident() and len(threads) == 1
    assert (tmp_path / "a.json").is_file() and not (tmp_path / "b.json").exists()
    assert page.export_button.isEnabled()
    # and the next export works again
    release.set()
    with qtbot.waitSignal(page.export_finished, timeout=TIMEOUT):
        page.export_report(tmp_path / "c.json")
    assert (tmp_path / "c.json").is_file()


def test_a_place_that_cannot_be_written_is_reported_not_swallowed(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner, tmp_path: Path
) -> None:
    blocker = tmp_path / "plain file"
    blocker.write_text("x")
    page = make_page(qtbot, gui_db, runner, sample_export(tmp_path))
    with qtbot.waitSignal(page.export_failed, timeout=TIMEOUT) as failed:
        page.export_report(blocker / "r.json")  # a file cannot contain a folder
    assert failed.args and failed.args[0]
    assert page.export_pill.text() == "Not saved" and page.export_pill.tone == "bad"
    assert page.export_pill.isVisibleTo(page) and page.export_status.isVisibleTo(page)
    assert "could not be written" in page.export_status.full_text()
    assert failed.args[0] in page.export_status.full_text()
    assert page.export_button.isEnabled()  # the user can pick another place


def test_a_report_that_cannot_be_built_is_reported_not_swallowed(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner, tmp_path: Path
) -> None:
    def broken() -> DiagnosticReport:
        raise RuntimeError("the engine could not be read")

    page = make_page(qtbot, gui_db, runner, ReportExport(broken, tmp_path, lambda: NOW))
    with qtbot.waitSignal(page.export_failed, timeout=TIMEOUT) as failed:
        page.export_report(tmp_path / "r.json")
    assert failed.args == ["the engine could not be read"]
    assert page.export_pill.tone == "bad" and not (tmp_path / "r.json").exists()


def test_the_page_tells_the_user_what_a_report_contains_and_what_it_never_does(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    text = " ".join(w.text() for w in page.findChildren(QLabel) if "Export a report" in w.text())
    assert "never contains your login, password, balance" in text
    assert "user name is removed" in text and "broker's company" in text
    assert page.export_button.toolTip().startswith("Export a report")


def test_the_main_window_exports_a_report_of_the_live_engine(
    qtbot: QtBot,
    make_window: Callable[..., Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end through the real window: the stand-in engine is asked, off the window thread."""
    window, env, _bridge = make_window()
    window.show_page("diagnostics")
    target = tmp_path / "from-window.json"
    offered = choose_file(monkeypatch, target)
    with qtbot.waitSignal(window.diagnostics.export_finished, timeout=TIMEOUT):
        window.diagnostics.export_button.click()
    # asked once, for the open window, and not on the window's own thread
    assert [mode for mode, _ in env.engine.report_requests] == ["interactive window"]
    assert env.engine.report_requests[0][1] != threading.get_ident()
    # suggested next to the other data of this installation, named by the application's clock
    assert offered == [str(env.paths.reports_dir / "diagnostics-20261207T100000Z.json")]
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["mode"] == "interactive window"
    assert data["application"] == {"version": "9.9.9", "frozen": False}  # what the context carries
    assert data["generated_at_utc"].startswith("2026-12-07T10:00:00")
    assert any("Diagnostics page" in note for note in data["notes"])
