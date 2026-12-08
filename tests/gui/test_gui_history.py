"""History page: loading, search, filters, sorting, paging, evidence, CSV export, error handling."""

from __future__ import annotations

import csv
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import Direction
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.pages import history as history_module
from binary_bot.gui.pages.history import NO_MATCH, NONE_YET, PAGE_SIZE, HistoryPage
from binary_bot.gui.styles.theme import HIGH_CONTRAST
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import SignalRepository
from fixtures.clocks import ManualClock
from fixtures.factories import make_signal
from fixtures.gui_support import NOW, SYMBOLS, seed_signals

pytestmark = pytest.mark.gui

TIMEOUT = 20_000  # long on purpose: a wait returns as soon as its condition holds


def make_page(qtbot: QtBot, db: Database, runner: BackgroundRunner) -> HistoryPage:
    page = HistoryPage(db, runner, list(SYMBOLS), ManualClock(NOW))
    qtbot.addWidget(page)
    page.resize(1200, 760)
    return page


def open_page(qtbot: QtBot, page: HistoryPage) -> None:
    with qtbot.waitSignal(page.loaded, timeout=TIMEOUT):
        page.show()  # the first show loads the data


def ids(page: HistoryPage) -> list[str]:
    return [r.signal.signal_id.split("-")[2] for r in page.model.rows]  # BB1M-SEED-S1-EURUSD -> S1


def reload(qtbot: QtBot, page: HistoryPage, action: Any) -> None:
    with qtbot.waitSignal(page.loaded, timeout=TIMEOUT):
        action()


