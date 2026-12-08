"""Pure presentation helpers: number/time formats and the state -> tone decisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    DataQualityStatus,
    Direction,
    EngineState,
    HealthStatus,
    InstrumentPhase,
    OutcomeResult,
    StrategyId,
    StrategyStatus,
)
from binary_bot.gui import formatting as fmt

pytestmark = pytest.mark.gui

KNOWN_TONES = {"ok", "warn", "bad", "info", "neutral", "call", "put"}


@pytest.mark.parametrize(
    ("bid", "ask", "digits", "expected"),
    [
        (1.08512, 1.08519, 5, "0.7 pip"),  # 7 points on a 5-digit symbol
        (149.512, 149.520, 3, "0.8 pip"),  # 8 points on a 3-digit symbol
        (1.0851, 1.0853, 4, "2.0 pip"),  # 4-digit symbols: one point is one pip
        (1.2, 1.1, 5, fmt.DASH),  # crossed quote: no number is better than a wrong one
        (None, 1.1, 5, fmt.DASH),
    ],
)
def test_spread_is_shown_in_pips(
    bid: float | None, ask: float | None, digits: int, expected: str
) -> None:
    assert fmt.fmt_spread_points(bid, ask, digits) == expected


def test_prices_use_the_symbol_digits() -> None:
    assert fmt.fmt_price(1.08512, 5) == "1.08512"
    assert fmt.fmt_price(149.5, 3) == "149.500"
    assert fmt.fmt_price(None) == fmt.DASH


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(None, fmt.DASH), (0.4, "0.4 s"), (45, "45 s"), (300, "5 min")],
)
def test_ages(seconds: float | None, text: str) -> None:
    assert fmt.fmt_age(seconds) == text


def test_durations_and_countdown() -> None:
    assert fmt.fmt_ms(None) == fmt.DASH
    assert fmt.fmt_ms(212.4) == "212 ms"
    assert fmt.fmt_ms(2500) == "2.50 s"
    assert fmt.fmt_countdown(59.9) == "00:59"
    assert fmt.fmt_countdown(-5) == "00:00"  # never a negative clock
    assert fmt.fmt_score(0.7149) == "0.71" and fmt.fmt_score(None) == fmt.DASH
    assert fmt.fmt_pct(0.5559) == "55.6%" and fmt.fmt_pct(None) == fmt.DASH


def test_server_offset_text_never_pretends_to_know_an_unverified_offset() -> None:
    assert fmt.fmt_offset(None) == "unverified"
    assert fmt.fmt_offset(7200) == "UTC+02:00"
    assert fmt.fmt_offset(-5 * 3600) == "UTC-05:00"
    assert fmt.fmt_offset(19800) == "UTC+05:30"


def test_times_are_formatted_in_utc_and_local() -> None:
    moment = datetime(2026, 12, 7, 18, 5, 9, tzinfo=UTC)
    assert fmt.fmt_utc(moment) == "18:05:09"
    assert fmt.fmt_utc(moment, date=True) == "2026-12-07 18:05:09"
    assert fmt.fmt_utc(None) == fmt.DASH and fmt.fmt_local(None) == fmt.DASH
    assert len(fmt.fmt_local(moment, date=True)) == len("2026-12-07 18:05:09")


def test_expiry_is_the_target_candle_open_plus_the_expiry_length() -> None:
    open_utc = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)
    assert fmt.expiry_moment(open_utc, 60) == open_utc + timedelta(seconds=60)
    assert fmt.expiry_moment(None, 60) is None  # unverified clock: no UTC expiry is invented
    assert fmt.seconds_until(open_utc + timedelta(seconds=60), open_utc) == 60


def test_direction_text_and_tone() -> None:
    assert fmt.direction_text(Direction.CALL).endswith("CALL")
    assert fmt.direction_text("PUT").endswith("PUT")
    assert fmt.direction_text("sideways") == "sideways"
    assert fmt.tone_for_direction(Direction.CALL) == "call"
    assert fmt.tone_for_direction("PUT") == "put"
    assert fmt.tone_for_direction("x") == "neutral"


@pytest.mark.parametrize(
    ("enum_type", "tone_fn"),
    [
        (ConnectionState, fmt.tone_for_connection),
        (EngineState, fmt.tone_for_engine),
        (HealthStatus, fmt.tone_for_health),
        (DataQualityStatus, fmt.tone_for_data),
        (ClockStatus, fmt.tone_for_clock),
        (StrategyStatus, fmt.tone_for_strategy),
        (OutcomeResult, fmt.tone_for_outcome),
    ],
)
def test_every_state_has_a_known_tone(enum_type: type, tone_fn: object) -> None:
    for member in enum_type:  # type: ignore[attr-defined]
        assert tone_fn(member) in KNOWN_TONES, member  # type: ignore[operator]
    assert all(fmt.tone_for_phase(p.value) in KNOWN_TONES for p in InstrumentPhase)


def test_state_tones_reflect_severity() -> None:
    assert fmt.tone_for_connection(ConnectionState.CONNECTED) == "ok"
    assert fmt.tone_for_connection(ConnectionState.ERROR) == "bad"
    assert fmt.tone_for_connection(ConnectionState.RECONNECTING) == "warn"
    assert fmt.tone_for_connection(ConnectionState.CONNECTING) == "info"
    assert fmt.tone_for_engine(EngineState.RUNNING) == "ok"
    assert fmt.tone_for_engine(EngineState.ERROR) == "bad"
    assert fmt.tone_for_data(DataQualityStatus.OK) == "ok"
    assert fmt.tone_for_data(DataQualityStatus.INVALID) == "bad"
    assert fmt.tone_for_data(DataQualityStatus.GAP_DETECTED) == "warn"
    assert fmt.tone_for_data(DataQualityStatus.MARKET_CLOSED) == "neutral"  # not a fault
    assert fmt.tone_for_clock(ClockStatus.DRIFT_EXCESSIVE) == "bad"
    assert fmt.tone_for_clock(ClockStatus.UNVERIFIED) == "neutral"
    assert fmt.tone_for_health(HealthStatus.FAILED) == "bad"
    assert fmt.tone_for_strategy(StrategyStatus.TRIGGERED) == "ok"
    assert fmt.tone_for_strategy(StrategyStatus.ERROR) == "bad"


def test_outcomes_are_always_labelled_as_proxy_results() -> None:
    assert fmt.outcome_text(None) == "PENDING"
    assert fmt.outcome_text(OutcomeResult.WIN) == "WIN (proxy)"
    assert fmt.outcome_text(OutcomeResult.LOSS) == "LOSS (proxy)"
    assert fmt.outcome_text(OutcomeResult.TIE) == "TIE (proxy)"
    assert fmt.outcome_text(OutcomeResult.UNRESOLVED) == "UNRESOLVED"
    assert fmt.tone_for_outcome(None) == "info"
    assert fmt.tone_for_outcome(OutcomeResult.WIN) == "ok"
    assert fmt.tone_for_outcome(OutcomeResult.LOSS) == "bad"


def test_every_strategy_has_a_display_name() -> None:
    names = {fmt.strategy_name(s) for s in StrategyId}
    assert len(names) == len(list(StrategyId))
    assert all(" " in n or n.isalpha() for n in names)
    assert fmt.strategy_name("some_new_module") == "Some New Module"  # unknown ids stay readable
    assert fmt.strategy_name(StrategyId.TREND_CONTINUATION) == "Trend Continuation"
    assert fmt.humanize("STRONG_UPTREND") == "Strong uptrend"


def test_the_score_label_never_claims_a_probability() -> None:
    assert "Not Win Probability" in fmt.SCORE_TOOLTIP
    assert "not a broker result" in fmt.PROXY_NOTE


@pytest.mark.parametrize(
    ("headline", "shown"),
    [
        ("NO SIGNAL: no strategy found a valid setup", "No strategy found a valid setup"),
        (
            "NO SIGNAL: 2 candidate(s) generated but none passed validation",
            "2 candidate(s) generated but none passed validation",
        ),
        ("no signal:   lower case and padding  ", "Lower case and padding"),
        ("CALL  quality 0.71  (Trend Continuation)", "CALL  quality 0.71  (Trend Continuation)"),
        ("NO SIGNAL", "NO SIGNAL"),  # nothing after it to show: keep it rather than an empty line
        ("NO SIGNAL:", "NO SIGNAL"),
        ("", ""),
    ],
)
def test_the_card_line_starts_with_the_reason_not_with_no_signal(headline: str, shown: str) -> None:
    assert fmt.reason_text(headline) == shown
