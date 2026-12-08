"""The main window: navigation, live events from the bus, hand-offs between pages, shutdown, state."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import timedelta

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from binary_bot.configuration.settings import AppSettings, UiSettings
from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    Direction,
    EngineState,
    HealthStatus,
    OutcomeResult,
)
from binary_bot.core.events import (
    ClockDiagnosticsUpdated,
    ConnectionStateChanged,
    EngineStateChanged,
    ErrorOccurred,
    HealthReportUpdated,
    InstrumentStatusUpdated,
    SignalOutcomeResolved,
    SignalPublished,
    StartupProgress,
)
from binary_bot.core.exceptions import DatabaseError
from binary_bot.core.models import SignalOutcome
from binary_bot.gui.bridge import EventBridge
from binary_bot.gui.main_window import (
    FOOTER_DEFAULT,
    GEOMETRY_KEY,
    PAGE_KEY,
    PAGES,
    MainWindow,
)
from binary_bot.gui.styles.theme import HIGH_CONTRAST, tone_color
from binary_bot.gui.viewmodels.signal_table_model import FEED_COLUMNS
from binary_bot.infrastructure.database.repositories import SignalRepository, UiStateRepository
from fixtures.factories import make_signal
from fixtures.gui_support import (
    NOW,
    GuiEnv,
    StubEngine,
    make_analysis,
    make_clock_diag,
    make_connection,
    make_health,
    make_snapshot,
    seed_signals,
)

pytestmark = pytest.mark.gui

TIMEOUT = 20_000  # long on purpose: a wait returns as soon as its condition holds
WindowFactory = Callable[..., tuple[MainWindow, GuiEnv, EventBridge]]


def pump(qtbot: QtBot, condition: Callable[[], bool]) -> None:
    qtbot.waitUntil(condition, timeout=TIMEOUT)


# --------------------------------------------------------------------------------- construction


def test_the_window_opens_on_the_dashboard_with_one_card_per_instrument(
    make_window: WindowFactory,
) -> None:
    window, _env, _ = make_window()
    assert window.windowTitle() == "Binary Bot 1 Min  9.9.9"
    assert window.current_page == "dashboard" and window.stack.currentWidget() is window.dashboard
    assert list(window.dashboard.cards) == ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD"]
    assert [b.text() for b in window.nav_buttons.values()] == [title for _, title in PAGES]
    assert window.nav_buttons["dashboard"].isChecked()
    assert "v9.9.9" in window.header.subtitle.text()
    assert window.footer_label.text() == FOOTER_DEFAULT and "never places orders" in FOOTER_DEFAULT
    assert window.minimumWidth() >= 900 and window.minimumHeight() >= 600


def test_only_the_configured_instruments_get_cards(make_window: WindowFactory) -> None:
    settings = AppSettings()
    settings = settings.model_copy(
        update={"market": settings.market.model_copy(update={"instruments": ["EURUSD", "AUDUSD"]})}
    )
    window, _env, _ = make_window(settings)
    assert list(window.dashboard.cards) == ["EURUSD", "AUDUSD"] and window.symbols == [
        "EURUSD",
        "AUDUSD",
    ]
    assert window.analysis.symbol_combo.count() == 2


def test_the_window_starts_from_what_the_engine_already_knows(make_window: WindowFactory) -> None:
    engine = StubEngine(
        state=EngineState.DEGRADED,
        conn=make_connection(ConnectionState.CONNECTED, path=r"C:\MT5\terminal64.exe"),
        snapshots={"GBPUSD": make_snapshot("GBPUSD", bid=1.267, ask=1.2672, phase="NO_SIGNAL")},
    )
    window, _env, _ = make_window(engine=engine)
    assert window.header.connection_pill.text() == "MT5 connected"
    assert window.header.engine_pill.text() == "Engine degraded"
    assert window.header.clock_pill.text() == "Clock verified  \u00b7  server UTC+02:00"
    assert window.dashboard.cards["GBPUSD"].bid_label.text() == "1.26700"
    assert window.diagnostics.terminal_label.full_text() == r"C:\MT5\terminal64.exe"
    assert window.diagnostics.instrument_table.rowCount() == 1
    assert window.diagnostics.tiles["workers"].value.text() == "6 / 6"


def test_signals_stored_earlier_fill_the_feed_after_a_restart(
    qtbot: QtBot, make_window: WindowFactory, gui_db: object
) -> None:
    seed_signals(gui_db)  # type: ignore[arg-type]
    window, _env, _ = make_window()
    pump(qtbot, lambda: not window.dashboard.feed_is_empty)
    assert window.dashboard.model.rowCount() == 5
    assert window.dashboard.model.rows[0].signal.symbol == "EURUSD"  # newest first


def test_start_up_warnings_are_shown_as_an_alert(make_window: WindowFactory) -> None:
    window, _env, _ = make_window(
        warnings=[
            "settings invalid: defaults loaded.",
            "Previous file preserved as config.json.corrupt",
        ]
    )
    assert window.alert_pill.isVisible() and window.alert_pill.text() == "Attention"
    assert window.alert_pill.tone == "warn"
    assert (
        window.footer_label.text() == "Previous file preserved as config.json.corrupt"
    )  # the latest
    clean, _env2, _ = make_window()
    assert clean.alert_pill.isHidden() and clean.footer_label.text() == FOOTER_DEFAULT


# -------------------------------------------------------------------------------------- navigation


def test_the_sidebar_and_keyboard_shortcuts_switch_pages(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, _env, _ = make_window()
    for index, (key, _title) in enumerate(PAGES):
        window.nav_buttons[key].click()
        assert window.current_page == key and window.stack.currentIndex() == index
        assert window.nav_buttons[key].isChecked()
        assert window.stack.currentWidget().isVisible()
    window.show_page("dashboard")
    QTest.keyClick(window, Qt.Key.Key_3, Qt.KeyboardModifier.ControlModifier)
    assert window.current_page == "history" and window.nav_buttons["history"].isChecked()
    QTest.keyClick(window, Qt.Key.Key_6, Qt.KeyboardModifier.ControlModifier)
    assert window.current_page == "settings"
    QTest.keyClick(window, Qt.Key.Key_1, Qt.KeyboardModifier.ControlModifier)
    assert window.current_page == "dashboard"


def test_f5_refreshes_the_page_being_viewed(qtbot: QtBot, make_window: WindowFactory) -> None:
    window, env, _ = make_window()
    window.show_page("history")
    pump(qtbot, lambda: window.history.model.rowCount() == 0 and window.history._loaded_once)
    SignalRepository(env.db).insert(make_signal(signal_id="BB1M-F5-SIGNAL-1"))
    with qtbot.waitSignal(window.history.loaded, timeout=TIMEOUT):
        QTest.keyClick(window, Qt.Key.Key_F5)
    assert window.history.model.rowCount() == 1
    window.show_page("settings")
    QTest.keyClick(window, Qt.Key.Key_F5)  # a page without refresh(): nothing happens, no error
    assert window.current_page == "settings"


# --------------------------------------------------------------------------- live events (bus -> GUI)


def test_connection_engine_and_clock_events_update_the_header_and_diagnostics(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window(engine=StubEngine(state=EngineState.STARTING))
    env.engine.conn = make_connection(
        ConnectionState.ERROR, path=r"C:\MT5\terminal64.exe", attempt=2
    )  # type: ignore[attr-defined]
    env.bus.publish(
        ConnectionStateChanged(
            old=ConnectionState.CONNECTING,
            new=ConnectionState.ERROR,
            reason="failed",
            detail="No MetaTrader 5 terminal found",
        )
    )
    pump(qtbot, lambda: window.header.connection_pill.text() == "MT5 error")
    assert window.header.retry_button.isVisible()
    assert window.diagnostics.connection_detail.text() == "No MetaTrader 5 terminal found"
    assert window.diagnostics.attempt_label.text() == "2"
    env.bus.publish(
        EngineStateChanged(
            old=EngineState.STARTING, new=EngineState.WAITING_FOR_MT5, message="no terminal"
        )
    )
    pump(qtbot, lambda: window.header.engine_pill.text() == "Waiting for MT5")
    assert window.header.engine_pill.toolTip() == "no terminal"
    env.bus.publish(
        ClockDiagnosticsUpdated(diagnostics=make_clock_diag(ClockStatus.DRIFT_WARNING, 10800))
    )
    pump(qtbot, lambda: "drift warning" in window.header.clock_pill.text())
    assert "UTC+03:00" in window.header.clock_pill.text()
    assert window.diagnostics.tiles["offset"].value.text() == "UTC+03:00"


def test_a_terminal_path_notice_is_shown_at_start_up_and_follows_live_connection_events(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    notice = "Configured MT5 path does not exist: D:\\gone. Using C:\\MT5 instead. Fix or clear it."
    engine = StubEngine(
        conn=make_connection(
            ConnectionState.CONNECTED, path=r"C:\MT5\terminal64.exe", notice=notice
        )
    )
    window, env, _ = make_window(engine=engine)
    assert window.diagnostics.connection_notice.text() == notice  # from the first snapshot
    env.engine.conn = make_connection(ConnectionState.RECONNECTING, path=r"C:\MT5\terminal64.exe")  # type: ignore[attr-defined]
    env.bus.publish(
        ConnectionStateChanged(
            old=ConnectionState.CONNECTED,
            new=ConnectionState.RECONNECTING,
            reason="lost",
            detail="",
        )
    )
    pump(qtbot, lambda: window.diagnostics.connection_pill.text() == "RECONNECTING")
    assert window.diagnostics.connection_notice.text() == ""  # the new snapshot has nothing to say
    env.engine.conn = make_connection(  # type: ignore[attr-defined]
        ConnectionState.CONNECTED, path=r"C:\MT5\terminal64.exe", notice=notice
    )
    env.bus.publish(
        ConnectionStateChanged(
            old=ConnectionState.RECONNECTING,
            new=ConnectionState.CONNECTED,
            reason="connected",
            detail="",
        )
    )
    pump(qtbot, lambda: window.diagnostics.connection_pill.text() == "CONNECTED")
    assert window.diagnostics.connection_notice.text() == notice


def test_an_instrument_update_reaches_its_card_and_the_diagnostics_table(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    env.bus.publish(
        InstrumentStatusUpdated(
            snapshot=make_snapshot(
                "USDJPY",
                bid=149.512,
                ask=149.52,
                digits=3,
                health=HealthStatus.DEGRADED,
                health_detail="slow ticks",
            )
        )
    )
    pump(qtbot, lambda: window.dashboard.cards["USDJPY"].bid_label.text() == "149.512")
    assert window.dashboard.cards["USDJPY"].health_pill.tone == "warn"
    assert window.diagnostics.instrument_table.item(0, 3).text() == "slow ticks"
    env.bus.publish(InstrumentStatusUpdated(snapshot=make_snapshot("XAUUSD")))  # not monitored
    qtbot.wait(100)
    assert "XAUUSD" not in window.dashboard.cards


def test_an_analysis_updates_the_card_the_analysis_page_and_the_timing_tiles(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    env.bus.publish(
        InstrumentStatusUpdated(snapshot=make_snapshot("EURUSD", phase="WAITING_FOR_CANDLE"))
    )
    pump(qtbot, lambda: window.dashboard.cards["EURUSD"].chip_text == "WAITING")  # the engine is up
    env.bus.publish(make_analysis("EURUSD", headline="L7_strategy_agreement: single strategy"))
    pump(qtbot, lambda: window.dashboard.cards["EURUSD"].chip_text == "NO SIGNAL")
    assert (
        window.dashboard.cards["EURUSD"].headline.full_text()
        == "L7_strategy_agreement: single strategy"
    )
    assert window.analysis.verdict_chip.text() == "NO SIGNAL"
    assert window.diagnostics.tiles["scheduler"].value.text() == "212 ms"


def test_a_published_signal_reaches_card_feed_history_and_footer(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    signal = make_signal(
        symbol="GBPUSD",
        direction=Direction.PUT,
        quality=0.66,
        generated_at=NOW,
        signal_id="BB1M-LIVE-SIGNAL-1",
    )
    SignalRepository(env.db).insert(signal)  # the engine stores before it publishes
    window.show_page("history")
    pump(qtbot, lambda: window.history._loaded_once)
    env.bus.publish(SignalPublished(signal=signal))
    pump(qtbot, lambda: window.dashboard.model.rowCount() == 1)
    assert "PUT" in window.dashboard.cards["GBPUSD"].chip_text
    assert window.footer_label.text().startswith("New signal: GBPUSD PUT, quality score 0.66")
    assert "Decide manually." in window.footer_label.text()
    pump(qtbot, lambda: window.history.model.rowCount() == 1)  # the visible history reloaded
    assert window.history.model.rows[0].signal.signal_id == "BB1M-LIVE-SIGNAL-1"


def test_a_proxy_outcome_updates_the_feed_and_the_card(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    signal = make_signal(symbol="EURUSD", generated_at=NOW, signal_id="BB1M-OUTCOME-1")
    env.bus.publish(SignalPublished(signal=signal))
    pump(qtbot, lambda: window.dashboard.model.rowCount() == 1)
    outcome = SignalOutcome(
        signal.signal_id,
        OutcomeResult.LOSS,
        1.1,
        1.0995,
        NOW + timedelta(minutes=2),
        "proxy-mt5-bid-v1",
    )
    env.bus.publish(SignalOutcomeResolved(outcome=outcome, symbol="EURUSD"))
    pump(
        qtbot,
        lambda: (
            window.dashboard.cards["EURUSD"].last_signal_label.full_text().endswith("LOSS (proxy)")
        ),
    )
    assert (
        window.dashboard.model.data(
            window.dashboard.model.index(0, window.dashboard.model.columnCount() - 1)
        )
        == "LOSS (proxy)"
    )


def test_health_reports_and_start_up_progress_are_shown(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    env.bus.publish(
        HealthReportUpdated(report=make_health(queue_depth=32, messages=("GBPUSD: stale tick",)))
    )
    pump(qtbot, lambda: window.diagnostics.tiles["queue"].value.text() == "32 / 32")
    assert window.diagnostics.health_messages.text() == "\u2022 GBPUSD: stale tick"
    env.bus.publish(
        StartupProgress(step_index=2, step_total=8, step_name="Opening database", status="RUNNING")
    )
    pump(qtbot, window.startup.isVisible)
    assert "step 2 of 8: Opening database" in window.startup.title.text()
    for i in range(1, 9):
        env.bus.publish(StartupProgress(step_index=i, step_total=8, step_name="s", status="OK"))
    pump(qtbot, lambda: not window.startup.isVisible())


def test_errors_are_surfaced_as_warnings_or_as_fatal_errors(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    env.bus.publish(ErrorOccurred(source="scheduler", message="missed a candle", symbol="USDCHF"))
    pump(qtbot, window.alert_pill.isVisible)
    assert window.alert_pill.text() == "Attention" and window.alert_pill.tone == "warn"
    assert window.footer_label.text() == "scheduler / USDCHF: missed a candle"
    env.bus.publish(ErrorOccurred(source="storage", message="disk full", fatal=True))
    pump(qtbot, lambda: window.alert_pill.text() == "Error")
    assert window.alert_pill.tone == "bad" and window.footer_label.text() == "storage: disk full"


def test_malformed_payloads_are_ignored(make_window: WindowFactory) -> None:
    window, _env, _ = make_window()
    window._on_clock(object())  # no diagnostics attribute
    window._on_instrument("not a snapshot")
    window._on_settings_saved("not settings")
    assert window.current_page == "dashboard"


# ------------------------------------------------------------------------------ hand-offs between pages


def test_double_clicking_a_feed_row_opens_that_signal_in_the_history(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    seeded = seed_signals(env.db)
    signal = seeded["s2"]
    env.bus.publish(SignalPublished(signal=signal))  # type: ignore[arg-type]
    pump(qtbot, lambda: window.dashboard.model.rowCount() >= 1)
    window.dashboard.feed_view.doubleClicked.emit(window.dashboard.model.index(0, 0))
    assert window.current_page == "history"
    pump(qtbot, lambda: window.history.detail.signal_id == "BB1M-SEED-S2-GBPUSD")
    assert window.history.model.rowCount() == 1


def test_clicking_an_instrument_card_opens_its_live_analysis(
    make_window: WindowFactory, qtbot: QtBot
) -> None:
    window, _env, _ = make_window()
    qtbot.mouseClick(
        window.dashboard.cards["AUDUSD"], Qt.MouseButton.LeftButton, pos=QPoint(15, 15)
    )
    assert window.current_page == "analysis" and window.analysis.symbol == "AUDUSD"
    assert window.nav_buttons["analysis"].isChecked()


def test_the_retry_buttons_ask_the_engine_to_reconnect(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    broken = StubEngine(
        conn=make_connection(ConnectionState.ERROR, detail="No MetaTrader 5 terminal found")
    )
    window, env, _ = make_window(engine=broken)
    assert window.header.retry_button.isVisible()  # only offered while there is something to retry
    qtbot.mouseClick(window.header.retry_button, Qt.MouseButton.LeftButton)
    assert env.engine.retries == 1  # type: ignore[attr-defined]
    window.diagnostics.retry_button.click()
    assert env.engine.retries == 2  # type: ignore[attr-defined]


def test_there_is_nothing_to_retry_while_connected(make_window: WindowFactory) -> None:
    window, env, _ = make_window()  # the stub engine reports a healthy connection
    assert window.header.retry_button.isHidden()
    assert not window.diagnostics.retry_button.isEnabled()
    window.diagnostics.retry_button.click()  # a disabled button does nothing
    assert env.engine.retries == 0  # type: ignore[attr-defined]


# ------------------------------------------------------------------------------------- settings


def test_saving_a_new_theme_applies_it_immediately_everywhere(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    signal = make_signal(
        symbol="EURUSD", direction=Direction.CALL, generated_at=NOW, signal_id="BB1M-THEME-1"
    )
    env.bus.publish(SignalPublished(signal=signal))
    pump(qtbot, lambda: window.dashboard.model.rowCount() == 1)
    direction_column = list(FEED_COLUMNS).index("direction")
    index = window.dashboard.model.index(0, direction_column)
    before = window.dashboard.model.data(index, Qt.ItemDataRole.ForegroundRole).color().name()
    app = QApplication.instance()
    assert app is not None
    sheet_before = app.styleSheet()

    page = window.settings_page
    page.editor("ui.theme").setCurrentText("high_contrast")  # type: ignore[attr-defined]
    page.editor("ui.ui_scale_percent").setValue(120)  # type: ignore[attr-defined]
    assert page.save()

    assert app.styleSheet() != sheet_before and HIGH_CONTRAST.surface in app.styleSheet()
    assert env.ctx.settings.ui == UiSettings(theme="high_contrast", ui_scale_percent=120)  # type: ignore[attr-defined]
    after = window.dashboard.model.data(index, Qt.ItemDataRole.ForegroundRole).color().name()
    assert (
        after == tone_color(HIGH_CONTRAST, "call") and after != before
    )  # existing rows recoloured
    assert env.store.load().settings.ui.theme == "high_contrast"


# ------------------------------------------------------------------------------------ shutdown


def test_closing_stops_the_engine_off_the_gui_thread_then_closes_the_window(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, bridge = make_window()
    assert window.close() is False  # the first request only starts the shutdown; the window stays
    assert not window._close_done
    assert window.footer_label.text().startswith("Shutting down")
    assert not window.isEnabled()  # nothing can be clicked while the engine winds down
    pump(qtbot, lambda: window._close_done)
    pump(qtbot, lambda: not window.isVisible())
    assert env.engine.stopped == 1  # type: ignore[attr-defined]
    assert env.engine.stop_threads and env.engine.stop_threads[0] != threading.get_ident()  # type: ignore[attr-defined]
    assert bridge._unsubscribe is None  # the bridge stopped listening


def test_a_second_close_request_during_shutdown_does_not_stop_the_engine_twice(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    window.close()
    window.close()
    window.close()
    pump(qtbot, lambda: window._close_done)
    assert env.engine.stopped == 1  # type: ignore[attr-defined]


def test_the_window_still_closes_when_stopping_the_engine_fails(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window(engine=StubEngine(stop_raises=True))
    window.close()
    pump(qtbot, lambda: window._close_done)
    pump(qtbot, lambda: not window.isVisible())
    assert env.engine.stopped == 1  # type: ignore[attr-defined]


def test_the_window_position_and_page_are_remembered_for_the_next_start(
    qtbot: QtBot, make_window: WindowFactory
) -> None:
    window, env, _ = make_window()
    window.show_page("diagnostics")
    window.resize(1111, 777)
    window.close()
    pump(qtbot, lambda: window._close_done)
    state = UiStateRepository(env.db)
    assert state.get(PAGE_KEY) == "diagnostics" and state.get(GEOMETRY_KEY)
    second, _env2, _ = make_window()  # same database: starts where the user left off
    assert second.current_page == "diagnostics"
    assert second.nav_buttons["diagnostics"].isChecked()


def test_unreadable_saved_state_falls_back_to_the_dashboard(make_window: WindowFactory) -> None:
    _window, env, _ = make_window()
    state = UiStateRepository(env.db)
    state.set(PAGE_KEY, "a page that no longer exists")
    state.set(GEOMETRY_KEY, "!!!not base64 geometry!!!")
    second, _env2, _ = make_window()
    assert second.current_page == "dashboard"


def test_a_broken_state_store_never_stops_the_window_from_opening_or_closing(
    make_window: WindowFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Remembering the window position is a convenience: its failure must not cost the user the app."""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise DatabaseError("database is locked")

    monkeypatch.setattr(UiStateRepository, "get", broken)
    monkeypatch.setattr(UiStateRepository, "set", broken)
    with caplog.at_level("WARNING", logger="binary_bot.gui.main_window"):
        window, _env, _ = make_window()
        assert window.current_page == "dashboard"  # fell back to the default page
        window.close()  # saving the position fails too, and shutdown still goes ahead
    messages = [r.getMessage() for r in caplog.records]
    assert "could not restore window state" in messages
    assert "could not save window state" in messages
