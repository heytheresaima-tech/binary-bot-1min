"""Live analysis page: what the latest analysis of the selected instrument concluded, and why."""

from __future__ import annotations

import pytest
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import Direction, StrategyId
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.pages.live_analysis import (
    NO_ANALYSIS,
    NO_REJECTIONS,
    REFRESH_DEBOUNCE_MS,
    LiveAnalysisPage,
    bullets,
)
from binary_bot.gui.styles.theme import HIGH_CONTRAST, tone_color
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import CandidateRepository
from fixtures.gui_support import SYMBOLS, make_analysis, make_rejected

pytestmark = pytest.mark.gui

TIMEOUT = 20_000  # long on purpose: a wait returns as soon as its condition holds


def make_page(qtbot: QtBot, db: Database, runner: BackgroundRunner) -> LiveAnalysisPage:
    page = LiveAnalysisPage(db, runner, SYMBOLS)
    qtbot.addWidget(page)
    page.resize(1200, 900)
    page.show()
    return page


def rejections_loaded(page: LiveAnalysisPage, count: int) -> bool:
    return len(page.rejection_rows()) == count and page.rejection_table.isVisible() == bool(count)


def test_before_any_analysis_the_page_says_so_and_shows_nothing_invented(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    assert page.verdict_chip.text() == "NO ANALYSIS YET" and page.reasons.text() == NO_ANALYSIS
    assert page.strategy_rows() == [] and page.target_label.text() == ""
    assert page.regime_line.text() == "\u2014" and page.timing_text("scheduler") == "\u2014"
    assert page.symbol == "EURUSD"


def test_a_no_signal_analysis_lists_why_strategy_by_strategy(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(make_analysis("EURUSD"))
    assert (
        page.verdict_chip.text() == "NO SIGNAL" and page.verdict_chip.property("tone") == "neutral"
    )
    assert page.reasons.text() == (
        "\u2022 L5_volatility_validation: spread too wide\n\u2022 L7_strategy_agreement: single strategy"
    )
    assert page.target_label.text() == "Analysed for the candle opening 2026-12-07 10:01:00 UTC"
    assert page.regime_line.text() == "RANGE | VOL_NORMAL   (classification score 0.62)"
    assert page.regime_reasons.text() == "\u2022 ADX 14 below 18\n\u2022 efficiency ratio 0.12"
    assert page.funnel.text() == "2 candidate(s) proposed, 2 rejected by the validation layers."
    assert page.strategy_rows() == [
        ("Structure & Liquidity", "No setup", "no sweep in 5 bars"),
        ("Trend Continuation", "Triggered", "M5 and M15 up"),
        ("Volatility & Momentum", "No setup", "ROC too low"),
        ("Advanced Price Action", "No setup", "no pattern"),
        ("Statistical Mean Reversion", "Vetoed", "trend veto"),
    ]
    assert page.timing_text("target") == "2026-12-07 10:01:00 UTC"
    assert (
        page.timing_text("detected") == "10:00:00 UTC"
        and page.timing_text("started") == "10:00:00 UTC"
    )
    assert page.timing_text("scheduler") == "212 ms" and page.timing_text("processing") == "38 ms"
    assert page.timing_text("latency") == "340 ms"


def test_a_published_signal_shows_direction_score_and_the_score_disclaimer(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(
        make_analysis(
            "EURUSD",
            published=True,
            direction=Direction.CALL,
            score=0.7149,
            headline="CALL: M5 and M15 agree",
        )
    )
    assert "CALL" in page.verdict_chip.text() and "0.71" in page.verdict_chip.text()
    assert page.verdict_chip.property("tone") == "call"
    assert page.reasons.text().startswith("CALL: M5 and M15 agree")
    assert "Not Win Probability" in page.reasons.text()


def test_blocked_data_is_reported_as_blocked_with_no_strategies_consulted(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(make_analysis("EURUSD", blocked=True, note="stale tick; gap of 3 candles"))
    assert (
        page.verdict_chip.text() == "DATA BLOCKED" and page.verdict_chip.property("tone") == "warn"
    )
    assert page.reasons.text() == "\u2022 stale tick\n\u2022 gap of 3 candles"
    assert page.strategy_rows() == []  # no strategy was consulted on bad data
    page.apply_analysis(make_analysis("EURUSD", blocked=True, note="", headline=""))
    assert "no strategy was consulted" in page.reasons.text()


def test_an_unverified_server_clock_is_stated_instead_of_a_guessed_time(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(make_analysis("EURUSD", target_open_utc=None, data_latency_ms=None))
    assert page.target_label.text() == ""
    assert page.timing_text("target") == "server clock unverified"
    assert page.timing_text("latency") == "not measurable (clock unverified)"


def test_only_the_selected_instruments_analysis_is_shown(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(
        make_analysis("GBPUSD", published=True, direction=Direction.PUT, score=0.66)
    )
    assert (
        page.verdict_chip.text() == "NO ANALYSIS YET"
    )  # EURUSD is selected; GBPUSD stored silently
    page.select_symbol("GBPUSD")
    assert "PUT" in page.verdict_chip.text() and page.symbol == "GBPUSD"
    page.select_symbol("USDJPY")
    assert page.verdict_chip.text() == "NO ANALYSIS YET"  # nothing yet for this pair: not GBPUSD's
    page.select_symbol("XAUUSD")  # not a monitored instrument: ignored
    assert page.symbol == "USDJPY"
    page.select_symbol("GBPUSD")
    assert "PUT" in page.verdict_chip.text()


def test_the_page_lists_recent_rejected_candidates_of_the_selected_instrument_only(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    repo = CandidateRepository(gui_db)
    repo.insert_many(
        [
            make_rejected("EURUSD", target=1_800_000_060, score=0.55),
            make_rejected(
                "EURUSD",
                StrategyId.STATISTICAL_REVERSION,
                Direction.PUT,
                1_800_000_120,
                0.48,
                ("L2_market_regime: trend veto", "second reason"),
            ),
            make_rejected("GBPUSD", target=1_800_000_060),
        ]
    )
    page = make_page(qtbot, gui_db, runner)
    assert page.rejection_note.isVisible() and page.rejection_note.text() == NO_REJECTIONS
    page.select_symbol("GBPUSD")  # a change of instrument loads its rejections
    qtbot.waitUntil(lambda: rejections_loaded(page, 1), timeout=TIMEOUT)
    page.select_symbol("EURUSD")
    qtbot.waitUntil(lambda: rejections_loaded(page, 2), timeout=TIMEOUT)
    newest, older = page.rejection_rows()
    assert newest == [
        "10:00:00",
        "Statistical Mean Reversion",
        "PUT",
        "0.48",
        "L2_market_regime: trend veto",
    ]
    assert older[1:] == [
        "Trend Continuation",
        "CALL",
        "0.55",
        "L5_volatility_validation: spread too wide",
    ]
    assert (
        "second reason" in page.rejection_table.item(0, 4).toolTip()
    )  # every reason, one hover away
    assert not page.rejection_note.isVisible()
    page.select_symbol("USDCHF")
    qtbot.waitUntil(lambda: rejections_loaded(page, 0), timeout=TIMEOUT)
    assert page.rejection_note.isVisible()


def test_a_new_analysis_refreshes_the_rejections_after_a_short_pause(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    CandidateRepository(gui_db).insert_many([make_rejected("EURUSD")])
    page.apply_analysis(make_analysis("EURUSD"))
    page.apply_analysis(make_analysis("EURUSD"))  # a burst is coalesced into one query
    qtbot.waitUntil(lambda: rejections_loaded(page, 1), timeout=REFRESH_DEBOUNCE_MS + TIMEOUT)


def test_a_result_for_the_previously_selected_instrument_is_discarded(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.select_symbol("GBPUSD")
    stale = [
        {
            "evaluated_at_utc": "2026-12-07T10:00:00+00:00",
            "strategy_id": "x",
            "direction": "CALL",
            "raw_score": 0.5,
            "rejection_reasons": "[]",
        }
    ]
    page._apply_rejections("EURUSD", stale)  # EURUSD's slow query returns after the user left it
    assert page.rejection_rows() == []
    page._apply_rejections("GBPUSD", "not a list")  # defensive: wrong payload type
    assert page.rejection_rows() == []


def test_unreadable_stored_reasons_do_not_break_the_list(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    rows = [
        {"evaluated_at_utc": "2026-12-07T10:00:00+00:00", "strategy_id": "trend_continuation", "direction": "CALL", "raw_score": 0.5, "rejection_reasons": "{not json"},
        {"evaluated_at_utc": "2026-12-07T10:01:00+00:00", "strategy_id": "trend_continuation", "direction": "PUT", "raw_score": 0.4, "rejection_reasons": '"a string, not a list"'},
        {"evaluated_at_utc": "2026-12-07T10:02:00+00:00", "strategy_id": "trend_continuation", "direction": "PUT", "raw_score": 0.4, "rejection_reasons": None},
    ]  # fmt: skip
    page._apply_rejections("EURUSD", rows)
    assert [r[4] for r in page.rejection_rows()] == ["rejected", "rejected", "rejected"]


def test_bullets_split_on_semicolons_and_drop_blanks() -> None:
    assert bullets("a; b;  ; c") == "\u2022 a\n\u2022 b\n\u2022 c"
    assert bullets("") == ""


def test_a_theme_change_recolours_the_strategy_states(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(make_analysis("EURUSD"))
    triggered_row = 1  # "Trend Continuation: Triggered"
    before = page.strategy_table.item(triggered_row, 1).foreground().color().name()
    page.set_palette(HIGH_CONTRAST)
    after = page.strategy_table.item(triggered_row, 1).foreground().color().name()
    assert after == tone_color(HIGH_CONTRAST, "ok") and after != before
    page.set_palette(HIGH_CONTRAST)  # with an analysis and without one
    page2 = make_page(qtbot, gui_db, runner)
    page2.set_palette(HIGH_CONTRAST)
    assert page2.verdict_chip.text() == "NO ANALYSIS YET"


def test_a_slow_scheduler_delay_is_shown_in_seconds(
    qtbot: QtBot, gui_db: Database, runner: BackgroundRunner
) -> None:
    page = make_page(qtbot, gui_db, runner)
    page.apply_analysis(make_analysis("EURUSD", scheduler_delay_ms=2500.0))
    assert page.timing_text("scheduler") == "2.50 s"
