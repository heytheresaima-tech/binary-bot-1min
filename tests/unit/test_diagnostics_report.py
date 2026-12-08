"""The diagnostics report: built from plain inputs, judged by the shared checks, safe to share."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from binary_bot.core.enums import ClockStatus, ConnectionState
from binary_bot.diagnostics.checks import CheckStatus
from binary_bot.diagnostics.report import (
    InstrumentDiagnostics,
    build_report,
    render_text,
    text_path_for,
    write_report,
)
from binary_bot.diagnostics.stall import Stall, StallMonitor, StallSummary
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot
from binary_bot.infrastructure.mt5.types import CallRecord
from fixtures.diagnostics_inputs import (
    CURRENT_MINUTE,
    FIVE,
    NOW,
    candles,
    instrument,
)
from fixtures.diagnostics_inputs import make_inputs as inputs

PASS, WARN, FAIL, SKIP = CheckStatus.PASS, CheckStatus.WARN, CheckStatus.FAIL, CheckStatus.SKIP
OFFSET = 7200


def checks_of(report) -> dict[str, CheckStatus]:  # type: ignore[no-untyped-def]
    return {c.name: c.status for c in report.checks}


def by_status(report, status: CheckStatus) -> list[str]:  # type: ignore[no-untyped-def]
    return [c.name for c in report.checks if c.status is status]


# ------------------------------------------------------------------------------ a healthy run


def test_a_healthy_run_passes_every_check_and_has_all_sections() -> None:
    report = build_report(inputs(), NOW)
    assert [c.name for c in report.checks if c.status is not PASS] == []
    data = report.to_dict()
    assert set(data) >= {
        "schema",
        "generated_at_utc",
        "mode",
        "observed_s",
        "application",
        "connection",
        "clock",
        "symbols",
        "timing",
        "mt5_calls",
        "ui_responsiveness",
        "checks",
        "events",
        "verdict",
        "notes",
    }
    assert data["verdict"]["failed"] == 0 and data["verdict"]["passed"] == len(report.checks)


def test_candle_timestamp_diagnostics_are_given_in_server_time_and_utc() -> None:
    row = build_report(inputs(), NOW).to_dict()["symbols"][0]
    assert row["last_closed_open_server"] == CURRENT_MINUTE - 60
    assert (
        row["last_closed_open_utc"]
        == datetime.fromtimestamp(CURRENT_MINUTE - 60 - OFFSET, tz=UTC).isoformat()
    )
    assert row["forming_open_server"] == CURRENT_MINUTE and row["forming_lag_minutes"] == 0
    assert row["last_closed_age_s"] == pytest.approx(20.0)  # the last candle closed 20 s ago
    assert row["spread_points"] == pytest.approx(12.0) and row["tick_age_s"] == 0.4


def test_the_settings_that_matter_are_part_of_the_report() -> None:
    data = build_report(inputs(), NOW).to_dict()
    assert data["settings"] == {
        "instruments": list(FIVE),
        "history_bars": 2000,
        "auto_launch": False,
    }


def test_data_freshness_per_symbol_includes_status_and_tick_age() -> None:
    row = build_report(inputs(), NOW).to_dict()["symbols"][1]
    assert row["data_status"] == "OK" and row["health"] == "OK" and row["analyses_run"] == 3


def test_publication_and_detection_latency_are_reported_with_percentiles() -> None:
    timing = build_report(inputs(), NOW).to_dict()["timing"]
    assert timing["scheduler_delay_ms"] == {"n": 15, "p50": 330.0, "p95": 540.0, "max": 610.0}
    assert timing["publication_latency_ms"]["n"] == 0 and timing["analyses"] == 15


# ----------------------------------------------------------------------------- privacy


def all_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {str(k) for k in value} | {k for v in value.values() for k in all_keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in all_keys(v)}
    return set()


def test_the_report_never_contains_the_user_name_or_account_data() -> None:
    report = build_report(inputs(), NOW)
    text, data = report.to_text(), report.to_dict()
    blob = json.dumps(data)
    assert "Alice" not in text and "Alice" not in blob and "<user>" in blob
    assert "password" not in blob.lower()
    keys = all_keys(data)
    for forbidden in (
        "login",
        "password",
        "balance",
        "equity",
        "margin",
        "account",
        "server",
        "name_of_owner",
    ):
        assert forbidden not in keys, f"account-like key in the report: {forbidden}"


def test_free_text_from_events_is_redacted_too() -> None:
    events = (
        {"at": "t", "source": "x", "message": r"cannot open C:\Users\Alice\x.db, password=hunter2"},
    )
    blob = json.dumps(build_report(inputs(operational_events=events), NOW).to_dict())
    assert "Alice" not in blob and "hunter2" not in blob


# ------------------------------------------------------- a configured path that was not used (F18)

NOTICE = (
    r"Configured MT5 path does not exist: C:\Users\Alice\gone\terminal64.exe. Using "
    r"C:\Program Files\MetaTrader 5\terminal64.exe instead. Fix or clear the terminal path in Settings."
)


def test_a_clean_connection_has_an_empty_notice_and_no_extra_check() -> None:
    report = build_report(inputs(), NOW)
    assert report.to_dict()["connection"]["notice"] == ""
    assert "NOTICE" not in render_text(report)
    assert all(c.name != "Terminal path set in Settings" for c in report.checks)
    assert report.to_dict()["verdict"]["passed"] == len(
        report.checks
    )  # no SKIP or WARN row appears


def test_a_replaced_terminal_path_is_in_the_json_the_text_and_the_verdict() -> None:
    base = inputs()
    report = build_report(inputs(connection=replace(base.connection, notice=NOTICE)), NOW)
    data = report.to_dict()
    assert data["connection"]["notice"].startswith(
        "Configured MT5 path does not exist: C:\\Users\\<user>"
    )
    assert "Alice" not in json.dumps(data) and "Alice" not in render_text(report)
    (check,) = [c for c in report.checks if c.name == "Terminal path set in Settings"]
    assert check.status is CheckStatus.WARN and "<user>" in check.detail
    assert data["verdict"]["warnings"] == 1 and data["verdict"]["failed"] == 0
    lines = render_text(report).splitlines()
    notice_line = next(line for line in lines if line.startswith("  NOTICE: "))
    assert "Using C:\\Program Files\\MetaTrader 5\\terminal64.exe instead" in notice_line
    # the notice sits in the connection block, right after the terminal path line
    assert lines[lines.index(notice_line) - 1].startswith("  terminal path: ")


# ------------------------------------------------------------------------- what it detects


def test_a_terminal_that_is_not_connected_fails_the_terminal_check() -> None:
    conn = inputs().connection
    broken = ConnectionSnapshot(
        ConnectionState.ERROR,
        "terminal_not_found",
        "No MetaTrader 5 terminal found.",
        None,
        None,
        2,
        False,
        False,
    )
    report = build_report(
        inputs(
            connection=broken,
            instruments=tuple(
                instrument(
                    s,
                    broker_symbol=None,
                    forming_open_server=None,
                    last_closed_open_server=None,
                    stored_candles=0,
                    health="FAILED",
                    health_detail="Waiting for the MetaTrader 5 connection.",
                )
                for s in FIVE
            ),
            candles={},
        ),
        NOW,
    )
    assert "Terminal connected to its trade server" in by_status(report, FAIL)
    assert report.to_dict()["connection"]["detail"] == "No MetaTrader 5 terminal found."
    assert conn.terminal is not None  # (the healthy fixture, for contrast)


def test_an_unbound_pair_fails_symbol_discovery_and_is_named() -> None:
    rows = tuple(
        instrument(s)
        if s != "USDCHF"
        else instrument(
            s,
            broker_symbol=None,
            forming_open_server=None,
            last_closed_open_server=None,
            stored_candles=0,
            health="FAILED",
            health_detail="No symbol matching USDCHF found at this broker; set one manually in Settings.",
        )
        for s in FIVE
    )
    report = build_report(inputs(instruments=rows), NOW)
    discovery = next(c for c in report.checks if c.name == "Five-symbol discovery")
    assert discovery.status is FAIL and "USDCHF" in discovery.detail


def unbound(symbol: str, detail: str) -> InstrumentDiagnostics:
    return instrument(
        symbol,
        broker_symbol=None,
        tick_age_s=None,
        forming_open_server=None,
        last_closed_open_server=None,
        stored_candles=0,
        health="FAILED",
        health_detail=detail,
    )


def test_an_ambiguous_pair_is_reported_as_ambiguous_not_as_missing() -> None:
    detail = (
        "EURUSD -> EURUSD.a (ambiguous; alternatives: EURUSD.b - pin one in Settings) "
        "Several broker symbols match; choose one in Settings."
    )
    rows = tuple(instrument(s) if s != "EURUSD" else unbound(s, detail) for s in FIVE)
    report = build_report(inputs(instruments=rows), NOW)
    check = next(c for c in report.checks if c.name == "Five-symbol discovery")
    assert (
        check.status is FAIL and "ambiguous" in check.detail and "not offered" not in check.detail
    )


def test_a_pair_that_is_not_bound_is_not_blamed_for_stale_ticks() -> None:
    missing = "No symbol matching USDCHF found at this broker; set one manually in Settings."
    rows = tuple(instrument(s) if s != "USDCHF" else unbound(s, missing) for s in FIVE)
    report = build_report(inputs(instruments=rows), NOW)
    ticks = next(c for c in report.checks if c.name == "Tick freshness")
    assert (
        ticks.status is PASS and "USDCHF" not in ticks.detail
    )  # the symbol check names it already


def test_a_forming_candle_one_minute_behind_shows_a_positive_lag() -> None:
    rows = tuple(instrument(s, forming_open_server=CURRENT_MINUTE - 60) for s in FIVE)
    row = build_report(inputs(instruments=rows), NOW).to_dict()["symbols"][0]
    assert row["forming_lag_minutes"] == 1 and row["expected_open_server"] == CURRENT_MINUTE


def test_per_pair_checks_name_the_pair_in_their_detail_and_data() -> None:
    rows = tuple(
        instrument(
            s,
            forming_open_server=CURRENT_MINUTE - 7200,
            last_closed_open_server=CURRENT_MINUTE - 7260,
        )
        for s in FIVE
    )
    report = build_report(
        inputs(instruments=rows, candles={s: candles(CURRENT_MINUTE - 7260) for s in FIVE}), NOW
    )
    minute = [c for c in report.checks if c.name == "Forming candle = current server minute"]
    assert [c.data["pair"] for c in minute] == list(FIVE)
    assert all(c.detail.startswith(f"{c.data['pair']}: ") for c in minute)


def test_a_forming_candle_two_hours_behind_with_flowing_ticks_is_a_time_convention_failure() -> (
    None
):
    rows = tuple(
        instrument(
            s,
            forming_open_server=CURRENT_MINUTE - 7200,
            last_closed_open_server=CURRENT_MINUTE - 7260,
        )
        for s in FIVE
    )
    report = build_report(
        inputs(instruments=rows, candles={s: candles(CURRENT_MINUTE - 7260) for s in FIVE}), NOW
    )
    failing = by_status(report, FAIL)
    assert "Forming candle = current server minute" in failing


def test_stale_ticks_are_reported_per_pair() -> None:
    rows = tuple(instrument(s, tick_age_s=300.0 if s == "AUDUSD" else 0.5) for s in FIVE)
    report = build_report(inputs(instruments=rows), NOW)
    ticks = next(c for c in report.checks if c.name == "Tick freshness")
    assert ticks.status is WARN and "AUDUSD" in ticks.detail


def detection_check(rows) -> object:  # type: ignore[no-untyped-def]
    report = build_report(inputs(instruments=rows), NOW)
    return next(c for c in report.checks if c.name == "New-candle detection after the boundary")


def test_slow_detection_of_new_candles_is_graded_against_the_three_second_limit() -> None:
    rows = tuple(
        instrument(
            s,
            scheduler_delay_ms=400.0,
            scheduler_delay_max_ms=7000.0 if s == "USDJPY" else 400.0,
        )
        for s in FIVE
    )
    check = detection_check(rows)
    assert check.status is WARN and "USDJPY" in check.detail  # type: ignore[attr-defined]


def test_a_late_candle_at_an_early_boundary_still_counts_when_the_latest_one_was_fast() -> None:
    """The verdict judged only each pair's latest detection, so the first boundary of a run dropped out."""
    rows = tuple(
        instrument(
            s, scheduler_delay_ms=300.0, scheduler_delay_max_ms=9000.0 if s == "GBPUSD" else 300.0
        )
        for s in FIVE
    )
    check = detection_check(rows)
    assert check.status is WARN and "GBPUSD 9.00 s" in check.detail  # type: ignore[attr-defined]


