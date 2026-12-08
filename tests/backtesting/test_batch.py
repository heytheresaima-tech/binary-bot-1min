"""The batch summary: five reports, one table, and the correction for looking at five instruments."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from binary_bot.backtesting.batch import (
    BATCH_SCHEMA,
    CANDIDATE_PREFIX,
    PairResult,
    batch_to_dict,
    render_batch_markdown,
    save_batch_json,
    summarize_batch,
)
from binary_bot.backtesting.config import BacktestConfig, WalkForwardConfig
from binary_bot.backtesting.data import summarize
from binary_bot.backtesting.metrics import VERDICT_CANDIDATE, wilson_interval
from binary_bot.backtesting.parity import WindowParity
from binary_bot.backtesting.report import PROXY_BANNER, BacktestReport
from binary_bot.backtesting.runner import run_backtest
from binary_bot.configuration.settings import AppSettings
from fixtures.backtest_data import ar1_series

SETTINGS = AppSettings()
CONFIDENCE = 0.95


def make_report(symbol: str, seed: int, **cfg: object) -> BacktestReport:
    config = BacktestConfig(
        symbol=symbol,
        walk_forward=WalkForwardConfig(enabled=False),
        min_trades_conclusive=100,
        causality_checks=3,
        **cfg,  # type: ignore[arg-type]
    )
    return run_backtest(ar1_series(1000, 0.2, seed=seed), SETTINGS, config)


@pytest.fixture(scope="module")
def reports() -> dict[str, BacktestReport]:
    return {
        "EURUSD": make_report("EURUSD", 1, family_size=3),
        "GBPUSD": make_report("GBPUSD", 2, family_size=3),
        "USDJPY": make_report("USDJPY", 3, family_size=3),
    }


def with_oos(report: BacktestReport, **changes: object) -> BacktestReport:
    parts = tuple(
        replace(p, stats=replace(p.stats, **changes)) if p.name == "oos" else p
        for p in report.partitions
    )
    return replace(report, partitions=parts)


def ok(report: BacktestReport, name: str = "") -> PairResult:
    return PairResult(
        report.symbol,
        f"{report.symbol.lower()}.csv",
        report,
        None,
        json_file=f"{name or report.symbol}.json",
        md_file=f"{name or report.symbol}.md",
    )


def failed(symbol: str, why: str = "file not found: x.csv") -> PairResult:
    return PairResult(symbol, "x.csv", None, why)


# ------------------------------------------------------------------------------ rows


def test_a_row_carries_the_numbers_of_its_report(reports: dict[str, BacktestReport]) -> None:
    report = with_oos(reports["EURUSD"], p_value=0.004)
    summary = summarize_batch([ok(report)], family_size=3)
    (row,) = summary.rows
    oos = report.partition("oos").stats
    assert (row.symbol, row.status, row.error) == ("EURUSD", "ok", None)
    assert row.source == "eurusd.csv" and row.bars == 1000 == report.provenance.evaluated_bars
    assert row.span_days == report.data.span_days and row.signals == report.overall.n_signals
    assert (row.oos_decided, row.oos_win_rate) == (oos.decided, oos.win_rate)
    assert (row.oos_ci_low, row.oos_ci_high) == (oos.ci_low, oos.ci_high)
    assert row.p_value == 0.004 and row.p_adjusted == pytest.approx(0.012)  # p x family size
    assert row.walk_forward_decided is None and row.walk_forward_win_rate is None  # not run
    assert (row.verdict, row.verdict_detail) == (report.verdict, report.verdict_detail)
    assert row.result_sha256 == report.provenance.result_sha256
    assert row.source_sha256 is None  # no file was read, so no file hash is invented
    assert (row.json_file, row.md_file) == ("EURUSD.json", "EURUSD.md")
    assert not row.spread_warning


def test_a_row_shows_the_evaluated_window_not_the_whole_file() -> None:
    full = ar1_series(1400, 0.2, seed=6)
    config = BacktestConfig(
        symbol="EURUSD",
        max_bars=1000,
        walk_forward=WalkForwardConfig(enabled=False),
        causality_checks=3,
    )
    report = run_backtest(full, SETTINGS, config, data=summarize(full, source="eurusd.csv"))
    assert report.data.bars == 1400 and report.provenance.evaluated_bars == 1000
    assert summarize_batch([ok(report)], family_size=1).rows[0].bars == 1000


def test_the_adjusted_p_is_capped_at_one_and_missing_when_there_is_no_p(
    reports: dict[str, BacktestReport],
) -> None:
    big = summarize_batch([ok(with_oos(reports["EURUSD"], p_value=0.4))], family_size=5).rows[0]
    assert big.p_adjusted == 1.0
    exact = summarize_batch([ok(with_oos(reports["EURUSD"], p_value=0.2))], family_size=5).rows[0]
    assert exact.p_adjusted == 1.0  # 0.2 x 5 is exactly 1
    none = summarize_batch([ok(with_oos(reports["EURUSD"], p_value=None))], family_size=2).rows[0]
    assert none.p_value is None and none.p_adjusted is None


def test_walk_forward_and_file_hash_appear_when_the_report_has_them() -> None:
    config = BacktestConfig(
        symbol="EURUSD",
        walk_forward=WalkForwardConfig(train_bars=500, test_bars=200),
        min_trades_conclusive=100,
        causality_checks=3,
    )
    report = run_backtest(ar1_series(1600, 0.2, seed=4), SETTINGS, config)
    assert report.walk_forward is not None
    pooled = report.walk_forward.pooled_fixed
    stamped = replace(report, provenance=replace(report.provenance, source_sha256="ab" * 32))
    row = summarize_batch([ok(stamped)], family_size=1).rows[0]
    assert (row.walk_forward_decided, row.walk_forward_win_rate) == (
        pooled.decided,
        pooled.win_rate,
    )
    assert row.source_sha256 == "ab" * 32


@pytest.mark.parametrize(
    ("parity", "text"),
    [
        (WindowParity(2000, 5, 5, 4, 6, 0, 0, 0, 0, 0.0, (), "n"), "passed (10 bars)"),
        (WindowParity(2000, 5, 5, 4, 3, 0, 2, 1, 2, 0.1, (), "n"), "2 of 10 bars differ"),
        (
            WindowParity(2000, 5, 5, 4, 5, 0, 1, 0, 0, 0.1, (), "n"),
            "passed (10 bars)",
        ),  # not material
        (
            WindowParity(2000, 0, 0, 0, 0, 0, 0, 0, 0, None, (), "not measured: why"),
            "not measured: why",
        ),
    ],
)
def test_parity_is_summarised_in_a_few_words(
    reports: dict[str, BacktestReport], parity: WindowParity, text: str
) -> None:
    row = summarize_batch([ok(replace(reports["EURUSD"], parity=parity))], family_size=1).rows[0]
    assert row.parity == text


def test_a_missing_spread_is_flagged_in_the_row(reports: dict[str, BacktestReport]) -> None:
    flagged = replace(reports["EURUSD"], warnings=("x", "SPREAD: The data carries no spread."))
    assert summarize_batch([ok(flagged)], family_size=1).rows[0].spread_warning
    assert (
        not summarize_batch(
            [ok(replace(reports["EURUSD"], warnings=("a SPREAD x",)))], family_size=1
        )
        .rows[0]
        .spread_warning
    )


def test_a_failed_instrument_is_a_row_with_its_reason_and_no_numbers() -> None:
    (row,) = summarize_batch([failed("USDCHF", "boom")], family_size=1).rows
    assert (row.symbol, row.status, row.error, row.source) == ("USDCHF", "failed", "boom", "x.csv")
    assert row.bars is None and row.verdict is None and row.p_adjusted is None
    assert row.result_sha256 is None and not row.spread_warning


# -------------------------------------------------------------------- the whole summary


def test_the_summary_states_the_correction_it_applied(reports: dict[str, BacktestReport]) -> None:
    summary = summarize_batch([ok(r) for r in reports.values()], family_size=5)
    assert summary.schema == BATCH_SCHEMA and summary.banner == PROXY_BANNER
    assert summary.family_size == 5 and summary.alpha == 0.05
    assert summary.alpha_per_test == pytest.approx(0.01)
    assert summary.false_candidate_chance_uncorrected == pytest.approx(1 - 0.95**5)
    assert summary.confidence == CONFIDENCE
    assert [r.symbol for r in summary.rows] == ["EURUSD", "GBPUSD", "USDJPY"]  # the order given
    one = summarize_batch([ok(reports["EURUSD"])], family_size=1)
    assert one.false_candidate_chance_uncorrected == pytest.approx(0.05)


def test_the_family_cannot_be_smaller_than_the_number_of_instruments(
    reports: dict[str, BacktestReport],
) -> None:
    both = [ok(reports["EURUSD"]), ok(reports["GBPUSD"])]
    with pytest.raises(ValueError, match="smaller than the number of instruments"):
        summarize_batch(both, family_size=1)
    assert summarize_batch(both, family_size=2).family_size == 2


def test_the_confidence_level_follows_the_reports() -> None:
    report = make_report("EURUSD", 1, confidence=0.9)
    summary = summarize_batch([ok(report)], family_size=1)
    assert summary.confidence == 0.9 and "90% CI" in render_batch_markdown(summary)
    assert summarize_batch([failed("EURUSD")], family_size=1).confidence == 0.95
    # a failed first instrument does not hide the level the others were run at
    later = summarize_batch([failed("GBPUSD"), ok(report)], family_size=2)
    assert later.confidence == 0.9


def candidate(report: BacktestReport) -> BacktestReport:
    return replace(report, verdict=VERDICT_CANDIDATE)


def test_only_an_unchanged_candidate_verdict_counts_as_a_candidate(
    reports: dict[str, BacktestReport],
) -> None:
    assert CANDIDATE_PREFIX == "CANDIDATE EDGE" and VERDICT_CANDIDATE.startswith(CANDIDATE_PREFIX)
    withdrawn = replace(
        reports["USDJPY"],
        verdict="NO DETECTABLE EDGE - the out-of-sample partition looked favourable but it is not "
        "significant after correcting for 3 hypotheses tested (needs p < 0.0167, observed p = 0.03)",
    )
    summary = summarize_batch(
        [ok(candidate(reports["EURUSD"])), ok(reports["GBPUSD"]), ok(withdrawn)], family_size=3
    )
    assert summary.candidates == ("EURUSD",) and summary.failed == ()


def test_the_headline_says_what_a_candidate_is_and_is_not(
    reports: dict[str, BacktestReport],
) -> None:
    none = summarize_batch([ok(reports["EURUSD"]), ok(reports["GBPUSD"])], family_size=5)
    assert (
        none.headline
        == "No instrument shows a candidate edge after correcting for 5 instruments (2 ran)."
    )
    two = summarize_batch(
        [ok(candidate(reports["EURUSD"])), ok(reports["GBPUSD"]), ok(candidate(reports["USDJPY"]))],
        family_size=3,
    )
    assert two.headline == (
        "2 of 3 instruments (EURUSD, USDJPY) pass the threshold corrected for 3 instruments. That is "
        "a hypothesis for independent forward testing, not evidence of profit."
    )
    mixed = summarize_batch(
        [ok(reports["EURUSD"]), failed("GBPUSD"), failed("USDJPY")], family_size=3
    )
    assert mixed.headline == (
        "No instrument shows a candidate edge after correcting for 3 instruments (1 ran). "
        "2 could not be run: GBPUSD, USDJPY."
    )
    assert mixed.failed == ("GBPUSD", "USDJPY")
    nothing = summarize_batch([failed("EURUSD"), failed("GBPUSD")], family_size=2)
    assert nothing.headline == "No data set could be run." and nothing.pooled is None


# -------------------------------------------------------------------------------- pooled


def test_the_pooled_line_adds_up_the_out_of_sample_decisions(
    reports: dict[str, BacktestReport],
) -> None:
    a = with_oos(reports["EURUSD"], wins=60, losses=40)
    b = with_oos(reports["GBPUSD"], wins=30, losses=70)
    summary = summarize_batch([ok(a), ok(b), failed("USDJPY")], family_size=3)
    pooled = summary.pooled
    assert pooled is not None
    assert (pooled.instruments, pooled.wins, pooled.losses) == (2, 90, 110)
    assert pooled.win_rate == pytest.approx(0.45)
    low, high = wilson_interval(90, 200, CONFIDENCE)
    assert (pooled.ci_low, pooled.ci_high) == (pytest.approx(low), pytest.approx(high))
    assert pooled.break_even == reports["EURUSD"].overall.break_even
    assert "no verdict is drawn from it" in pooled.note and "US dollar" in pooled.note


def test_a_pooled_line_without_decisions_has_no_rate(reports: dict[str, BacktestReport]) -> None:
    empty = with_oos(reports["EURUSD"], wins=0, losses=0)
    pooled = summarize_batch([ok(empty)], family_size=1).pooled
    assert pooled is not None and pooled.win_rate is None and pooled.ci_low is None
    assert "## Pooled" not in render_batch_markdown(summarize_batch([ok(empty)], family_size=1))


# -------------------------------------------------------------------------- fingerprint


def test_the_batch_fingerprint_follows_the_results_not_the_order(
    reports: dict[str, BacktestReport],
) -> None:
    a, b = ok(reports["EURUSD"]), ok(reports["GBPUSD"])
    base = summarize_batch([a, b], family_size=2).batch_sha256
    assert summarize_batch([b, a], family_size=2).batch_sha256 == base
    assert summarize_batch([a, b], family_size=3).batch_sha256 != base
    other = replace(
        reports["GBPUSD"],
        provenance=replace(reports["GBPUSD"].provenance, result_sha256="9" * 64),
    )
    assert summarize_batch([a, ok(other)], family_size=2).batch_sha256 != base
    assert summarize_batch([a], family_size=2).batch_sha256 != base
    assert summarize_batch([a, failed("GBPUSD")], family_size=2).batch_sha256 == (
        summarize_batch([a, failed("USDJPY")], family_size=2).batch_sha256
    )  # a run that failed contributes nothing


# ---------------------------------------------------------------------------- rendering


def test_the_markdown_shows_the_raw_and_the_corrected_p_side_by_side(
    reports: dict[str, BacktestReport],
) -> None:
    eur = with_oos(reports["EURUSD"], p_value=0.0123)
    summary = summarize_batch([ok(eur), failed("GBPUSD", "file not found: gb.csv")], family_size=5)
    text = render_batch_markdown(summary)
    assert text.startswith("# Backtest batch - 2 instrument(s)\n\n> **PROXY BACKTEST")
    assert f"batch fingerprint `{summary.batch_sha256}`" in text
    assert "Every instrument was judged against p < 0.0100 (0.05 / 5), not p < 0.05." in text
    assert "at least one false candidate 22.6% of the time" in text
    assert (
        "| Instrument | Bars | Signals | OOS decided | OOS win rate | 95% CI | p | p x 5 |" in text
    )
    row = next(line for line in text.splitlines() if line.startswith("| EURUSD | 1000 |"))
    assert " 0.0123 | 0.0615 |" in row and row.endswith(f"| {eur.verdict} |")
    assert "| GBPUSD | - | - | - | - | - | - | - | - | - | **not run** |" in text
    assert "**GBPUSD was not run:** file not found: gb.csv" in text
    assert (
        f"| EURUSD | `EURUSD.json`, `EURUSD.md` | `eurusd.csv` | - | `{eur.provenance.result_sha256}` |"
        in text
    )
    assert "| GBPUSD | - | `x.csv` | - | - |" in text
    assert text.index(summary.headline) < text.index("| Instrument | Bars")


def test_the_markdown_marks_a_run_without_spread_and_shows_the_pooled_block(
    reports: dict[str, BacktestReport],
) -> None:
    eur = replace(with_oos(reports["EURUSD"], wins=60, losses=40), warnings=("SPREAD: x",))
    text = render_batch_markdown(summarize_batch([ok(eur)], family_size=1))
    row = next(line for line in text.splitlines() if line.startswith("| EURUSD | 1000 |"))
    assert row.endswith("(no spread) |")
    assert "- 1 instrument(s): 60 wins and 40 losses, win rate 60.0% (95% CI " in text
    assert "against a break-even of 55.6%" in text


# --------------------------------------------------------------------------------- JSON


def test_the_json_summary_is_plain_json_that_round_trips(
    reports: dict[str, BacktestReport], tmp_path: Path
) -> None:
    summary = summarize_batch([ok(reports["EURUSD"]), failed("GBPUSD", "boom")], family_size=2)
    target = tmp_path / "new" / "folder" / "batch.json"
    save_batch_json(summary, target)  # creates the folders
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert loaded == batch_to_dict(summary)
    assert loaded["schema"] == 1 and loaded["family_size"] == 2 and loaded["failed"] == ["GBPUSD"]
    assert loaded["rows"][1]["error"] == "boom" and loaded["rows"][1]["verdict"] is None
    assert loaded["rows"][0]["result_sha256"] == reports["EURUSD"].provenance.result_sha256
    assert loaded["batch_sha256"] == summary.batch_sha256
    nan = replace(summary, alpha_per_test=math.nan)
    assert batch_to_dict(nan)["alpha_per_test"] is None  # never an invalid-JSON NaN
