"""End-to-end backtests. The statistical contract: noise must not look like an edge, a planted effect
must be found, and a look-ahead leak must be reported."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import numpy as np
import pytest

from binary_bot.backtesting.config import BacktestConfig, WalkForwardConfig
from binary_bot.backtesting.data import BacktestDataError
from binary_bot.backtesting.metrics import (
    VERDICT_BELOW,
    VERDICT_CANDIDATE,
    VERDICT_NO_EDGE,
    VERDICT_SMALL,
    compute_stats,
)
from binary_bot.backtesting.parity import WindowParity
from binary_bot.backtesting.report import REPORT_SCHEMA, BacktestReport, jsonable, render_markdown
from binary_bot.backtesting.runner import (
    BacktestCancelledError,
    _warnings,
    derive_verdict,
    run_backtest,
)
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.enums import Direction, OutcomeResult
from binary_bot.market import indicators
from fixtures.backtest_data import ar1_series

SETTINGS = AppSettings()
BE = 1 / 1.8
W, L = OutcomeResult.WIN, OutcomeResult.LOSS


def config(**kw) -> BacktestConfig:  # type: ignore[no-untyped-def]
    base = {
        "walk_forward": WalkForwardConfig(train_bars=2500, test_bars=1000),
        "min_trades_conclusive": 100,
        "min_segment_trades": 20,
        "causality_checks": 5,
    }
    base.update(kw)
    return BacktestConfig(**base)


def stats_for(wins: int, losses: int, *, min_trades: int = 100):  # type: ignore[no-untyped-def]
    outcomes = [W] * wins + [L] * losses
    np.random.default_rng(1).shuffle(outcomes)  # type: ignore[arg-type]  # un-clustered, like independent trades
    pnl = [0.8 if o is W else -1.0 for o in outcomes]
    return compute_stats(
        outcomes,
        pnl,
        [0.7] * len(outcomes),
        break_even=BE,
        payout=0.8,
        min_trades=min_trades,
        bootstrap=True,  # a CANDIDATE verdict also requires the block-bootstrap interval to agree
    )


# ---------------------------------------------------------------------------- the statistical contract


@pytest.mark.slow
def test_driftless_random_walks_never_show_an_edge() -> None:
    """Sanity check: noise in, no edge out - across several independent series."""
    wins = decided = 0
    ci_contains_half = 0
    for seed in (101, 102, 103, 104):
        report = run_backtest(ar1_series(9000, 0.0, seed=seed), SETTINGS, config())
        assert VERDICT_CANDIDATE not in report.verdict, f"seed {seed}: {report.verdict}"
        assert (
            report.walk_forward is None
            or report.walk_forward.pooled_fixed.verdict != VERDICT_CANDIDATE
        )
        o = report.overall
        wins, decided = wins + o.wins, decided + o.decided
        ci_contains_half += (
            o.ci_low is not None and o.ci_high is not None and o.ci_low <= 0.5 <= o.ci_high
        )
        assert o.win_rate is not None and o.win_rate < BE  # never above the assumed break-even
        assert (
            o.expectancy is not None and o.expectancy < 0
        )  # costless proxy, still a losing game at 80% payout
        assert report.causality.passed
    assert decided > 1500
    assert 0.46 < wins / decided < 0.54  # pooled win rate is a coin flip
    assert ci_contains_half >= 3


@pytest.mark.slow
def test_planted_serial_momentum_is_detected_so_the_pipeline_has_power() -> None:
    """The mirror image of the null test: a real, planted effect must be found out-of-sample."""
    report = run_backtest(ar1_series(12000, 0.30, seed=7), SETTINGS, config())
    oos = report.partition("oos").stats
    assert oos.sample_adequate and oos.win_rate is not None and oos.win_rate > 0.62
    assert oos.verdict == VERDICT_CANDIDATE and report.verdict == VERDICT_CANDIDATE
    assert (
        report.walk_forward is not None
        and report.walk_forward.pooled_fixed.verdict == VERDICT_CANDIDATE
    )
    train, oos_rate = report.partition("train").stats.win_rate, oos.win_rate
    assert train is not None and abs(train - oos_rate) < 0.1  # a real effect persists out of sample
    assert report.selection.threshold is not None and report.oos_selected is not None
    assert (
        "independent forward validation" in report.verdict
    )  # a candidate is never presented as proof


@pytest.mark.slow
def test_a_look_ahead_leak_is_reported_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    original = indicators.zscore

    def leaky(x, window):  # type: ignore[no-untyped-def]
        out = original(x, window)
        global_z = (x - np.mean(x)) / (np.std(x) + 1e-12)
        return np.where(np.isfinite(out), 0.5 * out + 0.5 * global_z, out)

    monkeypatch.setattr(indicators, "zscore", leaky)
    report = run_backtest(
        ar1_series(2500, 0.0, seed=5),
        SETTINGS,
        config(walk_forward=WalkForwardConfig(enabled=False), causality_checks=12),
    )
    assert not report.causality.passed and report.causality.mismatches > 0
    assert any("CAUSALITY SPOT-CHECK FAILED" in w for w in report.warnings)


# ---------------------------------------------------------------------------- report contents


@pytest.fixture(scope="module")
def report() -> BacktestReport:
    return run_backtest(
        ar1_series(7000, 0.30, seed=11),
        SETTINGS,
        config(
            surrogates=2,
            surrogate_block=1,
            label="unit-test run",
            walk_forward=WalkForwardConfig(train_bars=2500, test_bars=900),
        ),
    )


def test_report_is_labelled_as_a_proxy_and_states_every_assumption(report: BacktestReport) -> None:
    assert (
        report.schema == REPORT_SCHEMA
        and report.label == "unit-test run"
        and report.symbol == "EURUSD"
    )
    assert "PROXY" in report.banner and "NOT reproduce" in report.banner
    for key in (
        "model",
        "entry",
        "expiry",
        "price_feed",
        "spread",
        "tie",
        "payout",
        "decision_timing",
        "latency",
        "data_quality",
        "thresholds",
        "execution",
        "independence",
    ):
        assert report.assumptions[key], key
    assert "not any broker" in report.assumptions["model"]
    assert report.warnings[0].startswith("Proxy settlement")
    assert report.config["simulated_latency_ms"] == 300 and report.config["seed"] == 12345


def test_partitions_cover_the_data_in_order_without_overlap(report: BacktestReport) -> None:
    names = [p.name for p in report.partitions]
    assert names == ["train", "validation", "oos"]
    t, v, o = report.partitions
    assert t.last_index < v.first_index and v.last_index < o.first_index
    assert t.start_server_time is not None and o.end_server_time is not None
    assert t.start_server_time < v.start_server_time < o.start_server_time  # type: ignore[operator]
    assert (
        report.simulation.first_index == t.first_index
        and report.simulation.last_index == o.last_index
    )
    assert sum(p.stats.n_signals for p in report.partitions) <= report.overall.n_signals


def test_threshold_selection_sees_no_out_of_sample_information(report: BacktestReport) -> None:
    assert [r.threshold for r in report.selection.sweep] == list(report.config["threshold_grid"])
    for row in report.selection.sweep:
        assert hasattr(row, "train") and hasattr(row, "validation") and not hasattr(row, "oos")


def test_overfitting_diagnostics_are_present_and_honest(report: BacktestReport) -> None:
    d = report.diagnostics
    assert d.decay.note and d.calibration_all.note and d.segments_tested > 0
    assert d.expected_false_positives == pytest.approx(0.05 * d.segments_tested, abs=0.01)
    assert (
        d.segments_surviving_correction <= d.segments_nominally_significant
    )  # correction only removes
    assert any("exploratory" in n for n in d.notes) and any("biased upwards" in n for n in d.notes)
    assert len(report.sensitivity) == 5 and report.sensitivity[0].scenario == "as configured"
    assert report.surrogates is not None and report.surrogates.runs == 2


def test_json_export_is_strict_json_and_round_trips(report: BacktestReport, tmp_path) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "out" / "r.json"
    report.save_json(path)
    loaded = json.loads(
        path.read_text(encoding="utf-8")
    )  # allow_nan=False upstream => strictly valid
    assert loaded["schema"] == REPORT_SCHEMA and loaded["symbol"] == "EURUSD"
    assert loaded["overall"]["n_signals"] == report.overall.n_signals
    assert loaded["partitions"][2]["name"] == "oos"
    assert loaded["selection"]["sweep"][0]["train"]["break_even"] == pytest.approx(BE)
    assert loaded["causality"]["checked"] == 5 and isinstance(loaded["verdict"], str)
    assert all(isinstance(v, str) for v in loaded["assumptions"].values())
    assert report.to_dict() == loaded or json.loads(json.dumps(report.to_dict())) == loaded


def test_jsonable_handles_every_type_it_may_meet() -> None:
    class Color:
        pass

    out = jsonable(
        {
            "enum": Direction.CALL,
            "nan": math.nan,
            "inf": math.inf,
            "np_int": np.int64(3),
            "np_float": np.float64(1.5),
            "np_nan": np.float64("nan"),
            "tuple": (1, (2, 3)),
            "none": None,
            "bool": True,
            "other": Color,
        }
    )
    assert isinstance(out, dict)
    assert out["enum"] == "CALL" and out["nan"] is None and out["inf"] is None
    assert out["np_int"] == 3 and out["np_float"] == 1.5 and out["np_nan"] is None
    assert out["tuple"] == [1, [2, 3]] and out["none"] is None and out["bool"] is True
    assert isinstance(out["other"], str)
    json.dumps(out, allow_nan=False)


def test_markdown_contains_every_section_and_the_proxy_banner(report: BacktestReport) -> None:
    md = render_markdown(report)
    for heading in (
        "# Backtest report - EURUSD - unit-test run",
        "## Verdict",
        "## Data",
        "## Assumptions",
        "## Results (configured publication thresholds)",
        "## Threshold selection (train + validation only)",
        "## Walk-forward",
        "## Overfitting diagnostics",
        "## Structure-destroyed control",
        "## Settlement sensitivity",
        "## Segments",
        "## Simulation",
    ):
        assert heading in md, heading
    assert "PROXY BACKTEST" in md and report.verdict in md and "break-even" in md.lower()
    assert "proves nothing about live profit" in md
    assert "guarantee" not in md.lower()
    if not report.partition("oos").stats.sample_adequate:
        assert "Small samples are not conclusive" in md


# ---------------------------------------------------------------------------- verdict logic


def test_walk_forward_can_veto_a_favourable_out_of_sample_partition() -> None:
    lucky = stats_for(260, 140)  # 65% on 400: looks like an edge
    assert lucky.verdict == VERDICT_CANDIDATE
    flat = stats_for(200, 200)  # walk-forward pooled: below break-even
    verdict, detail = derive_verdict(lucky, flat)
    assert (
        VERDICT_CANDIDATE not in verdict
        and VERDICT_NO_EDGE in verdict
        and "did not confirm" in verdict
    )
    assert "Walk-forward pooled" in detail and "65.0%" in detail
    confirmed, _ = derive_verdict(lucky, stats_for(255, 145))
    assert confirmed == VERDICT_CANDIDATE
    undecided = stats_for(224, 176)  # 56% on 400: above break-even, but not distinguishable from it
    assert undecided.verdict == VERDICT_NO_EDGE
    verdict, _ = derive_verdict(lucky, undecided)
    assert VERDICT_CANDIDATE not in verdict and "did not confirm" in verdict


def test_unconfirmed_candidate_says_so_instead_of_staying_silent() -> None:
    lucky = stats_for(260, 140)
    verdict, detail = derive_verdict(lucky, None)
    assert verdict == VERDICT_CANDIDATE and "not been cross-checked" in detail
    verdict, detail = derive_verdict(lucky, stats_for(30, 20))
    assert verdict == VERDICT_CANDIDATE and "too small to cross-check" in detail


def test_other_verdicts_pass_through_and_confidence_is_formatted() -> None:
    verdict, detail = derive_verdict(stats_for(150, 250), stats_for(150, 250), confidence=0.9)
    assert verdict == VERDICT_BELOW and "90% CI" in detail
    verdict, detail = derive_verdict(stats_for(30, 10), None)
    assert verdict.startswith(VERDICT_SMALL)
    none_verdict, none_detail = derive_verdict(
        compute_stats([], [], [], break_even=BE, payout=0.8), None
    )
    assert none_verdict == "NO SIGNALS" and "win rate n/a" in none_detail


# ---------------------------------------------------------------------------- run control and edge cases


def test_too_little_data_is_refused_with_the_required_size() -> None:
    with pytest.raises(BacktestDataError, match="not enough"):
        run_backtest(ar1_series(500), SETTINGS, config())


def test_progress_reports_every_stage_and_ends_at_one() -> None:
    seen: list[tuple[str, float]] = []
    run_backtest(
        ar1_series(1500, 0.0, seed=2),
        SETTINGS,
        config(walk_forward=WalkForwardConfig(enabled=False), surrogates=1),
        progress=lambda s, f: seen.append((s, f)),
    )
    stages = [s for s, _ in seen]
    assert stages[0] == "features" and stages[-1] == "done" and seen[-1][1] == 1.0
    assert {"simulation", "analysis", "sensitivity", "surrogates"} <= set(stages)
    fractions = [f for _, f in seen]
    assert fractions == sorted(fractions)  # monotonic


def test_cancellation_raises_instead_of_returning_a_misleading_report() -> None:
    quiet = config(walk_forward=WalkForwardConfig(enabled=False))
    with pytest.raises(BacktestCancelledError, match="during the simulation"):
        run_backtest(ar1_series(1500), SETTINGS, quiet, cancelled=lambda: True)

    # cancel the moment the simulation reports completion: caught by the post-simulation check
    state = {"stop": False}

    def stop_when_simulated(stage: str, fraction: float) -> None:
        if stage == "simulation" and fraction >= 0.65:
            state["stop"] = True

    with pytest.raises(BacktestCancelledError, match="during the simulation"):
        run_backtest(
            ar1_series(1500),
            SETTINGS,
            quiet,
            progress=stop_when_simulated,
            cancelled=lambda: state["stop"],
        )

    # cancel during the late analysis stages: caught by the final check, still no partial report
    state["stop"] = False

    def stop_at_sensitivity(stage: str, fraction: float) -> None:
        if stage == "sensitivity":
            state["stop"] = True

    with pytest.raises(BacktestCancelledError, match="before completion"):
        run_backtest(
            ar1_series(1500),
            SETTINGS,
            quiet,
            progress=stop_at_sensitivity,
            cancelled=lambda: state["stop"],
        )


def test_max_bars_keeps_only_the_most_recent_data_and_small_runs_warn() -> None:
    series = ar1_series(4000, 0.0, seed=3)
    rep = run_backtest(
        series,
        SETTINGS,
        config(max_bars=2000, walk_forward=WalkForwardConfig(train_bars=40_000, test_bars=10_000)),
    )
    assert rep.data.bars == 2000 and rep.data.first_server_time == int(series.time[-2000])
    text = " ".join(rep.warnings)
    assert "Only 1 days" in text
    assert "Fewer than 20,000 bars" in text and "Walk-forward skipped" in text
    assert "Small samples are not conclusive" in text
    assert rep.walk_forward is None


def test_no_signals_is_a_valid_outcome_and_is_reported_as_such() -> None:
    flat = ar1_series(1500, 0.0, seed=4, sigma=1e-9)  # essentially no movement: nothing to trade
    rep = run_backtest(flat, SETTINGS, config(walk_forward=WalkForwardConfig(enabled=False)))
    assert rep.overall.n_signals == 0 and rep.verdict == "NO SIGNALS"
    assert any("NO SIGNAL is a valid result" in w for w in rep.warnings)


# ------------------------------------------------------ guards against over-reading a result


def test_a_candidate_must_survive_the_correction_for_the_number_of_hypotheses() -> None:
    borderline = stats_for(244, 156)  # 61% on 400: p = 0.0158, a candidate when tested alone
    confirming = stats_for(255, 145)
    assert borderline.verdict == VERDICT_CANDIDATE
    assert borderline.p_value is not None and 0.01 < borderline.p_value < 0.05 / 3
    assert derive_verdict(borderline, confirming)[0] == VERDICT_CANDIDATE
    assert derive_verdict(borderline, confirming, family_size=3)[0] == VERDICT_CANDIDATE
    verdict, detail = derive_verdict(borderline, confirming, family_size=5)
    assert verdict == (
        f"{VERDICT_NO_EDGE} - the out-of-sample partition looked favourable but it is not "
        "significant after correcting for 5 hypotheses tested (needs p < 0.0100, observed p = 0.0158)"
    )
    assert "Out-of-sample: 400 decided signals, win rate 61.0%" in detail  # the facts are unchanged
    strong = stats_for(250, 150)  # p = 0.0029: survives a family of ten, not of twenty
    assert derive_verdict(strong, confirming, family_size=10)[0] == VERDICT_CANDIDATE
    assert derive_verdict(strong, confirming, family_size=20)[0].startswith(VERDICT_NO_EDGE)


def test_the_hypothesis_limit_is_strict_and_a_missing_p_value_never_passes() -> None:
    borderline, confirming = stats_for(244, 156), stats_for(255, 145)
    limit = 0.05 / 5
    at_limit = replace(borderline, p_value=limit)
    just_below = replace(borderline, p_value=limit * 0.999)
    assert (
        "not significant after correcting" in derive_verdict(at_limit, confirming, family_size=5)[0]
    )
    assert derive_verdict(just_below, confirming, family_size=5)[0] == VERDICT_CANDIDATE
    unknown = replace(borderline, p_value=None)
    assert "no p-value" in derive_verdict(unknown, confirming, family_size=2)[0]
    assert derive_verdict(unknown, confirming, family_size=1)[0] == VERDICT_CANDIDATE


def test_a_candidate_is_withdrawn_when_the_spread_filter_could_not_be_applied() -> None:
    borderline, confirming = stats_for(250, 150), stats_for(255, 145)
    verdict, _ = derive_verdict(borderline, confirming, spread_unfiltered=True)
    assert verdict == (
        f"{VERDICT_NO_EDGE} - the out-of-sample partition looked favourable but the data has no "
        "usable spread, so the live spread filter was not applied (see the warnings)"
    )
    assert derive_verdict(borderline, confirming, spread_unfiltered=False)[0] == VERDICT_CANDIDATE


def test_every_reason_to_withdraw_a_candidate_is_listed_in_order() -> None:
    borderline = stats_for(244, 156)
    contradicting = stats_for(200, 200)
    verdict, _ = derive_verdict(borderline, contradicting, family_size=5, spread_unfiltered=True)
    walk, family, spread = (
        verdict.index("walk-forward did not confirm it"),
        verdict.index("not significant after correcting for 5"),
        verdict.index("no usable spread"),
    )
    assert walk < family < spread and verdict.count("; ") == 2
    assert verdict.startswith(
        f"{VERDICT_NO_EDGE} - the out-of-sample partition looked favourable but "
    )


def test_verdicts_other_than_a_candidate_are_not_touched_by_the_guards() -> None:
    below, small = stats_for(150, 250), stats_for(30, 10)
    plain = derive_verdict(below, below)
    assert derive_verdict(below, below, family_size=5, spread_unfiltered=True) == plain
    assert derive_verdict(small, None, family_size=5, spread_unfiltered=True) == derive_verdict(
        small, None
    )


def test_warnings_name_the_spread_gap_the_parity_failure_and_the_evaluated_span() -> None:
    oos = stats_for(250, 150)
    parity = WindowParity(
        2000, 50, 50, 90, 8, 0, 1, 1, 1, 0.02, (), "note"
    )  # 2 differences, 1 material
    cfg = config()
    out = _warnings(
        ar1_series(30),
        12.0,
        10,
        oos,
        object(),
        True,
        cfg,
        spread_msg="the data carries no spread (every value is 0 or missing), so x",
        parity=parity,
    )
    assert "SPREAD: The data carries no spread (every value is 0 or missing), so x." in out
    assert (
        "LIVE-WINDOW PARITY: 1 of 100 sampled decisions would have published a different signal "
        "when decided from the last 2000 candles only" in " ".join(out)
    )
    assert any(w.startswith("Only 12 days of data") for w in out)
    quiet = _warnings(
        ar1_series(30),
        30.0,
        10,
        oos,
        object(),
        True,
        cfg,
        spread_msg=None,
        parity=replace(parity, material_differences=0),
    )
    assert not any(w.startswith(("SPREAD", "LIVE-WINDOW", "Only")) for w in quiet)
    # differences that would not have changed a published signal are shown in the report, not warned about
    assert replace(parity, material_differences=0).passed
    skipped = _warnings(
        ar1_series(30), 40.0, 10, oos, object(), True, cfg, spread_msg=None,
        parity=WindowParity(2000, 0, 0, 0, 0, 0, 0, 0, 0, None, (), "not measured: x"),
    )  # fmt: skip
    assert not any(w.startswith("LIVE-WINDOW") for w in skipped)