def test_opening_the_page_loads_the_stored_signals_newest_first(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    assert ids(page) == ["S1", "S2", "S3", "S4", "S5"]
    assert page.status.full_text().startswith("Showing 1-5 of 5 signal(s)")
    assert "proxy" in page.status.full_text() and "not a broker result" in page.status.full_text()
    assert page.view.isVisible() and not page.empty.isVisible()
    assert not page.prev_button.isEnabled() and not page.next_button.isEnabled()
    outcome_col = page.model.columnCount() - 1
    shown = [page.model.data(page.model.index(r, outcome_col)) for r in range(5)]
    assert shown == ["WIN (proxy)", "LOSS (proxy)", "PENDING", "TIE (proxy)", "UNRESOLVED"]


def test_an_empty_database_says_no_signal_has_been_published_yet(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    assert page.status.full_text() == "Loading..."
    open_page(qtbot, page)
    assert page.empty.isVisible() and not page.view.isVisible()
    assert page.empty.text() == NONE_YET and page.status.full_text() == "0 signals"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("gbpusd", ["S2"]),  # instrument, case-insensitive
        ("structure", ["S2", "S4"]),  # strategy id
        ("range", ["S2", "S4", "S5"]),  # regime
        ("s3 explanation", ["S3"]),  # explanation text
        ("BB1M-SEED-S5", ["S5"]),  # signal id
        ("nothing like this", []),
    ],
)
def test_the_search_box_filters_after_a_short_pause(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner, text: str, expected: list[str]
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    reload(qtbot, page, lambda: page.search.setText(text))
    assert ids(page) == expected
    if not expected:
        assert page.empty.text() == NO_MATCH and page.empty.isVisible()  # filters active: say so


def test_typing_quickly_triggers_one_query_not_one_per_key(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    loads: list[int] = []
    page.loaded.connect(loads.append)
    for partial in ("e", "eu", "eur", "eurusd"):
        page.search.setText(partial)
    qtbot.waitUntil(lambda: bool(loads), timeout=TIMEOUT)
    qtbot.wait(400)
    assert loads == [2]  # only the final text was queried: S1 and S5 are EURUSD


def test_each_filter_narrows_the_list(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)

    reload(
        qtbot, page, lambda: page.symbol_combo.setCurrentIndex(page.symbol_combo.findData("EURUSD"))
    )
    assert ids(page) == ["S1", "S5"]
    reload(
        qtbot,
        page,
        lambda: page.direction_combo.setCurrentIndex(
            page.direction_combo.findData(Direction.PUT.value)
        ),
    )
    assert ids(page) == ["S5"]
    reload(qtbot, page, page.reset_button.click)
    assert ids(page) == ["S1", "S2", "S3", "S4", "S5"]

    reload(
        qtbot,
        page,
        lambda: page.direction_combo.setCurrentIndex(
            page.direction_combo.findData(Direction.CALL.value)
        ),
    )
    assert ids(page) == ["S1", "S3"]
    reload(qtbot, page, page.reset_button.click)

    reload(
        qtbot,
        page,
        lambda: page.period_combo.setCurrentIndex(page.period_combo.findText("Last 24 hours")),
    )
    assert ids(page) == ["S1", "S2"]  # relative to the injected clock, not the wall clock
    reload(
        qtbot,
        page,
        lambda: page.period_combo.setCurrentIndex(page.period_combo.findText("Last 30 days")),
    )
    assert ids(page) == ["S1", "S2", "S3", "S4"]
    reload(qtbot, page, page.reset_button.click)

    for label_text, expected in (
        ("Pending", ["S3"]),
        ("Win (proxy)", ["S1"]),
        ("Loss (proxy)", ["S2"]),
        ("Tie (proxy)", ["S4"]),
        ("Unresolved", ["S5"]),
    ):
        reload(
            qtbot,
            page,
            lambda t=label_text: page.outcome_combo.setCurrentIndex(page.outcome_combo.findText(t)),
        )
        assert ids(page) == expected, label_text


def test_reset_filters_clears_every_control_and_reloads_everything(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    reload(qtbot, page, lambda: page.search.setText("gbpusd"))
    page.symbol_combo.blockSignals(True)
    page.symbol_combo.setCurrentIndex(1)
    page.symbol_combo.blockSignals(False)
    reload(qtbot, page, page.reset_button.click)
    assert page.search.text() == "" and page.symbol_combo.currentIndex() == 0
    assert len(ids(page)) == 5


def test_clicking_a_column_header_sorts_and_clicking_again_reverses(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    quality = (
        page.model.columnCount() - 1 - 1 - 1
    )  # time, symbol, direction, quality, strategies, outcome
    quality = [page.model.column_key(c) for c in range(page.model.columnCount())].index("quality")
    reload(qtbot, page, lambda: page._on_header_clicked(quality))
    assert ids(page) == ["S4", "S1", "S5", "S2", "S3"]  # best score first
    header = page.view.horizontalHeader()
    assert (
        header.sortIndicatorSection() == quality
        and header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
    )
    reload(qtbot, page, lambda: page._on_header_clicked(quality))
    assert ids(page) == ["S3", "S2", "S5", "S1", "S4"]
    assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
    symbol = [page.model.column_key(c) for c in range(page.model.columnCount())].index("symbol")
    reload(qtbot, page, lambda: page._on_header_clicked(symbol))
    assert ids(page)[0] == "S4"  # AUDUSD first, ascending
    # a column the database cannot sort by leaves the order alone
    strategies = [page.model.column_key(c) for c in range(page.model.columnCount())].index(
        "strategies"
    )
    before = ids(page)
    page._on_header_clicked(strategies)
    qtbot.wait(100)
    assert ids(page) == before


def test_paging_walks_through_the_whole_history(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    repo = SignalRepository(gui_db)
    total = PAGE_SIZE * 2 + 30
    for n in range(total):
        assert repo.insert(
            make_signal(
                generated_at=NOW - timedelta(seconds=n),
                target_server=1_800_000_000 + 60 * n,
                signal_id=f"BB1M-PAGE-{n:04d}",
            )
        )
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    assert page.model.rowCount() == PAGE_SIZE
    assert f"Showing 1-{PAGE_SIZE} of {total}" in page.status.full_text()
    assert page.next_button.isEnabled() and not page.prev_button.isEnabled()
    reload(qtbot, page, page.next_button.click)
    assert page.model.rows[0].signal.signal_id == f"BB1M-PAGE-{PAGE_SIZE:04d}"
    assert f"Showing {PAGE_SIZE + 1}-{PAGE_SIZE * 2} of {total}" in page.status.full_text()
    assert page.prev_button.isEnabled() and page.next_button.isEnabled()
    reload(qtbot, page, page.next_button.click)
    assert page.model.rowCount() == 30 and not page.next_button.isEnabled()
    page.next_button.click()  # disabled button: nothing happens
    page._page(+1)  # and the guard holds even when called directly
    assert page._offset == PAGE_SIZE * 2
    reload(qtbot, page, page.prev_button.click)
    assert page.model.rows[0].signal.signal_id == f"BB1M-PAGE-{PAGE_SIZE:04d}"
    reload(qtbot, page, lambda: page.search.setText("PAGE-00"))  # a new search starts from page one
    assert page._offset == 0


def test_selecting_a_row_shows_its_evidence_and_outcome(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    assert page.detail.signal_id is None and page.detail.empty.isVisible()
    page.view.selectRow(1)
    assert page.detail.signal_id == "BB1M-SEED-S2-GBPUSD"
    assert page.detail.field_text("outcome").startswith("LOSS (proxy)")
    assert page.detail.explanation.text() == "s2 explanation for GBPUSD"
    page.view.selectRow(2)
    assert page.detail.field_text("outcome").startswith("Pending")
    page.view.clearSelection()
    assert page.detail.signal_id is None or page.detail.signal_id == "BB1M-SEED-S3-USDJPY"
    reload(qtbot, page, page.refresh_button.click)
    assert page.detail.signal_id is None  # the table was rebuilt: no stale detail


def test_show_signal_jumps_to_one_signal_and_selects_it(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    reload(qtbot, page, lambda: page.direction_combo.setCurrentIndex(2))  # PUT only: would hide S1
    assert "S1" not in ids(page)
    reload(qtbot, page, lambda: page.show_signal("BB1M-SEED-S1-EURUSD"))
    assert ids(page) == ["S1"] and page.direction_combo.currentIndex() == 0  # filters were cleared
    assert page.detail.signal_id == "BB1M-SEED-S1-EURUSD"
    assert page.view.selectionModel().selectedRows()[0].row() == 0
    reload(qtbot, page, lambda: page.show_signal("BB1M-DOES-NOT-EXIST"))
    assert ids(page) == [] and page.empty.text() == NO_MATCH


def test_a_hidden_page_reloads_when_next_shown_instead_of_working_in_the_background(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    page.hide()
    SignalRepository(gui_db).insert(
        make_signal(
            generated_at=NOW + timedelta(minutes=5),
            target_server=1_800_009_000,
            signal_id="BB1M-SEED-S9-LATE",
        )
    )
    loads: list[int] = []
    page.loaded.connect(loads.append)
    page.notify_changed()  # hidden: only remembered
    qtbot.wait(150)
    assert loads == [] and page.model.rowCount() == 5
    reload(qtbot, page, page.show)  # shown: reloads now
    assert page.model.rowCount() == 6 and page.model.rows[0].signal.signal_id == "BB1M-SEED-S9-LATE"
    SignalRepository(gui_db).insert(
        make_signal(
            generated_at=NOW + timedelta(minutes=6),
            target_server=1_800_009_060,
            signal_id="BB1M-SEED-S10-LATER",
        )
    )
    reload(qtbot, page, page.notify_changed)  # visible: reloads immediately
    assert page.model.rowCount() == 7


def test_export_writes_exactly_the_filtered_rows_to_csv(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner, tmp_path: Path
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    reload(
        qtbot, page, lambda: page.symbol_combo.setCurrentIndex(page.symbol_combo.findData("EURUSD"))
    )
    target = tmp_path / "out.csv"
    with qtbot.waitSignal(page.export_finished, timeout=TIMEOUT) as blocker:
        page.export_csv(target)
    assert blocker.args == [str(target), 2]
    assert page.status.full_text() == f"Exported 2 signal(s) to {target}"
    with target.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["signal_id"] for r in rows] == ["BB1M-SEED-S1-EURUSD", "BB1M-SEED-S5-EURUSD"]
    first = rows[0]
    assert (
        first["direction"] == "CALL"
        and first["outcome_proxy"] == "WIN"
        and first["signal_quality_score"] == "0.7000"
    )
    assert first["strategies"] == "trend_continuation" and first["entry_price"] == "1.1"
    assert first["generated_at_utc"].endswith("+00:00") and first[
        "target_candle_open_utc"
    ].endswith("+00:00")
    assert rows[1]["outcome_proxy"] == "UNRESOLVED" and rows[1]["entry_price"] == ""


def test_the_export_button_asks_where_to_save_and_does_nothing_when_cancelled(
    qtbot: QtBot,
    gui_db: Database,
    runner: BackgroundRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    asked: list[str] = []
    target = tmp_path / "chosen.csv"

    def fake_dialog(_parent: object, _title: str, suggested: str, _filter: str) -> tuple[str, str]:
        asked.append(suggested)
        return (str(target), "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_dialog))
    with qtbot.waitSignal(page.export_finished, timeout=TIMEOUT):
        page.export_button.click()
    assert asked == ["binary-bot-signals-20261207-100000.csv"] and target.exists()
    target.unlink()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a: ("", "")))
    with qtbot.assertNotEmitted(page.export_finished):
        page.export_button.click()
        qtbot.wait(150)
    assert not target.exists()


def test_a_failed_export_is_reported_not_swallowed(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner, tmp_path: Path
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    page.export_csv(tmp_path)  # a directory cannot be opened as a file
    qtbot.waitUntil(lambda: page.status.full_text().startswith("Export failed"), timeout=TIMEOUT)


class _BrokenDb(Database):
    """TEST DOUBLE: every read fails like a locked database file."""

    def __init__(self) -> None:  # no real connection
        pass

    def query_all(self, *_a: object, **_k: object) -> list[Any]:
        raise sqlite3.OperationalError("database is locked")

    def query_one(self, *_a: object, **_k: object) -> Any:
        raise sqlite3.OperationalError("database is locked")


def test_a_database_error_is_shown_in_the_status_line(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    page = HistoryPage(_BrokenDb(), runner, list(SYMBOLS), ManualClock(NOW))
    qtbot.addWidget(page)
    page.show()
    qtbot.waitUntil(
        lambda: "Could not read the history" in page.status.full_text(), timeout=TIMEOUT
    )
    assert "database is locked" in page.status.full_text()


def test_the_history_follows_the_theme(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    page = make_page(qtbot, gui_db, runner)
    open_page(qtbot, page)
    page.set_palette(HIGH_CONTRAST)
    direction_col = [page.model.column_key(c) for c in range(page.model.columnCount())].index(
        "direction"
    )
    colour = page.model.data(page.model.index(0, direction_col), Qt.ItemDataRole.ForegroundRole)
    assert colour.color().name() == HIGH_CONTRAST.call  # S1 is a CALL
    assert history_module.PERIODS[0][1] is None
