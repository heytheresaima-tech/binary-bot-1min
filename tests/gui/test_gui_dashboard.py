"""Instrument cards and the signal feed, driven the way the live events drive them."""

from __future__ import annotations

from datetime import timedelta

import pytest
from PySide6.QtCore import QPoint, Qt
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import (
    DataQualityStatus,
    Direction,
    HealthStatus,
    OutcomeResult,
)
from binary_bot.core.events import SignalOutcomeResolved
from binary_bot.core.models import SignalOutcome
from binary_bot.gui.pages.dashboard import FEED_EMPTY, DashboardPage
from binary_bot.gui.viewmodels.signal_table_model import SignalRow
from binary_bot.gui.widgets.instrument_card import InstrumentCard
from fixtures.clocks import ManualClock
from fixtures.factories import make_signal
from fixtures.gui_support import NOW, SYMBOLS, make_analysis, make_snapshot

pytestmark = pytest.mark.gui


def make_card(qtbot: QtBot, symbol: str = "EURUSD") -> tuple[InstrumentCard, ManualClock]:
    clock = ManualClock(NOW)
    card = InstrumentCard(symbol, clock)
    qtbot.addWidget(card)
    card.show()
    return card, clock


def published(symbol: str = "EURUSD", direction: Direction = Direction.CALL, score: float = 0.71):
    return make_signal(
        symbol=symbol,
        direction=direction,
        quality=score,
        generated_at=NOW,
        target_server=1_800_000_060,
        signal_id=f"BB1M-{symbol}-{direction.value}",
    )


# ------------------------------------------------------------------------------------ one card