def test_a_pair_without_any_detection_yet_is_left_out_not_judged() -> None:
    rows = tuple(
        instrument(s, scheduler_delay_ms=None, scheduler_delay_max_ms=None, analyses_run=0)
        for s in FIVE
    )
    assert detection_check(rows).status is SKIP  # type: ignore[attr-defined]


def test_only_the_slowest_detection_field_is_judged() -> None:
    """Hand-built inputs: a row that carries a latest delay but no slowest one is left out, not guessed."""
    rows = tuple(instrument(s, scheduler_delay_ms=300.0, scheduler_delay_max_ms=None) for s in FIVE)
    assert detection_check(rows).status is SKIP  # type: ignore[attr-defined]


def test_a_missed_candle_minute_is_reported_by_the_verdict() -> None:
    rows = tuple(instrument(s, candles_missed=2 if s == "USDCHF" else 0) for s in FIVE)
    check = detection_check(rows)
    assert check.status is WARN and "USDCHF 2x" in check.detail  # type: ignore[attr-defined]


def test_the_symbol_rows_carry_the_slowest_detection_next_to_the_latest() -> None:
    row = build_report(inputs(), NOW).to_dict()["symbols"][0]
    assert row["last_scheduler_delay_ms"] == 320.0 and row["max_scheduler_delay_ms"] == 540.0


