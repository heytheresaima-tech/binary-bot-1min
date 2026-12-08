"""Header bar, start-up panel and the signal evidence view."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QTableView, QWidget
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    Direction,
    EngineState,
    OutcomeResult,
    StrategyId,
)
from binary_bot.core.events import StartupProgress
from binary_bot.core.models import SignalOutcome
from binary_bot.gui.styles.theme import set_tone
from binary_bot.gui.viewmodels.signal_table_model import (
    COLUMN_WIDTHS,
    HISTORY_COLUMNS,
    SignalTableModel,
)
from binary_bot.gui.widgets.common import (
    Card,
    ElidedLabel,
    EmptyState,
    Pill,
    ResponsiveGrid,
    align_headers,
    configure_columns,
    hbox,
    label,
    make_table,
)
from binary_bot.gui.widgets.header import HeaderBar
from binary_bot.gui.widgets.signal_detail import EMPTY_TEXT, SignalDetailView
from binary_bot.gui.widgets.startup_panel import StartupPanel
from fixtures.factories import make_signal
from fixtures.gui_support import NOW, make_clock_diag

pytestmark = pytest.mark.gui


# ----------------------------------------------------------------------------------------- header


def make_header(qtbot: QtBot) -> HeaderBar:
    header = HeaderBar("1.2.3")
    qtbot.addWidget(header)
    header.show()
    return header


def test_the_header_names_the_product_version_and_its_manual_nature(qtbot: QtBot) -> None:
    header = make_header(qtbot)
    assert header.title.text() == "Binary Bot 1 Min"
    assert "v1.2.3" in header.subtitle.text() and "no automatic trading" in header.subtitle.text()


@pytest.mark.parametrize(
    ("state", "tone"),
    [
        (ConnectionState.CONNECTED, "ok"),
        (ConnectionState.RECONNECTING, "warn"),
        (ConnectionState.ERROR, "bad"),
        (ConnectionState.DISCOVERING, "info"),
        (ConnectionState.DISCONNECTED, "neutral"),
    ],
)
def test_the_connection_pill_shows_the_real_connection_state(
    qtbot: QtBot, state: ConnectionState, tone: str
) -> None:
    header = make_header(qtbot)
    header.set_connection(state, "detail text", r"C:\MT5\terminal64.exe")
    assert header.connection_pill.text() == f"MT5 {state.value.replace('_', ' ').lower()}"
    assert header.connection_pill.tone == tone
    assert "detail text" in header.connection_pill.toolTip()
    assert r"C:\MT5\terminal64.exe" in header.connection_pill.toolTip()


def test_the_retry_button_appears_only_on_error_and_asks_for_a_retry(qtbot: QtBot) -> None:
    header = make_header(qtbot)
    assert not header.retry_button.isVisible()
    header.set_connection(ConnectionState.CONNECTED)
    assert not header.retry_button.isVisible()
    header.set_connection(ConnectionState.ERROR, "No MetaTrader 5 terminal found")
    assert header.retry_button.isVisible()
    with qtbot.waitSignal(header.retry_requested, timeout=20_000):
        header.retry_button.click()
    header.set_connection(ConnectionState.CONNECTING)
    assert not header.retry_button.isVisible()


def test_every_engine_and_clock_state_has_a_label(qtbot: QtBot) -> None:
    header = make_header(qtbot)
    seen = set()
    for state in EngineState:
        header.set_engine(state, "msg")
        seen.add(header.engine_pill.text())
    assert len(seen) == len(list(EngineState))  # distinct words, none missing (no KeyError)
    header.set_engine(EngineState.ERROR, "storage failure")
    assert header.engine_pill.tone == "bad" and header.engine_pill.toolTip() == "storage failure"
    for status in ClockStatus:
        header.set_clock(make_clock_diag(status, offset=None))
        assert header.clock_pill.text().startswith("Clock")


def test_the_clock_pill_shows_the_measured_server_offset_only_when_known(qtbot: QtBot) -> None:
    header = make_header(qtbot)
    header.set_clock(make_clock_diag(ClockStatus.VERIFIED, 7200))
    assert header.clock_pill.text() == "Clock verified  \u00b7  server UTC+02:00"
    assert (
        header.clock_pill.tone == "ok" and "22 fresh tick sample(s)" in header.clock_pill.toolTip()
    )
    assert "140 ms" in header.clock_pill.toolTip()
    header.set_clock(make_clock_diag(ClockStatus.UNVERIFIED, None))
    assert "server" not in header.clock_pill.text()  # never a guessed offset
    header.set_clock(make_clock_diag(ClockStatus.DRIFT_EXCESSIVE, 7200))
    assert header.clock_pill.tone == "bad"


def test_the_header_shows_utc_and_local_time(qtbot: QtBot) -> None:
    header = make_header(qtbot)
    header.tick(datetime(2026, 12, 7, 18, 5, 9, tzinfo=UTC))
    assert header.utc_label.text() == "UTC 18:05:09"
    assert header.local_label.text().startswith("Local ")


# --------------------------------------------------------------------------------- startup panel


def step(i: int, status: str, name: str = "Opening database", detail: str = "") -> StartupProgress:
    return StartupProgress(step_index=i, step_total=8, step_name=name, status=status, detail=detail)


def test_the_startup_panel_is_hidden_until_something_starts(qtbot: QtBot) -> None:
    panel = StartupPanel()
    qtbot.addWidget(panel)
    assert panel.isHidden()  # nothing is shown until a start-up step reports


def test_the_startup_panel_names_the_running_step_and_hides_when_all_are_done(qtbot: QtBot) -> None:
    panel = StartupPanel()
    qtbot.addWidget(panel)
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    panel.setParent(parent)
    panel.apply(step(1, "OK", "Loading settings"))
    panel.apply(step(2, "RUNNING", "Opening database", "applying migrations"))
    assert panel.isVisible() and panel.title.text() == "Starting up - step 2 of 8: Opening database"
    assert panel.detail.text() == "applying migrations" and panel.bar.value() == 1
    assert panel.bar.maximum() == 8
    for i in range(2, 9):
        panel.apply(step(i, "OK"))
    assert not panel.isVisible() and panel.bar.value() == 8


def test_a_failed_startup_step_stays_visible_with_its_reason(qtbot: QtBot) -> None:
    panel = StartupPanel()
    qtbot.addWidget(panel)
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    panel.setParent(parent)
    panel.apply(step(1, "OK"))
    panel.apply(step(2, "FAILED", "Connecting to MetaTrader 5", "No MetaTrader 5 terminal found"))
    assert panel.isVisible() and panel.property("tone") == "bad"
    assert "needs attention: Connecting to MetaTrader 5" in panel.title.text()
    assert panel.detail.text() == "No MetaTrader 5 terminal found"
    panel.apply(step(2, "FAILED", "Connecting to MetaTrader 5", ""))
    assert "Diagnostics" in panel.detail.text()  # a missing reason still points somewhere
    assert panel.steps[2][1] == "FAILED"


def test_skipped_steps_count_as_done(qtbot: QtBot) -> None:
    panel = StartupPanel()
    qtbot.addWidget(panel)
    panel.apply(step(1, "SKIPPED"))
    assert panel.bar.value() == 1


# ------------------------------------------------------------------------------------ signal detail


def make_detail(qtbot: QtBot) -> SignalDetailView:
    view = SignalDetailView()
    qtbot.addWidget(view)
    view.resize(520, 700)
    view.show()
    return view


def test_the_detail_view_starts_empty_and_clear_returns_to_it(qtbot: QtBot) -> None:
    view = make_detail(qtbot)
    assert view.empty.isVisible() and not view.content.isVisible()
    assert view.empty.text() == EMPTY_TEXT and view.signal_id is None
    view.show_signal(make_signal(), None)
    assert view.content.isVisible() and not view.empty.isVisible()
    view.clear()
    assert view.empty.isVisible() and view.signal_id is None


def test_the_detail_view_lays_out_the_evidence_behind_a_signal(qtbot: QtBot) -> None:
    view = make_detail(qtbot)
    signal = make_signal(
        direction=Direction.PUT,
        quality=0.6849,
        strategies=(StrategyId.STRUCTURE_LIQUIDITY, StrategyId.TREND_CONTINUATION),
        explanation="Bearish sweep of the previous high with M15 down.",
        signal_id="BB1M-DETAIL-1",
    )
    view.show_signal(signal, None)
    assert "PUT" in view.chip.text() and view.chip.property("tone") == "put"
    assert view.field_text("symbol").startswith("EURUSD") and "60 s expiry" in view.field_text(
        "symbol"
    )
    assert view.field_text("score").startswith("0.68") and "Not Win Probability" in view.field_text(
        "score"
    )
    assert view.field_text("strategies") == "Structure & Liquidity, Trend Continuation"
    assert view.field_text("clock") == "VERIFIED, offset UTC+02:00"
    assert view.field_text("id") == "BB1M-DETAIL-1" and view.signal_id == "BB1M-DETAIL-1"
    assert view.field_text("outcome").startswith("Pending")
    assert view.explanation.text() == "Bearish sweep of the previous high with M15 down."
    assert (
        "L1_data_integrity" in view.passed.text()
        and "strategy validation 0.60" in view.components.text()
    )
    assert "historical reliability" not in view.components.text()  # unknown values are not invented
    assert "not a broker result" in view.proxy_note.text()
    assert view.field_text("latency").startswith("350 ms")


def test_a_settled_outcome_is_shown_with_its_prices_and_labelled_proxy(qtbot: QtBot) -> None:
    view = make_detail(qtbot)
    signal = make_signal(signal_id="BB1M-DETAIL-2")
    outcome = SignalOutcome(
        signal.signal_id, OutcomeResult.LOSS, 1.08512, 1.08490, NOW, "proxy-v1", "tie band 0.1 pip"
    )
    view.show_signal(signal, outcome)
    text = view.field_text("outcome")
    assert text.startswith("LOSS (proxy)") and "entry 1.0851" in text and "expiry 1.0849" in text
    assert "tie band 0.1 pip" in text
    view.show_signal(
        signal,
        SignalOutcome(signal.signal_id, OutcomeResult.UNRESOLVED, None, None, NOW, "proxy-v1"),
    )
    assert view.field_text("outcome") == "UNRESOLVED"


def test_copy_id_puts_the_signal_id_on_the_clipboard(qtbot: QtBot) -> None:
    view = make_detail(qtbot)
    view.id_copy.click()  # nothing selected yet: must not fail
    view.show_signal(make_signal(signal_id="BB1M-COPY-ME-1"), None)
    view.id_copy.click()
    assert QApplication.clipboard().text() == "BB1M-COPY-ME-1"


# ---------------------------------------------------------------------------------- shared widgets


def test_a_pill_changes_text_tone_and_tooltip(qtbot: QtBot) -> None:
    pill = Pill("A", "neutral")
    qtbot.addWidget(pill)
    pill.set_state("B", "bad", "because")
    assert (pill.text(), pill.tone, pill.toolTip()) == ("B", "bad", "because")


def test_an_elided_label_keeps_its_full_text_and_shortens_the_display(qtbot: QtBot) -> None:
    lab = ElidedLabel()
    qtbot.addWidget(lab)
    lab.resize(80, 20)
    lab.show()
    lab.set_full_text("A rather long explanation that cannot possibly fit into eighty pixels")
    assert lab.full_text().startswith("A rather long")
    assert lab.text().endswith("\u2026") and len(lab.text()) < len(lab.full_text())
    assert lab.toolTip() == lab.full_text()  # the whole text is always one hover away
    lab.resize(900, 20)
    qtbot.waitUntil(lambda: lab.text() == lab.full_text(), timeout=20_000)
    lab.set_full_text("short", tooltip="custom")
    assert lab.toolTip() == "custom"


def test_a_card_exposes_a_body_layout_and_helpers_build_rows(qtbot: QtBot) -> None:
    card = Card(margins=8, spacing=3)
    qtbot.addWidget(card)
    first, second = label("x"), label("y", "h2", wrap=True, selectable=True)
    card.body.addLayout(hbox(first, 1, second, spacing=4))
    assert card.body.count() == 1 and isinstance(first, QLabel)
    flat = Card(flat=True)
    qtbot.addWidget(flat)
    set_tone(flat, "warn")
    assert flat.property("tone") == "warn"
    empty = EmptyState("nothing here")
    qtbot.addWidget(empty)
    assert empty.text() == "nothing here"


def test_the_responsive_grid_places_every_widget_exactly_once(qtbot: QtBot) -> None:
    grid = ResponsiveGrid(min_item_width=200, spacing=6)
    qtbot.addWidget(grid)
    items = [QLabel(str(i)) for i in range(5)]
    grid.set_widgets(items)
    grid.resize(1100, 200)
    grid.show()
    assert grid.columns == 5
    grid.resize(450, 200)
    qtbot.waitUntil(lambda: grid.columns == 2, timeout=20_000)
    positions = {grid._grid.getItemPosition(grid._grid.indexOf(w))[:2] for w in items}
    assert len(positions) == 5  # no widget lost or stacked on another


def test_table_headers_sit_over_their_cells_not_in_the_middle(qtbot: QtBot) -> None:
    """Qt centres header text and ignores ``text-align``: the helper sets it explicitly."""
    table = make_table(["Instrument", "Detail"])
    qtbot.addWidget(table)
    left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    assert table.horizontalHeader().defaultAlignment() == left
    numbers = make_table(["Group", "Signals", "Win rate"])
    qtbot.addWidget(numbers)
    align_headers(numbers, right=[1, 2])
    right = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    role = Qt.ItemDataRole.TextAlignmentRole
    assert numbers.model().headerData(1, Qt.Orientation.Horizontal, role) == right
    assert numbers.model().headerData(2, Qt.Orientation.Horizontal, role) == right
    assert numbers.model().headerData(0, Qt.Orientation.Horizontal, role) != right  # text column
    view = QTableView()  # the feed and the history configure their columns through this helper
    qtbot.addWidget(view)
    model = SignalTableModel(HISTORY_COLUMNS)
    view.setModel(model)
    configure_columns(view, HISTORY_COLUMNS, COLUMN_WIDTHS, "strategies")
    assert view.horizontalHeader().defaultAlignment() == left
    quality = list(HISTORY_COLUMNS).index("quality")
    assert model.headerData(quality, Qt.Orientation.Horizontal, role) == right  # numbers: right
    assert model.headerData(0, Qt.Orientation.Horizontal, role) == int(left)
