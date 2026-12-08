"""Diagnostics page: connection, server clock, timing, resources, per-instrument health, stored events."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    DataQualityStatus,
    Direction,
    HealthStatus,
    StrategyId,
)
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.pages.diagnostics import DiagnosticsPage, cell_text
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    CandidateRepository,
    ConnectionEventRepository,
    OperationalEventRepository,
)
from fixtures.gui_support import (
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


def make_page(qtbot: QtBot, db: Database, runner: BackgroundRunner) -> DiagnosticsPage:
    page = DiagnosticsPage(db, runner, list(SYMBOLS))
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
    page = DiagnosticsPage(_BrokenDb(), runner, list(SYMBOLS))  # type: ignore[arg-type]
    qtbot.addWidget(page)
    load(qtbot, page)
    assert page.funnel_label.text().startswith("Could not read the stored events: ")
    assert "database is locked" in page.funnel_label.text()