@pytest.mark.parametrize(("max_ms", "expected"), [(40.0, PASS), (400.0, WARN), (4500.0, FAIL)])
def test_ui_responsiveness_is_graded_by_the_longest_stall(
    max_ms: float, expected: CheckStatus
) -> None:
    stall = Stall(5.0, max_ms) if max_ms >= 100 else None
    calls = () if stall is None else (CallRecord("initialize", 4.9, max_ms + 50, False),)
    summary = StallSummary(
        60.0, 0 if stall is None else 1, 0.0 if stall is None else max_ms, max_ms, stall, calls
    )
    report = build_report(inputs(stalls=summary), NOW)
    check = next(c for c in report.checks if c.name == "Responsiveness of the Python threads")
    assert check.status is expected
    if expected is FAIL:
        assert "initialize" in check.detail  # the call that froze everything is named


def test_the_report_states_what_a_stall_means_for_the_window() -> None:
    summary = StallSummary(
        None,
        2,
        4500.0,
        4500.0,
        Stall(5.0, 4500.0),
        (CallRecord("rates_from_pos", 4.9, 4550.04, False),),
        worst_after_start_s=312.4,
    )
    data = build_report(inputs(stalls=summary), NOW).to_dict()["ui_responsiveness"]
    assert data["window_s"] is None  # null: the whole observation
    assert data["stall_count"] == 2 and data["max_stall_ms"] == 4500.0
    assert data["worst_stall_after_start_s"] == 312.4
    assert data["calls_during_worst_stall"] == [
        {"name": "copy_rates_from_pos", "duration_ms": 4550.0, "failed": False}
    ]
    assert (
        "copy_rates_from_pos" in data["explanation"]
        and "312 s after the start" in data["explanation"]
    )
    assert "max_stall_ever_ms" not in data and "stalls_in_window" not in data  # one meaning per key


