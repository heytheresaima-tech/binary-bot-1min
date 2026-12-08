"""Analytics: live forward results and stored backtests are separate, labelled, and honest."""

from __future__ import annotations

import functools
import random
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pytestqt.qtbot import QtBot

from binary_bot.backtesting.config import BacktestConfig, WalkForwardConfig
from binary_bot.backtesting.report import BacktestReport
from binary_bot.backtesting.runner import run_backtest
from binary_bot.configuration.settings import AppSettings, SettlementSettings
from binary_bot.core.enums import Direction, OutcomeResult
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.pages.analytics import (
    BACKTEST_BANNER,
    LIVE_BANNER,
    NO_BACKTESTS,
    NO_LIVE,
    SMALL_SAMPLE_WARNING,
    AnalyticsPage,
    BacktestTab,
    LiveData,
    LiveTab,
    StatsTable,
)
from binary_bot.gui.viewmodels.analytics import (
    GroupRow,
    backtest_view,
    reading,
    short_reading,
    summarise_live,
)
from binary_bot.gui.viewmodels.periods import hours_of_days, span_from_data
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import OutcomeRow, ReportRepository
from fixtures.backtest_data import ar1_series
from fixtures.clocks import ManualClock
from fixtures.gui_support import NOW, SYMBOLS, seed_signals

pytestmark = pytest.mark.gui

TIMEOUT = 20_000  # long on purpose: a wait returns as soon as its condition holds
SETTLEMENT = SettlementSettings()


def make_live(qtbot: QtBot, db: Database, runner: BackgroundRunner) -> LiveTab:
    tab = LiveTab(db, runner, list(SYMBOLS), lambda: SETTLEMENT, ManualClock(NOW))
    qtbot.addWidget(tab)
    tab.resize(1100, 900)
    tab.show()
    return tab


def make_backtests(qtbot: QtBot, db: Database, runner: BackgroundRunner) -> BacktestTab:
    tab = BacktestTab(db, runner)
    qtbot.addWidget(tab)
    tab.resize(1100, 800)
    tab.show()
    return tab


def reload(qtbot: QtBot, tab: LiveTab | BacktestTab, action: Any = None) -> None:
    with qtbot.waitSignal(tab.refreshed, timeout=TIMEOUT):
        (action or tab.refresh)()


@functools.cache
def _real_backtest() -> tuple[BacktestConfig, BacktestReport]:
    """One real (small) backtest of a synthetic AR(1) series, computed once for the whole module."""
    cfg = BacktestConfig(
        walk_forward=WalkForwardConfig(train_bars=1500, test_bars=600),
        min_trades_conclusive=100,
        min_segment_trades=20,
        causality_checks=2,
    )
    return cfg, run_backtest(ar1_series(5000, 0.3, seed=7), AppSettings(), cfg)


def stored_backtest(db: Database, label: str = "synthetic AR(1) sanity run") -> int:
    """Store that report exactly like ``binary-bot-backtest --store`` does."""
    cfg, report = _real_backtest()
    return ReportRepository(db).save(
        "backtest",
        label,
        [report.symbol],
        cfg.model_dump(mode="json"),
        dict(report.assumptions),
        report.to_dict(),
    )


def outcome_rows(wins: int, losses: int) -> list[OutcomeRow]:
    results = [OutcomeResult.WIN] * wins + [OutcomeResult.LOSS] * losses
    # Shuffled: independent trades. A run of wins followed by a run of losses is heavily clustered, and
    # the block bootstrap behind the verdict rightly refuses to call that an edge.
    random.Random(3).shuffle(results)
    return [
        OutcomeRow(
            f"BB1M-ROW-{i:05d}",
            "EURUSD",
            Direction.CALL,
            ("trend_continuation",),
            "RANGE | VOL_NORMAL",
            0.7,
            datetime(2026, 12, 1, tzinfo=UTC),
            result,
            "proxy-mt5-bid-v1",
        )
        for i, result in enumerate(results)
    ]


# --------------------------------------------------------------------------------------- live tab