def test_a_new_card_says_it_is_inactive_rather_than_pretending_to_analyse(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    assert card.chip_text == "INACTIVE" and card.chip_tone == "neutral"
    assert card.headline.full_text().startswith("Not connected")
    assert not card.countdown_label.isVisible()


def test_a_snapshot_fills_the_quote_and_health_fields(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    card.apply_snapshot(make_snapshot(bid=149.512, ask=149.520, digits=3, broker="USDJPYm"))
    assert card.bid_label.text() == "149.512" and card.ask_label.text() == "149.520"
    assert card.spread_label.text() == "Spread 0.8 pip"
    assert card.broker_label.full_text() == "USDJPYm  ·  3 digits"
    assert card.health_pill.text() == "OK" and card.health_pill.tone == "ok"
    assert card.data_pill.text() == "OK" and card.tick_label.full_text() == "1.4 s ago"
    assert (
        card.candle_label.full_text() == "10:00:00 UTC" and card.regime_label.full_text() == "Range"
    )
    card.apply_snapshot(
        make_snapshot(bid=None, ask=None, tick_age=None, candle=None, regime="n/a", broker=None)
    )
    assert card.bid_label.text() == fmt_dash() and card.spread_label.text() == ""
    assert card.broker_label.full_text() == "not mapped to a broker symbol"
    assert card.tick_label.full_text() == fmt_dash() and card.candle_label.full_text() == fmt_dash()
    assert card.regime_label.full_text() == fmt_dash()


def fmt_dash() -> str:
    from binary_bot.gui.formatting import DASH

    return DASH


def test_the_verdict_chip_follows_the_instruments_phase_and_analysis(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    card.apply_snapshot(make_snapshot(phase="LOADING_HISTORY"))
    assert card.chip_text == "LOADING HISTORY" and card.chip_tone == "info"
    card.apply_snapshot(make_snapshot(phase="WAITING_FOR_CANDLE"))
    assert card.chip_text == "WAITING"
    card.apply_snapshot(make_snapshot(phase="ANALYZING"))
    assert card.chip_text == "ANALYZING" and card.chip_tone == "info"
    card.apply_analysis(make_analysis(headline="L7_strategy_agreement: single strategy"))
    card.apply_snapshot(make_snapshot(phase="NO_SIGNAL"))
    assert card.chip_text == "NO SIGNAL" and card.chip_tone == "neutral"
    assert card.headline.full_text() == "L7_strategy_agreement: single strategy"  # kept as given
    card.apply_snapshot(
        make_snapshot(phase="ANALYZING")
    )  # the next candle: the last verdict stays visible
    assert card.chip_text == "NO SIGNAL"


def test_a_published_signal_shows_direction_score_countdown_and_expiry(qtbot: QtBot) -> None:
    card, _clock = make_card(qtbot)
    card.apply_snapshot(make_snapshot(phase="NO_SIGNAL"))
    signal = published(
        direction=Direction.PUT, score=0.64
    )  # target candle opens NOW: expires NOW + 60 s
    card.apply_analysis(make_analysis(published=True, direction=Direction.PUT, score=0.64))
    assert card.chip_text != "NO SIGNAL"  # a published analysis never shows the NO SIGNAL verdict
    card.apply_signal(signal)
    assert "PUT" in card.chip_text and "0.64" in card.chip_text and card.chip_tone == "put"
    assert "not a win probability" in card.headline.full_text()
    assert card.countdown_label.isVisible() and card.countdown_label.text() == "Expires in 01:00"
    card.tick(NOW + timedelta(seconds=25))
    assert card.countdown_label.text() == "Expires in 00:35"
    card.tick(NOW + timedelta(seconds=61))
    assert card.countdown_label.text() == "Expired - awaiting proxy settlement"
    assert card.last_signal_label.full_text().startswith("PUT 0.64")


def test_a_countdown_is_never_shown_without_an_active_signal(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    card.tick(NOW)
    assert not card.countdown_label.isVisible()
    card.apply_signal(published())
    card.apply_analysis(make_analysis(headline="NO SIGNAL: nothing passed"))  # next minute, nothing
    assert card.chip_text == "NO SIGNAL" and not card.countdown_label.isVisible()


def test_the_proxy_outcome_is_appended_to_the_last_signal_text(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    signal = published()
    card.apply_signal(signal)
    other = SignalOutcome("some-other-id", OutcomeResult.LOSS, 1.0, 0.9, NOW, "proxy")
    card.apply_outcome(SignalOutcomeResolved(outcome=other, symbol="EURUSD"))
    assert "LOSS" not in card.last_signal_label.full_text()  # not this card's signal
    won = SignalOutcome(signal.signal_id, OutcomeResult.WIN, 1.0, 1.1, NOW, "proxy")
    card.apply_outcome(SignalOutcomeResolved(outcome=won, symbol="EURUSD"))
    assert card.last_signal_label.full_text().endswith("WIN (proxy)")
    assert "not a broker result" in card.last_signal_label.toolTip()


def test_blocked_data_overrides_the_verdict_and_explains_why(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    card.apply_snapshot(make_snapshot(phase="NO_SIGNAL"))
    card.apply_analysis(make_analysis(blocked=True, headline="stale tick"))
    assert card.chip_text == "DATA BLOCKED" and card.chip_tone == "warn"
    card.apply_snapshot(
        make_snapshot(
            phase="DATA_BLOCKED",
            data=DataQualityStatus.STALE,
            data_detail="last tick 45 s ago",
            health=HealthStatus.DEGRADED,
            health_detail="stale",
        )
    )
    assert card.headline.full_text() == "last tick 45 s ago"
    assert card.data_pill.tone == "warn" and card.health_pill.tone == "warn"
    card.apply_analysis(make_analysis(headline="NO SIGNAL: ok again"))  # data recovered
    card.apply_snapshot(make_snapshot(phase="NO_SIGNAL"))
    assert card.chip_text == "NO SIGNAL"


def test_losing_the_binding_clears_a_stale_verdict_and_countdown(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot)
    card.apply_signal(published())
    assert "CALL" in card.chip_text
    card.apply_snapshot(make_snapshot(phase="INACTIVE", bid=None, ask=None))
    assert card.chip_text == "INACTIVE" and not card.countdown_label.isVisible()
    card.apply_snapshot(make_snapshot(phase="NO_SIGNAL"))  # reconnected: no old CALL comes back
    assert card.chip_text == "NO SIGNAL"
    card.apply_snapshot(make_snapshot(phase="SOMETHING_NEW"))  # unknown phase: shown as inactive
    assert card.chip_text == "INACTIVE"


def test_clicking_a_card_announces_its_symbol(qtbot: QtBot) -> None:
    card, _ = make_card(qtbot, "GBPUSD")
    with qtbot.waitSignal(card.activated, timeout=20_000) as blocker:
        qtbot.mouseClick(card, Qt.MouseButton.LeftButton, pos=QPoint(20, 20))
    assert blocker.args == ["GBPUSD"]
    with qtbot.assertNotEmitted(card.activated):
        qtbot.mouseClick(card, Qt.MouseButton.RightButton, pos=QPoint(20, 20))


# --------------------------------------------------------------------------------- dashboard page


def make_dashboard(qtbot: QtBot, feed_rows: int = 200) -> DashboardPage:
    page = DashboardPage(SYMBOLS, ManualClock(NOW), feed_rows=feed_rows)
    qtbot.addWidget(page)
    page.resize(1200, 800)
    page.show()
    return page


def test_the_dashboard_has_one_card_per_instrument_all_visible(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    assert list(page.cards) == list(SYMBOLS)
    assert all(card.isVisible() for card in page.cards.values())
    assert page.grid.columns == 5  # at this width all five fit in one row


def test_the_card_grid_reflows_when_the_window_gets_narrow(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    page.resize(700, 800)
    qtbot.waitUntil(lambda: page.grid.columns < 5, timeout=20_000)
    assert 1 <= page.grid.columns <= 3
    page.resize(1300, 800)
    qtbot.waitUntil(lambda: page.grid.columns == 5, timeout=20_000)


def test_events_reach_only_the_card_of_their_symbol(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    page.apply_snapshot(make_snapshot("GBPUSD", bid=1.267, ask=1.2671, broker="GBPUSDm"))
    page.apply_snapshot(make_snapshot("XAUUSD"))  # not monitored: ignored
    page.apply_analysis(make_analysis("GBPUSD", headline="NO SIGNAL: spread"))
    page.apply_analysis(make_analysis("XAUUSD"))
    assert page.cards["GBPUSD"].bid_label.text() == "1.26700"
    assert page.cards["EURUSD"].bid_label.text() == fmt_dash()
    assert page.cards["GBPUSD"].headline.full_text() == "Spread"  # the chip already says NO SIGNAL


def test_the_feed_starts_with_an_honest_empty_state(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    assert page.feed_is_empty and page.feed_empty.isVisible() and not page.feed_view.isVisible()
    assert "NO SIGNAL is the normal state" in FEED_EMPTY and page.feed_empty.text() == FEED_EMPTY


def test_a_published_signal_appears_in_the_feed_and_on_its_card(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    signal = published("USDJPY", Direction.PUT, 0.66)
    page.apply_signal(signal)
    assert not page.feed_is_empty and page.feed_view.isVisible()
    assert page.model.rowCount() == 1
    assert "PUT" in page.cards["USDJPY"].chip_text
    won = SignalOutcome(signal.signal_id, OutcomeResult.WIN, 1.0, 1.1, NOW, "proxy")
    page.apply_outcome(SignalOutcomeResolved(outcome=won, symbol="USDJPY"))
    outcome_col = page.model.columnCount() - 1
    assert page.model.data(page.model.index(0, outcome_col)) == "WIN (proxy)"
    assert page.cards["USDJPY"].last_signal_label.full_text().endswith("WIN (proxy)")


def test_double_clicking_a_feed_row_asks_to_open_that_signal(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    older = published("EURUSD", Direction.CALL)
    newer = make_signal(
        symbol="GBPUSD", generated_at=NOW + timedelta(minutes=1), signal_id="BB1M-NEWER-1"
    )
    page.apply_signal(older)
    page.apply_signal(newer)
    index = page.model.index(0, 1)  # newest first
    with qtbot.waitSignal(page.signal_activated, timeout=20_000) as blocker:
        page.feed_view.doubleClicked.emit(index)
    assert blocker.args == ["BB1M-NEWER-1"]
    page._on_feed_double_click(page.model.index(99, 0))  # outside the table: nothing happens


def test_clicking_a_card_selects_that_instrument(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    with qtbot.waitSignal(page.instrument_selected, timeout=20_000) as blocker:
        qtbot.mouseClick(page.cards["USDCHF"], Qt.MouseButton.LeftButton, pos=QPoint(15, 15))
    assert blocker.args == ["USDCHF"]


def test_earlier_signals_are_listed_newest_first_and_limited(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot, feed_rows=3)
    rows = [
        SignalRow(
            make_signal(
                generated_at=NOW + timedelta(minutes=n),
                signal_id=f"BB1M-SIG-{n:02d}",
                target_server=1_800_000_000 + 60 * n,
            )
        )
        for n in range(6)
    ]
    page.set_initial_rows(rows)
    assert [r.signal.signal_id for r in page.model.rows] == [
        "BB1M-SIG-05",
        "BB1M-SIG-04",
        "BB1M-SIG-03",
    ]
    page.set_initial_rows([])
    assert page.feed_is_empty


def test_the_dashboard_ticks_every_countdown(qtbot: QtBot) -> None:
    page = make_dashboard(qtbot)
    page.apply_signal(make_signal(symbol="AUDUSD", generated_at=NOW, signal_id="BB1M-AUD-1"))
    page.tick(NOW - timedelta(seconds=10))
    assert page.cards["AUDUSD"].countdown_label.text() == "Expires in 01:10"
    assert not page.cards["EURUSD"].countdown_label.isVisible()