def test_a_freeze_early_in_the_run_still_decides_the_verdict() -> None:
    """The defect this pins: the verdict looked at the last 60 s only, so a freeze while the terminal was
    attached (the moment that matters) had aged out of a 150 s run's report, which then said PASS."""
    calls = [CallRecord("initialize", 9.9, 2600.0, False)]
    monitor = StallMonitor(
        monotonic=lambda: 900.0,  # the report is made 15 minutes into the run
        correlate=lambda a, b: [
            c for c in calls if c.started_monotonic <= b and c.ended_monotonic >= a
        ],
    )
    monitor.observe(10.0, 12.5)  # a 2.5 s freeze in the first seconds
    report = build_report(inputs(stalls=monitor.summary()), NOW)
    check = next(c for c in report.checks if c.name == "Responsiveness of the Python threads")
    assert check.status is FAIL and "initialize" in check.detail
    assert report.to_dict()["verdict"]["failed"] == 1
    lines = report.to_text().splitlines()
    section = lines[
        lines.index("Responsiveness of the Python threads") + 1
    ]  # the section's own line
    assert "since the engine started" in section and "initialize" in section


def test_the_slowest_call_of_each_function_is_listed() -> None:
    calls = build_report(inputs(), NOW).to_dict()["mt5_calls"]
    # the gateway's "tick" is reported under MetaTrader's own name
    assert calls["by_function"]["symbol_info_tick"] == {
        "calls": 900,
        "failures": 0,
        "max_ms": 12.0,
        "last_ms": 2.0,
    }
    assert "tick" not in calls["by_function"]
    assert calls["slow_calls"][0]["name"] == "initialize"


