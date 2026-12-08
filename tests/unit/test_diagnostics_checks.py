"""The checks that judge real-terminal data. They are pure functions, so they are verified here with
good and bad data; the live tests and the diagnostics report feed them real data on the owner's machine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import ClockStatus
from binary_bot.diagnostics.checks import (
    CheckStatus,
    check_boundary_detection,
    check_candle_synchronisation,
    check_configured_terminal_path,
    check_forming_candle_is_current_minute,
    check_history,
    check_mt5_call_latency,
    check_server_offset,
    check_symbol_mapping,
    check_terminal_connected,
    check_terminal_reuse,
    check_tick_freshness,
    check_ui_responsiveness,
)
from binary_bot.market.candles import CandleArrays
from binary_bot.market.symbols import SymbolResolution

PASS, WARN, FAIL, SKIP = CheckStatus.PASS, CheckStatus.WARN, CheckStatus.FAIL, CheckStatus.SKIP
T0 = 1_800_230_400  # a Monday, 00:00 (server epoch)
FIVE = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")


def candles(n: int = 600, *, start: int = T0, step: int = 60) -> CandleArrays:
    t = start + step * np.arange(n, dtype=np.int64)
    base = 1.1 + 0.0001 * np.sin(np.arange(n) / 20.0)
    return CandleArrays.from_columns(
        t, base, base + 0.0002, base - 0.0002, base + 0.00005, np.full(n, 50.0), np.full(n, 12.0)
    )


def resolution(
    logical: str, broker: str | None, *, ambiguous: bool = False, verified: bool = True
) -> SymbolResolution:
    kind = "missing" if broker is None else "exact"
    return SymbolResolution(
        logical, broker, kind, verified, ambiguous, (), f"{logical} -> {broker}"
    )


# ---------------------------------------------------------------------------------- terminal


def _terminal(connected: bool = True, max_bars: int = 100000, ping: float | None = 18.0):  # type: ignore[no-untyped-def]
    return check_terminal_connected(
        connected=connected,
        build=5120,
        max_bars=max_bars,
        ping_ms=ping,
        needed_bars=2000,
        min_bars=600,
    )


def test_a_connected_terminal_with_enough_bars_passes() -> None:
    assert _terminal().status is PASS and "build 5120" in _terminal().detail


def test_a_terminal_that_is_not_connected_fails_with_the_advice_to_log_in() -> None:
    result = _terminal(connected=False)
    assert result.status is FAIL and "log in" in result.detail


def test_too_few_bars_per_chart_fails_and_fewer_than_wanted_warns() -> None:
    assert _terminal(max_bars=500).status is FAIL
    result = _terminal(max_bars=1000)
    assert result.status is WARN and "1000" in result.detail
    assert _terminal(max_bars=2000).status is PASS and _terminal(max_bars=600).status is WARN


def test_an_unknown_ping_is_not_a_problem() -> None:
    assert _terminal(ping=None).status is PASS and "ping unknown" in _terminal(ping=None).detail


# ------------------------------------------------------------------------------- symbol mapping


def test_all_five_pairs_resolved_and_unambiguous_passes() -> None:
    result = check_symbol_mapping({s: resolution(s, s + "m") for s in FIVE}, FIVE)
    assert result.status is PASS and "EURUSD -> EURUSDm" in result.detail


def test_a_missing_pair_fails_and_is_named() -> None:
    found = {s: resolution(s, s) for s in FIVE}
    found["USDCHF"] = resolution("USDCHF", None)
    result = check_symbol_mapping(found, FIVE)
    assert result.status is FAIL and "USDCHF" in result.detail and "not offered" in result.detail


def test_a_pair_that_was_never_looked_up_counts_as_missing() -> None:
    result = check_symbol_mapping({"EURUSD": resolution("EURUSD", "EURUSD")}, FIVE)
    assert result.status is FAIL and "GBPUSD" in result.detail


def test_an_ambiguous_pair_fails_with_the_advice_to_pin_a_name() -> None:
    found = {s: resolution(s, s) for s in FIVE}
    found["EURUSD"] = resolution("EURUSD", "EURUSD.a", ambiguous=True)
    result = check_symbol_mapping(found, FIVE)
    assert (
        result.status is FAIL
        and "ambiguous" in result.detail
        and "symbol_overrides" in result.detail
    )


def test_a_pair_the_broker_data_does_not_confirm_is_a_warning() -> None:
    found = {s: resolution(s, s) for s in FIVE}
    found["USDJPY"] = resolution("USDJPY", "USDJPY", verified=False)
    assert check_symbol_mapping(found, FIVE).status is WARN


# ------------------------------------------------------------------------------------ history


def test_clean_history_with_a_newer_forming_candle_passes() -> None:
    c = candles(600)
    result = check_history(c, forming_open=int(c.time[-1]) + 60, min_bars=500)
    assert result.status is PASS and result.data["bars"] == 600


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda c: c.slice(0, 300), "only 300"),
        (
            lambda c: CandleArrays.from_columns(
                np.concatenate([c.time[:200], c.time[199:-1]]),  # one timestamp twice
                c.open,
                c.high,
                c.low,
                c.close,
                c.volume,
                c.spread,
            ),
            "increasing",
        ),
        (
            lambda c: CandleArrays.from_columns(
                c.time[::-1].copy(), c.open, c.high, c.low, c.close, c.volume, c.spread
            ),
            "increasing",
        ),
        (
            lambda c: CandleArrays.from_columns(
                c.time + 7, c.open, c.high, c.low, c.close, c.volume, c.spread
            ),
            "whole minutes",
        ),
    ],
)
def test_history_that_is_short_unordered_or_off_the_minute_grid_fails(mutate, needle: str) -> None:  # type: ignore[no-untyped-def]
    c = mutate(candles(600))
    result = check_history(c, forming_open=int(c.time.max()) + 60, min_bars=500)
    assert result.status is FAIL and needle in result.detail


def test_a_forming_candle_that_is_not_newer_than_the_last_closed_one_fails() -> None:
    c = candles(600)
    result = check_history(
        c, forming_open=int(c.time[-1]), min_bars=500
    )  # leaked into the closed series
    assert result.status is FAIL and "forming" in result.detail


def test_impossible_prices_fail() -> None:
    c = candles(600)
    high = c.high.copy()
    high[100] = c.low[100] - 0.01  # high below low
    bad = CandleArrays.from_columns(c.time, c.open, high, c.low, c.close, c.volume, c.spread)
    result = check_history(bad, forming_open=int(c.time[-1]) + 60, min_bars=500)
    assert result.status is FAIL and "OHLC" in result.detail


def test_non_finite_prices_fail() -> None:
    c = candles(600)
    close = c.close.copy()
    close[50] = np.nan
    bad = CandleArrays.from_columns(c.time, c.open, c.high, c.low, close, c.volume, c.spread)
    assert check_history(bad, forming_open=int(c.time[-1]) + 60, min_bars=500).status is FAIL


def test_gaps_are_reported_in_the_data_but_do_not_fail_the_check() -> None:
    c = candles(600)
    keep = np.ones(600, dtype=bool)
    keep[560:575] = False  # a quiet quarter hour
    gappy = CandleArrays.from_columns(
        c.time[keep],
        c.open[keep],
        c.high[keep],
        c.low[keep],
        c.close[keep],
        c.volume[keep],
        c.spread[keep],
    )
    result = check_history(gappy, forming_open=int(gappy.time[-1]) + 60, min_bars=500)
    assert result.status is PASS and result.data["longest_gap_minutes"] == 15


# --------------------------------------------------------------------- forming candle = now


def utc(server_epoch: int, offset: int, seconds: float = 0.0) -> datetime:
    return datetime.fromtimestamp(server_epoch - offset + seconds, tz=UTC)


def test_the_forming_candle_at_the_current_server_minute_passes() -> None:
    now = utc(T0 + 600, 7200, 20.0)  # 20 s into the minute, broker clock UTC+2
    result = check_forming_candle_is_current_minute(
        T0 + 600, now, 7200, tick_age_s=0.5, tick_limit_s=20
    )
    assert result.status is PASS


def test_a_forming_candle_one_minute_behind_is_only_a_warning_to_retry() -> None:
    now = utc(T0 + 660, 7200, 0.4)  # the minute just rolled over; MT5 has no tick in it yet
    result = check_forming_candle_is_current_minute(
        T0 + 600, now, 7200, tick_age_s=0.4, tick_limit_s=20
    )
    assert result.status is WARN and "retry" in result.detail


def test_a_forming_candle_in_the_future_means_the_time_convention_is_wrong() -> None:
    now = utc(T0 + 600, 7200, 5.0)
    result = check_forming_candle_is_current_minute(
        T0 + 600 + 7200, now, 7200, tick_age_s=0.5, tick_limit_s=20
    )
    assert result.status is FAIL and "future" in result.detail.lower()


def test_a_forming_candle_a_minute_ahead_is_a_warning_because_the_pc_clock_may_be_slightly_slow() -> (
    None
):
    now = utc(T0 + 600, 7200, 59.5)  # the PC still shows minute T0+600; MT5 already opened T0+660
    result = check_forming_candle_is_current_minute(
        T0 + 660, now, 7200, tick_age_s=0.5, tick_limit_s=20
    )
    assert result.status is WARN and "ahead" in result.detail


def test_two_minutes_ahead_is_already_a_failure() -> None:
    now = utc(T0 + 600, 7200, 5.0)
    result = check_forming_candle_is_current_minute(
        T0 + 720, now, 7200, tick_age_s=0.5, tick_limit_s=20
    )
    assert result.status is FAIL and "future" in result.detail.lower()


@pytest.mark.parametrize("minutes_old", [2, 3, 4])
def test_two_or_more_minutes_behind_with_flowing_ticks_fails(minutes_old: int) -> None:
    now = utc(T0 + 600 + 60 * minutes_old, 7200, 5.0)
    result = check_forming_candle_is_current_minute(
        T0 + 600, now, 7200, tick_age_s=0.5, tick_limit_s=20
    )
    assert result.status is FAIL and f"{minutes_old} minutes old" in result.detail


def test_an_old_forming_candle_with_flowing_ticks_fails() -> None:
    now = utc(T0 + 1200, 7200, 5.0)
    result = check_forming_candle_is_current_minute(
        T0 + 600, now, 7200, tick_age_s=1.0, tick_limit_s=20
    )
    assert result.status is FAIL and "10 minutes" in result.detail


def test_an_old_forming_candle_without_ticks_is_skipped_as_a_closed_market() -> None:
    now = utc(T0 + 1200, 7200, 5.0)
    result = check_forming_candle_is_current_minute(
        T0 + 600, now, 7200, tick_age_s=900.0, tick_limit_s=20
    )
    assert result.status is SKIP and "closed" in result.detail


def test_without_a_measured_offset_the_check_is_skipped_not_guessed() -> None:
    result = check_forming_candle_is_current_minute(
        T0, utc(T0, 0), None, tick_age_s=0.1, tick_limit_s=20
    )
    assert result.status is SKIP and "offset" in result.detail


# ------------------------------------------------------------------------------ server offset


def diagnostics(
    status: ClockStatus, offset: int | None, skew: float | None, samples: int = 12
) -> ClockDiagnostics:
    return ClockDiagnostics(
        status=status,
        server_offset_seconds=offset,
        skew_ms=skew,
        sample_count=samples,
        local_utc=datetime(2027, 1, 18, tzinfo=UTC),
        local_utc_offset=timedelta(0),
        warnings=("w",),
    )


@pytest.mark.parametrize(
    ("status", "offset", "skew", "expected"),
    [
        (ClockStatus.VERIFIED, 7200, 180.0, PASS),
        (ClockStatus.VERIFIED, 0, 90.0, PASS),  # a broker whose server runs on UTC
        (ClockStatus.DRIFT_WARNING, 10800, 1200.0, WARN),
        (ClockStatus.DRIFT_EXCESSIVE, 7200, 4000.0, FAIL),
        (ClockStatus.VERIFIED, 7200 + 450, 100.0, FAIL),  # not on the 15-minute grid of time zones
        (ClockStatus.VERIFIED, 15 * 3600, 100.0, FAIL),  # implausible
        (ClockStatus.UNVERIFIED, None, None, FAIL),
    ],
)
def test_the_server_offset_verdicts(
    status: ClockStatus, offset: int | None, skew: float | None, expected: CheckStatus
) -> None:
    assert check_server_offset(diagnostics(status, offset, skew)).status is expected


def test_no_fresh_ticks_means_the_offset_could_not_be_measured_not_that_it_failed() -> None:
    result = check_server_offset(diagnostics(ClockStatus.UNVERIFIED, None, None, samples=0))
    assert result.status is SKIP and "fresh ticks" in result.detail


def test_the_offset_check_reports_the_measured_values() -> None:
    result = check_server_offset(diagnostics(ClockStatus.VERIFIED, 10800, 210.0, samples=33))
    assert result.data == {
        "offset_seconds": 10800,
        "offset_hours": 3.0,
        "skew_ms": 210.0,
        "samples": 33,
    }


# ----------------------------------------------------------------------------- tick freshness


def test_fresh_ticks_on_every_pair_pass() -> None:
    ages = dict.fromkeys(FIVE, 1.5)
    assert check_tick_freshness(ages, limit_s=20, weekly_closure=False).status is PASS


def test_some_stale_pairs_are_a_warning_and_all_stale_a_failure() -> None:
    ages: dict[str, float | None] = dict.fromkeys(FIVE, 1.0)
    ages["USDCHF"] = 95.0
    ages["AUDUSD"] = None
    partial = check_tick_freshness(ages, limit_s=20, weekly_closure=False)
    assert partial.status is WARN and "USDCHF" in partial.detail and "AUDUSD" in partial.detail
    assert (
        check_tick_freshness(dict.fromkeys(FIVE, 300.0), limit_s=20, weekly_closure=False).status
        is FAIL
    )


def test_during_the_weekly_closure_the_freshness_check_is_skipped() -> None:
    assert (
        check_tick_freshness(dict.fromkeys(FIVE, 4000.0), limit_s=20, weekly_closure=True).status
        is SKIP
    )


# ------------------------------------------------------------------------------ synchronisation


def test_identical_forming_candles_on_all_pairs_pass() -> None:
    assert check_candle_synchronisation(dict.fromkeys(FIVE, T0 + 600)).status is PASS


def test_pairs_one_minute_apart_are_a_warning_because_a_boundary_may_be_in_progress() -> None:
    opens = dict.fromkeys(FIVE, T0 + 600)
    opens["USDCHF"] = T0 + 540
    result = check_candle_synchronisation(opens)
    assert result.status is WARN and "USDCHF" in result.detail


def test_pairs_far_apart_fail() -> None:
    opens = dict.fromkeys(FIVE, T0 + 600)
    opens["AUDUSD"] = T0
    assert check_candle_synchronisation(opens).status is FAIL


def test_a_single_pair_cannot_be_checked_for_synchronisation() -> None:
    assert check_candle_synchronisation({"EURUSD": T0}).status is SKIP


# -------------------------------------------------------------------------- terminal reuse


def test_attaching_to_the_running_terminal_without_a_new_process_passes() -> None:
    result = check_terminal_reuse({101}, {101}, reused_running_terminal=True, launched_by_us=False)
    assert result.status is PASS


def test_a_new_terminal_process_appearing_is_a_failure() -> None:
    result = check_terminal_reuse(
        {101}, {101, 202}, reused_running_terminal=True, launched_by_us=False
    )
    assert result.status is FAIL and "202" in result.detail


def test_launching_a_terminal_when_one_was_running_is_a_failure() -> None:
    assert (
        check_terminal_reuse(
            {101}, {101}, reused_running_terminal=False, launched_by_us=True
        ).status
        is FAIL
    )
    assert (
        check_terminal_reuse(
            {101}, {101}, reused_running_terminal=False, launched_by_us=False
        ).status
        is FAIL
    )


def test_without_a_running_terminal_there_is_nothing_to_reuse() -> None:
    assert (
        check_terminal_reuse(
            set(), set(), reused_running_terminal=False, launched_by_us=False
        ).status
        is SKIP
    )


# ------------------------------------------------------------------------ boundary detection


def test_boundary_detection_within_the_limit_passes() -> None:
    assert check_boundary_detection(dict.fromkeys(FIVE, 0.6), limit_s=3.0).status is PASS


def test_slow_detection_is_a_warning_and_very_slow_detection_a_failure() -> None:
    slow = dict.fromkeys(FIVE, 0.6)
    slow["USDJPY"] = 5.0
    result = check_boundary_detection(slow, limit_s=3.0)
    assert result.status is WARN and "USDJPY" in result.detail
    slow["USDJPY"] = 20.0
    assert check_boundary_detection(slow, limit_s=3.0).status is FAIL


def test_no_detections_are_skipped() -> None:
    assert check_boundary_detection({}, limit_s=3.0).status is SKIP
    assert check_boundary_detection({}, limit_s=3.0, missed=dict.fromkeys(FIVE, 0)).status is SKIP


def test_the_pass_text_says_it_is_the_slowest_candle_of_each_pair_that_was_judged() -> None:
    result = check_boundary_detection(dict.fromkeys(FIVE, 0.6), limit_s=3.0)
    assert "slowest new candle of each pair" in result.detail and "within 3.0 s" in result.detail
    assert result.data["missed_minutes"] == {}


def test_a_candle_seen_exactly_at_the_limit_is_within_it() -> None:
    assert check_boundary_detection({"EURUSD": 3.0}, limit_s=3.0).status is PASS
    assert check_boundary_detection({"EURUSD": 3.001}, limit_s=3.0).status is WARN


def test_a_minute_without_any_new_candle_is_a_warning_even_when_detection_was_fast() -> None:
    result = check_boundary_detection(
        dict.fromkeys(FIVE, 0.6), limit_s=3.0, missed={"AUDUSD": 2, "EURUSD": 0}
    )
    assert result.status is WARN
    assert (
        "AUDUSD 2x" in result.detail
        and "EURUSD" not in result.detail.split("without a new candle")[1]
    )
    assert result.data["missed_minutes"] == {"AUDUSD": 2}
    assert "slowest new candle of each pair" in result.detail  # the good news is still there


def test_missed_minutes_never_soften_a_failure() -> None:
    slow = dict.fromkeys(FIVE, 0.6)
    slow["USDJPY"] = 20.0
    result = check_boundary_detection(slow, limit_s=3.0, missed={"USDJPY": 1})
    assert result.status is FAIL and "USDJPY" in result.detail and "USDJPY 1x" in result.detail


def test_missed_minutes_alone_are_reported_not_skipped() -> None:
    result = check_boundary_detection({}, limit_s=3.0, missed={"GBPUSD": 3})
    assert result.status is WARN and "GBPUSD 3x" in result.detail


# ---------------------------------------------------------------------------- responsiveness


@pytest.mark.parametrize(
    ("max_ms", "expected"),
    [
        (0.0, PASS),
        (60.0, PASS),
        (249.9, PASS),
        (250.0, WARN),
        (999.0, WARN),
        (1000.0, FAIL),
        (30000.0, FAIL),
    ],
)
def test_the_longest_stall_grades_the_responsiveness(max_ms: float, expected: CheckStatus) -> None:
    result = check_ui_responsiveness(max_ms=max_ms, count=1, explanation="explained")
    assert result.status is expected and "explained" in result.detail


def test_the_stall_check_reports_its_numbers() -> None:
    result = check_ui_responsiveness(max_ms=4500.0, count=2, explanation="initialize ran")
    assert result.data == {"max_stall_ms": 4500.0, "stalls": 2} and "4.5 s" in result.detail


# ---------------------------------------------------------------------------- call latency


def test_calls_within_their_limits_pass() -> None:
    result = check_mt5_call_latency(
        {"tick": 12.0, "initialize": 3100.0}, limits_ms={"initialize": 60000.0}
    )
    assert result.status is PASS and "initialize 3100 ms" in result.detail


def test_a_slow_call_is_a_warning_naming_the_function() -> None:
    result = check_mt5_call_latency({"tick": 2500.0, "terminal_info": 3.0}, limits_ms={})
    assert (
        result.status is WARN
        and "tick 2500 ms" in result.detail
        and result.data["slow"] == ["tick"]
    )


def test_no_calls_means_nothing_to_judge() -> None:
    assert check_mt5_call_latency({}, limits_ms={}).status is SKIP


def test_a_replaced_terminal_path_is_a_warning_that_carries_the_notice() -> None:
    notice = "Configured MT5 path does not exist: C:\\x. Using C:\\y instead. Fix or clear it."
    result = check_configured_terminal_path(notice)
    assert result.name == "Terminal path set in Settings" and result.status is WARN
    assert result.detail == f"the path you set is not used: {notice}"
    assert result.data == {"notice": notice}