def test_the_live_tab_is_labelled_as_forward_proxy_results(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    tab = make_live(qtbot, gui_db, runner)
    assert "LIVE FORWARD RESULTS" in LIVE_BANNER
    assert "not what any broker or platform paid out" in LIVE_BANNER
    assert tab.empty.isVisible() and tab.empty.text() == NO_LIVE  # nothing loaded yet: no numbers


def test_live_figures_are_computed_from_the_stored_proxy_outcomes(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    tab = make_live(qtbot, gui_db, runner)
    reload(qtbot, tab)
    # Default "Last 30 days": S1 WIN, S2 LOSS and S4 TIE are settled, S3 is pending, and S5 (40 days
    # old) is outside the period.
    assert tab.tile_signals.value.text() == "2"
    assert "1 tie(s), 0 unresolved" in tab.tile_signals.hint.text()
    assert tab.tile_winrate.value.text() == "50.0%"
    assert "95% interval" in tab.tile_winrate.hint.text()
    assert tab.tile_breakeven.value.text() == "55.6%"  # 1 / (1 + 0.80 payout)
    assert tab.tile_expectancy.value.text() == "-0.067"  # (+0.80 - 1.00 + 0.00) / 3 resolved trades
    assert tab.tile_pending.value.text() == "1"
    assert tab.sample_warning.isVisible() and tab.sample_warning.text() == SMALL_SAMPLE_WARNING
    assert tab.reading_label.text().startswith("Only 2 decided signal(s)")
    assert not tab.empty.isVisible()

    symbols = tab.tables["symbol"]
    assert [symbols.cell(r, 0) for r in range(symbols.rowCount())] == ["AUDUSD", "EURUSD", "GBPUSD"]
    assert [symbols.cell(1, c) for c in range(1, 6)] == [
        "1",
        "1",
        "0",
        "0",
        "100.0%",
    ]  # EURUSD: one win
    assert symbols.cell(1, 7) == "too few (1 decided)"
    strategies = tab.tables["strategy"]
    names = [strategies.cell(r, 0) for r in range(strategies.rowCount())]
    assert names == ["Advanced Price Action", "Structure & Liquidity", "Trend Continuation"]
    structure = names.index("Structure & Liquidity")  # S2 (loss) and S4 (tie) both credit it
    assert strategies.cell(structure, 1) == "2" and strategies.cell(structure, 3) == "1"
    regimes = tab.tables["regime"]
    assert {regimes.cell(r, 0) for r in range(regimes.rowCount())} == {"Range", "Strong uptrend"}
    quality = tab.tables["quality"]
    assert [quality.cell(r, 0) for r in range(quality.rowCount())] == [
        "below 0.65",  # S2 0.64
        "0.65 - 0.75",  # S1 0.70
        "0.75 - 0.85",  # S4 0.80
    ]


def test_changing_the_period_or_instrument_reloads_the_figures(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    tab = make_live(qtbot, gui_db, runner)
    reload(qtbot, tab)

    def pick_period(text: str) -> None:
        tab.period_combo.setCurrentIndex(tab.period_combo.findText(text))

    reload(qtbot, tab, lambda: pick_period("All time"))  # S5, 40 days old, now counts
    assert "1 tie(s), 1 unresolved" in tab.tile_signals.hint.text()
    eurusd = next(r for r in tab.data.summary.by_symbol if r.label == "EURUSD")  # type: ignore[union-attr]
    assert eurusd.stats.n_signals == 2 and eurusd.stats.unresolved == 1

    reload(qtbot, tab, lambda: pick_period("Last 7 days"))  # S1 win, S2 loss; S3 pending
    assert tab.tile_signals.value.text() == "2" and tab.tile_pending.value.text() == "1"
    assert "0 tie(s)" in tab.tile_signals.hint.text()

    reload(
        qtbot, tab, lambda: tab.symbol_combo.setCurrentIndex(tab.symbol_combo.findData("EURUSD"))
    )
    assert tab.tile_signals.value.text() == "1" and tab.tables["symbol"].rowCount() == 1
    assert tab.tile_pending.value.text() == "0"  # the pending signal is a USDJPY one
    assert tab.tile_winrate.value.text() == "100.0%"  # one win: shown, but flagged as meaningless
    assert tab.sample_warning.isVisible()

    reload(
        qtbot, tab, lambda: tab.symbol_combo.setCurrentIndex(tab.symbol_combo.findData("USDCHF"))
    )
    assert tab.empty.isVisible() and tab.reading_label.text() == "No settled signals yet."
    assert tab.tile_signals.value.text() == "0"


def test_a_large_enough_sample_drops_the_warning_and_states_the_reading(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    tab = make_live(qtbot, gui_db, runner)
    cases = (
        (200, 200, "Below break-even under the proxy assumptions."),
        (220, 180, "Not distinguishable from break-even under the proxy assumptions."),
        (260, 140, "Above break-even in this sample under the proxy assumptions"),
    )
    for wins, losses, expected in cases:
        summary = summarise_live(outcome_rows(wins, losses), SETTLEMENT, min_trades=300)
        tab._render(LiveData(summary, pending=0))
        assert not tab.sample_warning.isVisible(), (wins, losses)
        assert tab.reading_label.text().startswith(expected), (wins, losses)
        assert tab.tile_signals.value.text() == str(wins + losses)
    assert "needs independent validation" in tab.reading_label.text()  # never "profitable"
    assert short_reading(summary.overall) == "above break-even (proxy, unvalidated)"
    small = summarise_live(outcome_rows(120, 100), SETTLEMENT, min_trades=300)
    assert short_reading(small.overall) == "too few (220 decided)"
    assert reading(small.overall).startswith("Only 220 decided signal(s): far too few")


def test_a_database_error_is_reported_where_the_figures_would_be(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    tab = LiveTab(BrokenDb(), runner, list(SYMBOLS), lambda: SETTLEMENT, ManualClock(NOW))  # type: ignore[arg-type]
    qtbot.addWidget(tab)
    tab.show()
    reload(qtbot, tab)
    assert tab.reading_label.text().startswith("Could not read the results: ")
    assert "database is locked" in tab.reading_label.text()


class BrokenDb:
    """TEST DOUBLE: every read fails like a locked database file."""

    def query_all(self, *_a: object, **_k: object) -> list[Any]:
        raise sqlite3.OperationalError("database is locked")

    def query_one(self, *_a: object, **_k: object) -> Any:
        raise sqlite3.OperationalError("database is locked")


# ------------------------------------------------------------------------------------ stats table


def test_the_stats_table_fills_formats_and_never_returns_none(qtbot: QtBot) -> None:
    table = StatsTable()
    qtbot.addWidget(table)
    stats = summarise_live(outcome_rows(3, 1), SETTLEMENT, min_trades=300).overall
    table.fill([GroupRow("EURUSD", stats), GroupRow("Range", stats)])
    assert table.rowCount() == 2
    assert [table.cell(0, c) for c in range(8)][:6] == ["EURUSD", "4", "3", "1", "0", "75.0%"]
    assert table.cell(0, 6).endswith("%") and table.cell(0, 7) == "too few (4 decided)"
    assert table.cell(5, 5) == "" and table.cell(0, 99) == ""  # outside the table: empty, not None
    table.fill([])
    assert table.rowCount() == 0


# --------------------------------------------------------------------------------- backtests tab


def test_with_no_stored_backtest_the_tab_says_how_to_make_one(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    tab = make_backtests(qtbot, gui_db, runner)
    assert tab.empty.isVisible() and not tab.splitter.isVisible()
    reload(qtbot, tab)
    assert tab.empty.text() == NO_BACKTESTS
    assert "binary-bot-backtest --csv" in NO_BACKTESTS and "--store" in NO_BACKTESTS
    assert "prove nothing about future profit" in BACKTEST_BANNER


def test_a_stored_backtest_is_listed_with_its_verdict_partitions_and_assumptions(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    report_id = stored_backtest(gui_db)
    tab = make_backtests(qtbot, gui_db, runner)
    reload(qtbot, tab)
    assert tab.list.count() == 1 and tab.splitter.isVisible() and not tab.empty.isVisible()
    assert tab.list.item(0).text().startswith("EURUSD")
    assert (
        tab.detail_title.text()
        == f"EURUSD \u2014 synthetic AR(1) sanity run  (report #{report_id})"
    )
    assert tab.proxy_banner.text().startswith("PROXY BACKTEST")
    assert "does NOT reproduce any broker's" in tab.proxy_banner.text()
    stored = ReportRepository(gui_db).latest("backtest")[0]["report"]
    assert tab.verdict.text() == stored["verdict"]  # exactly what the backtest concluded
    assert "Walk-forward: " in tab.verdict_detail.text()
    assert [tab.partition_cell(r, 0) for r in range(tab.partitions.rowCount())] == [
        "train",
        "validation",
        "oos",
    ]
    oos = next(p for p in stored["partitions"] if p["name"] == "oos")
    assert tab.partition_cell(2, 2) == str(oos["stats"]["n_signals"])
    assert tab.partition_cell(2, 3) == f"{oos['stats']['win_rate']:.1%}"
    assert "proxy-mt5-bid-v1" in tab.assumptions.text()
    assert tab.warnings.isVisible() and tab.warnings.text().startswith("\u2022 ")


def test_backtests_never_leak_into_the_live_figures(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    live = make_live(qtbot, gui_db, runner)
    reload(qtbot, live)
    before = (
        live.tile_signals.value.text(),
        live.tile_winrate.value.text(),
        live.tile_expectancy.value.text(),
        live.tile_pending.value.text(),
        [live.tables["symbol"].cell(r, 0) for r in range(live.tables["symbol"].rowCount())],
    )
    stored_backtest(gui_db)
    stored_backtest(gui_db, "second run")
    reload(qtbot, live)
    after = (
        live.tile_signals.value.text(),
        live.tile_winrate.value.text(),
        live.tile_expectancy.value.text(),
        live.tile_pending.value.text(),
        [live.tables["symbol"].cell(r, 0) for r in range(live.tables["symbol"].rowCount())],
    )
    assert before == after
    backtests = make_backtests(qtbot, gui_db, runner)
    reload(qtbot, backtests)
    assert backtests.list.count() == 2  # ... while the backtests did get stored and listed


def test_selecting_another_stored_backtest_switches_the_detail(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    first = stored_backtest(gui_db, "first run")
    second = stored_backtest(gui_db, "second run")
    tab = make_backtests(qtbot, gui_db, runner)
    reload(qtbot, tab)
    assert tab.list.count() == 2
    assert f"report #{second}" in tab.detail_title.text()  # newest first
    tab.list.setCurrentRow(1)
    assert f"report #{first}" in tab.detail_title.text() and "first run" in tab.detail_title.text()
    tab._show(7)  # outside the list: ignored
    tab._show(-1)
    assert f"report #{first}" in tab.detail_title.text()


def test_an_incomplete_stored_report_is_shown_as_unknown_not_invented(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    ReportRepository(gui_db).save("backtest", "", ["USDJPY"], {}, {}, {})
    tab = make_backtests(qtbot, gui_db, runner)
    reload(qtbot, tab)
    assert tab.verdict.text() == "UNKNOWN" and tab.partitions.rowCount() == 0
    assert tab.assumptions.text() == "\u2014" and not tab.warnings.isVisible()
    view = backtest_view({"report": {"overall": {"break_even": True}, "partitions": [{}]}})
    assert view.break_even is None  # a bool is not a number
    assert view.partitions[0].name == "?" and view.partitions[0].win_rate is None
    assert backtest_view({}).verdict == "UNKNOWN"


def test_a_database_error_is_reported_instead_of_an_empty_list(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    tab = BacktestTab(BrokenDb(), runner)  # type: ignore[arg-type]
    qtbot.addWidget(tab)
    tab.show()
    reload(qtbot, tab)
    assert tab.verdict_detail.text().startswith("Could not read stored backtests: ")


# --------------------------------------------------------------------------------- the whole page


def test_the_page_keeps_live_and_backtest_results_on_separate_labelled_tabs(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    seed_signals(gui_db)
    stored_backtest(gui_db)
    page = AnalyticsPage(gui_db, runner, list(SYMBOLS), lambda: SETTLEMENT, ManualClock(NOW))
    qtbot.addWidget(page)
    page.resize(1200, 900)
    assert page.tabs.count() == 2
    assert page.tabs.tabText(0) == "Live results (forward, proxy)"
    assert page.tabs.tabText(1) == "Stored backtests (historical, proxy)"
    with qtbot.waitSignals([page.live.refreshed, page.backtests.refreshed], timeout=TIMEOUT):
        page.show()  # opening the page refreshes both tabs
    assert page.live.tile_signals.value.text() == "2" and page.backtests.list.count() == 1
    page.tabs.setCurrentIndex(1)
    assert page.backtests.isVisible() and not page.live.isVisible()
    with qtbot.waitSignals([page.live.refreshed, page.backtests.refreshed], timeout=TIMEOUT):
        page.refresh()


def test_period_choices_are_plain_hours_and_unknown_data_is_rejected() -> None:
    assert hours_of_days(7) == 168
    assert span_from_data(None) is None
    assert span_from_data(24) == timedelta(hours=24)
    with pytest.raises(TypeError, match="whole number of hours"):
        span_from_data("24")
    with pytest.raises(TypeError, match="whole number of hours"):
        span_from_data(timedelta(hours=1))