def test_the_verdict_counts_each_status() -> None:
    rows = tuple(instrument(s, tick_age_s=900.0) for s in FIVE)
    verdict = build_report(inputs(instruments=rows), NOW).to_dict()["verdict"]
    assert verdict["failed"] >= 1 and verdict["failed"] + verdict["passed"] + verdict[
        "warnings"
    ] + verdict["skipped"] == len(build_report(inputs(instruments=rows), NOW).checks)


# ---------------------------------------------------------------------------------- text


def test_the_text_report_is_readable_and_lists_every_pair_and_every_check() -> None:
    text = build_report(inputs(), NOW).to_text()
    for pair in FIVE:
        assert pair in text
    assert "[PASS]" in text and "Server-time offset" in text and "MetaTrader 5 connection" in text
    assert text.count("\n") > 30


def test_a_report_with_failures_says_so_at_the_top() -> None:
    rows = tuple(instrument(s, tick_age_s=900.0) for s in FIVE)
    first_lines = build_report(inputs(instruments=rows), NOW).to_text().splitlines()[:6]
    assert any("FAIL" in line or "failed" in line.lower() for line in first_lines)


def test_json_output_is_strict_json() -> None:
    parsed = json.loads(json.dumps(build_report(inputs(), NOW).to_dict(), allow_nan=False))
    assert parsed["schema"] == 1


# ------------------------------------------------------------------- how long it looked


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (None, "an unknown time"),
        (12.3456, "12 s"),
        (45.0, "45 s"),
        (119.4, "119 s"),
        (150.0, "2.5 min"),
        (3600.0, "60.0 min"),
    ],
)
def test_the_report_says_how_long_it_observed(seconds: float | None, shown: str) -> None:
    """A clean report after twenty seconds means little; the reader must be able to see the twenty."""
    report = build_report(inputs(duration_s=seconds), NOW)
    assert report.to_dict()["observed_s"] == (None if seconds is None else round(seconds, 1))
    assert f"| observed for {shown}" in report.to_text().splitlines()[1]


# ------------------------------------------------------------------------- writing files


def test_the_report_is_written_as_json_and_text_side_by_side(tmp_path: Path) -> None:
    report = build_report(inputs(), NOW)
    json_file, text_file = write_report(report, tmp_path / "out" / "diagnostics-1.json")
    assert (json_file, text_file) == (
        tmp_path / "out" / "diagnostics-1.json",
        tmp_path / "out" / "diagnostics-1.txt",
    )
    assert json.loads(json_file.read_text(encoding="utf-8")) == json.loads(
        json.dumps(report.to_dict())
    )
    assert text_file.read_bytes() == report.to_text().encode("utf-8")


def test_both_files_use_unix_line_ends_on_every_platform(tmp_path: Path) -> None:
    """Written as bytes on purpose: a text-mode write on Windows would turn every newline into CRLF."""
    json_file, text_file = write_report(build_report(inputs(), NOW), tmp_path / "r.json")
    assert b"\r" not in json_file.read_bytes() and b"\r" not in text_file.read_bytes()


@pytest.mark.parametrize(
    ("given", "json_name", "text_name"),
    [
        ("report", "report.json", "report.txt"),
        ("report.JSON", "report.JSON", "report.txt"),
        ("report.final", "report.final.json", "report.final.txt"),
        ("report.txt", "report.txt.json", "report.txt.txt"),  # never overwrites the text twin
    ],
)
def test_a_name_without_json_gets_the_extension_instead_of_clobbering_a_file(
    tmp_path: Path, given: str, json_name: str, text_name: str
) -> None:
    json_file, text_file = write_report(build_report(inputs(), NOW), tmp_path / given)
    assert (json_file.name, text_file.name) == (json_name, text_name)
    assert json_file.is_file() and text_file.is_file() and json_file != text_file
    assert json.loads(json_file.read_text(encoding="utf-8"))["schema"] == 1


def test_the_text_twin_replaces_only_the_extension() -> None:
    assert text_path_for(Path("a.b") / "x.y.json") == Path("a.b") / "x.y.txt"


def test_an_unwritable_place_raises_oserror_for_the_caller_to_report(tmp_path: Path) -> None:
    blocker = tmp_path / "a file"
    blocker.write_text("x")
    with pytest.raises(OSError):  # a file in the way: NotADirectoryError or PermissionError
        write_report(build_report(inputs(), NOW), blocker / "r.json")
    assert not (tmp_path / "r.txt").exists()


def test_a_value_that_is_not_a_number_never_produces_invalid_json(tmp_path: Path) -> None:
    broken = build_report(inputs(), NOW)
    object.__setattr__(broken, "timing", {"analyses": float("nan")})
    with pytest.raises(ValueError, match="Out of range"):
        write_report(broken, tmp_path / "r.json")
    assert not (tmp_path / "r.json").exists()


@pytest.mark.parametrize(
    ("offset_s", "shown"),
    [
        (7200, "UTC +2.00 h"),
        (-10800, "UTC -3.00 h"),
        (19800, "UTC +5.50 h"),
        (20700, "UTC +5.75 h"),
    ],
)
def test_the_text_shows_the_server_offset_with_its_sign(offset_s: int, shown: str) -> None:
    clock = replace(inputs().clock, server_offset_seconds=offset_s)
    text = build_report(inputs(clock=clock), NOW).to_text()
    line = next(x for x in text.splitlines() if "server time" in x and "skew" in x)
    assert f"server time = {shown}" in line


def test_a_server_on_utc_plus_zero_is_a_measured_offset_not_a_missing_one() -> None:
    """Offset 0 is falsy: a broker whose server clock is UTC must not be reported as 'not measured'."""
    clock = replace(inputs().clock, server_offset_seconds=0)
    text = build_report(inputs(clock=clock), NOW).to_text()
    line = next(x for x in text.splitlines() if "skew" in x and "fresh ticks" in x)
    assert "server time = UTC +0.00 h" in line and "not measured" not in line


def test_an_event_list_is_cut_at_fifteen_lines_in_the_text_but_complete_in_the_json() -> None:
    events = tuple(
        {
            "occurred_at_utc": f"2027-01-18T10:{59 - i:02d}:00",
            "old_state": "A",
            "new_state": "B",
            "reason": f"r{i}",
        }
        for i in range(20)
    )
    report = build_report(inputs(connection_events=events), NOW)
    lines = report.to_text().splitlines()
    heading = next(i for i, x in enumerate(lines) if x.startswith("Recent connection events"))
    shown = []
    for line in lines[heading + 1 :]:
        if not line.startswith("  "):
            break
        shown.append(line)
    assert len(shown) == 15 and shown[0].endswith("| r0") and shown[-1].endswith("| r14")
    assert (
        len(report.to_dict()["events"]["connection"]) == 20
    )  # nothing is dropped from the data file


def test_the_text_says_so_when_the_server_offset_is_not_measured_yet() -> None:
    clock = replace(inputs().clock, status=ClockStatus.UNVERIFIED, server_offset_seconds=None)
    text = build_report(inputs(clock=clock), NOW).to_text()
    line = next(x for x in text.splitlines() if "skew" in x and "fresh ticks" in x)
    assert "server time offset not measured yet" in line and "UTC -" not in line


def test_the_spread_column_names_its_unit() -> None:
    text = build_report(inputs(), NOW).to_text()
    header = next(x for x in text.splitlines() if x.lstrip().startswith("pair "))
    assert header.rstrip().endswith("spread pts")
    row = next(x for x in text.splitlines() if x.lstrip().startswith("EURUSD "))
    assert row.rstrip().endswith("12.0")  # (1.10012 - 1.10000) / 1e-5 points


def test_each_event_list_says_how_it_is_ordered_and_what_its_columns_are() -> None:
    events = (
        {
            "occurred_at_utc": "2027-01-18T10:29:00",
            "old_state": "CONNECTED",
            "new_state": "ERROR",
            "reason": "lost",
        },
        {
            "occurred_at_utc": "2027-01-18T10:28:00",
            "old_state": "DISCONNECTED",
            "new_state": "CONNECTED",
            "reason": "ok",
        },
    )
    text = build_report(inputs(connection_events=events), NOW).to_text()
    lines = text.splitlines()
    heading = next(i for i, x in enumerate(lines) if x.startswith("Recent connection events"))
    assert lines[heading] == (
        "Recent connection events (newest first; occurred_at_utc | old_state | new_state | reason)"
    )
    assert lines[heading + 1] == "  2027-01-18T10:29:00 | CONNECTED | ERROR | lost"
    assert lines[heading + 2] == "  2027-01-18T10:28:00 | DISCONNECTED | CONNECTED | ok"
    assert "Recent operational events" not in text  # none: no empty section


def test_the_text_says_which_candle_times_it_shows_and_where_the_raw_ones_are() -> None:
    """The table shows UTC only; the heading must not promise raw epoch seconds the text lacks."""
    report = build_report(inputs(), NOW)
    text = report.to_text()
    heading = next(line for line in text.splitlines() if line.startswith("Pairs ("))
    assert (
        "measured offset" in heading
        and "JSON file also holds the raw server epoch seconds" in heading
    )
    row = report.to_dict()["symbols"][0]
    assert isinstance(row["last_closed_open_server"], int)  # the promise is kept in the JSON
    assert str(row["last_closed_open_server"]) not in text  # and the text really does not show them


def test_a_non_finite_number_from_the_terminal_becomes_null_and_the_report_is_still_written(
    tmp_path: Path,
) -> None:
    """A NaN or infinite price/age must not cost the owner the whole report (strict JSON forbids them)."""
    odd = instrument("EURUSD", bid=float("nan"), ask=float("inf"), tick_age_s=float("nan"))
    others = [instrument(s) for s in FIVE[1:]]
    report = build_report(inputs(instruments=(odd, *others)), NOW)
    row = report.to_dict()["symbols"][0]
    assert row["bid"] is None and row["ask"] is None and row["tick_age_s"] is None
    assert row["spread_points"] is None  # inf - nan is not a number either: nothing is invented
    json_path, text_path = write_report(report, tmp_path / "r.json")
    parsed = json.loads(
        json_path.read_text(encoding="utf-8"),
        parse_constant=lambda name: pytest.fail(f"the file holds the non-standard literal {name}"),
    )
    assert parsed["symbols"][0]["bid"] is None
    assert "EURUSD" in text_path.read_text(encoding="utf-8")  # the text report is still readable
