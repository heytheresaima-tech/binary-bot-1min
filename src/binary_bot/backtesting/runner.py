"""Orchestrates a complete backtest and assembles the report."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from binary_bot.backtesting.analysis import (
    Evaluator,
    Selection,
    in_partition,
    make_partitions,
    partition_decay,
    run_walk_forward,
    score_calibration,
    segment_trades,
    select_on_development,
    settlement_sensitivity,
)
from binary_bot.backtesting.config import BacktestConfig
from binary_bot.backtesting.data import (
    BacktestDataError,
    apply_assumed_spread,
    infer_point,
    spread_note,
    summarize,
)
from binary_bot.backtesting.metrics import (
    ALPHA,
    VERDICT_BELOW,
    VERDICT_CANDIDATE,
    VERDICT_NO_EDGE,
    PerformanceStats,
)
from binary_bot.backtesting.parity import WindowParity, verify_window_parity
from binary_bot.backtesting.provenance import build_provenance, result_fingerprint
from binary_bot.backtesting.report import (
    PROXY_BANNER,
    REPORT_SCHEMA,
    BacktestReport,
    Diagnostics,
    PartitionReport,
    timestamp_now,
)
from binary_bot.backtesting.simulator import (
    BacktestSimulator,
    SimulationParams,
    verify_causality,
)
from binary_bot.backtesting.simulator import sample_indices as _sample_indices
from binary_bot.backtesting.surrogates import SurrogateResult, run_surrogates
from binary_bot.backtesting.types import DataSummary
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.exceptions import BinaryBotError
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import compute_market_features
from binary_bot.signal_engine.settlement import describe

Progress = Callable[[str, float], None]


class BacktestCancelledError(BinaryBotError):
    """The caller cancelled the run; no (partial) report is produced."""


def _assumptions(settings: AppSettings, cfg: BacktestConfig, floor: float) -> dict[str, str]:
    f = settings.filters
    a = dict(describe(settings.settlement))
    a.update(
        {
            "decision_timing": (
                "the decision is taken when candle i has just closed and uses only candles up to i; "
                "the outcome is read from candle i+1 afterwards (no look-ahead)"
            ),
            "latency": (
                f"decision latency simulated as a constant {cfg.simulated_latency_ms} ms; the server clock "
                "is treated as verified with zero offset, so the live timing gate is not exercised"
            ),
            "data_quality": (
                "layer 1 is evaluated per bar from candles up to i (gaps, jumps, history); the next minute "
                "is assumed to open on time"
            ),
            "thresholds": (
                f"configured publication thresholds {f.min_quality_single:.2f} (one strategy) / "
                f"{f.min_quality_multi:.2f} (two or more); simulated at floor {floor:.2f} and filtered after"
            ),
            "execution": "no broker, platform, latency, requote or payout-change effects are modelled",
            "spread_filter": (
                f"bars without a recorded spread are given {cfg.assumed_spread_points:g} points, an "
                "assumption, for the spread filter and for any spread charged at settlement"
                if cfg.assumed_spread_points is not None
                else "each bar's recorded spread; a bar without one counts as unknown and the spread "
                "filter lets it pass (the report warns when that applies)"
            ),
            "multiple_comparisons": (
                "none declared (a single hypothesis); every instrument or settings variant tried "
                "enlarges the family and should be counted with --family-size"
                if cfg.family_size == 1
                else f"{cfg.family_size} hypotheses declared; a CANDIDATE verdict needs "
                f"p < {ALPHA / cfg.family_size:.4f} (Bonferroni: {ALPHA:g} / {cfg.family_size})"
            ),
            "independence": (
                "signals on neighbouring minutes share information, so plain confidence intervals are "
                "optimistic; block-bootstrap intervals are shown next to them"
            ),
        }
    )
    return a


def derive_verdict(
    oos: PerformanceStats,
    wf_pooled: PerformanceStats | None,
    confidence: float = 0.95,
    *,
    family_size: int = 1,
    spread_unfiltered: bool = False,
) -> tuple[str, str]:
    """Headline verdict from the out-of-sample partition, vetoed by what contradicts or limits it.

    A CANDIDATE EDGE is only kept when the pooled walk-forward result does not contradict it, when it
    survives the correction for the number of hypotheses declared (``family_size``) and when the spread
    filter of the live application could actually be applied to the data (``spread_unfiltered`` False).
    """
    rate = "n/a" if oos.win_rate is None else f"{oos.win_rate:.1%}"
    interval = (
        ""
        if oos.ci_low is None or oos.ci_high is None
        else f" ({confidence:.0%} CI {oos.ci_low:.1%}-{oos.ci_high:.1%})"
    )
    detail = (
        f"Out-of-sample: {oos.decided} decided signals, win rate {rate}{interval} "
        f"against a break-even of {oos.break_even:.1%}."
    )
    if wf_pooled is not None and wf_pooled.decided:
        wf_rate = "n/a" if wf_pooled.win_rate is None else f"{wf_pooled.win_rate:.1%}"
        detail += (
            f" Walk-forward pooled (configured thresholds): {wf_pooled.decided} signals, "
            f"win rate {wf_rate}."
        )
    verdict = oos.verdict
    if verdict != VERDICT_CANDIDATE:
        return verdict, detail
    vetoes: list[str] = []
    if wf_pooled is None:
        detail += " Walk-forward was not available, so this result has not been cross-checked."
    elif not wf_pooled.sample_adequate:
        detail += " The walk-forward sample is too small to cross-check this result."
    elif wf_pooled.verdict in (VERDICT_NO_EDGE, VERDICT_BELOW):
        vetoes.append("walk-forward did not confirm it")
    if family_size > 1:
        limit = ALPHA / family_size
        if oos.p_value is None or oos.p_value >= limit:
            seen = "no p-value" if oos.p_value is None else f"p = {oos.p_value:.4f}"
            vetoes.append(
                f"it is not significant after correcting for {family_size} hypotheses tested "
                f"(needs p < {limit:.4f}, observed {seen})"
            )
    if spread_unfiltered:
        vetoes.append(
            "the data has no usable spread, so the live spread filter was not applied "
            "(see the warnings)"
        )
    if vetoes:
        verdict = (
            f"{VERDICT_NO_EDGE} - the out-of-sample partition looked favourable but "
            + "; ".join(vetoes)
        )
    return verdict, detail


def run_backtest(
    m1: CandleArrays,
    settings: AppSettings,
    cfg: BacktestConfig,
    *,
    data: DataSummary | None = None,
    progress: Progress | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> BacktestReport:
    def say(stage: str, fraction: float) -> None:
        if progress is not None:
            progress(stage, fraction)

    if cfg.max_bars is not None and len(m1) > cfg.max_bars:
        m1 = m1.tail(cfg.max_bars)
    as_read = m1  # exactly the candles of the file, for the fingerprints and the spread coverage
    m1, spread_filled = apply_assumed_spread(m1, cfg.assumed_spread_points)
    point = cfg.point or infer_point(m1)
    floor = min(
        min(cfg.threshold_grid),
        settings.filters.min_quality_single,
        settings.filters.min_quality_multi,
    )
    sim = BacktestSimulator(
        settings,
        SimulationParams(point, cfg.simulated_latency_ms, floor, cfg.symbol),
    )
    if len(m1) < sim.first_decision_index + 200:
        raise BacktestDataError(
            f"{len(m1)} bars are not enough: at least {sim.first_decision_index + 200} are required "
            f"({sim.first_decision_index} for warm-up plus a minimum evaluation window)"
        )
    data_summary = data or summarize(as_read, source="in-memory", point=point)
    evaluated = summarize(as_read, source=data_summary.source, point=point)
    spread_msg = spread_note(evaluated, cfg.assumed_spread_points)
    spread_unfiltered = spread_msg is not None and cfg.assumed_spread_points is None
    ev = Evaluator(settings, cfg)

    say("features", 0.02)
    mf = compute_market_features(m1, settings.features)
    result = sim.run(
        m1,
        features=mf,
        progress=lambda done, total: say("simulation", 0.05 + 0.6 * (done / max(1, total))),
        cancelled=cancelled,
    )
    if cancelled is not None and cancelled():
        raise BacktestCancelledError("backtest cancelled during the simulation")
    trades = list(result.trades)
    first, last = result.summary.first_index, result.summary.last_index

    say("analysis", 0.70)
    parts = make_partitions(first, last, cfg.split)
    configured = ev.configured(trades)
    overall = ev.stats(configured)
    part_reports: list[PartitionReport] = []
    part_trades = {}
    for name, part in parts.items():
        subset = in_partition(configured, part)
        part_trades[name] = subset
        part_reports.append(
            PartitionReport(
                name,
                part.start,
                part.stop - 1,
                part.size,
                int(m1.time[part.start]) if part.size else None,
                int(m1.time[min(part.stop - 1, len(m1) - 1)]) if part.size else None,
                ev.stats(subset, seed_offset=len(part_reports)),
            )
        )
    stats_by_name = {p.name: p.stats for p in part_reports}

    selection: Selection = select_on_development(
        in_partition(trades, parts["train"]), in_partition(trades, parts["validation"]), ev
    )
    oos_selected = None
    if selection.threshold is not None:
        oos_selected = ev.stats(
            ev.at_threshold(in_partition(trades, parts["oos"]), selection.threshold), seed_offset=7
        )

    walk = (
        run_walk_forward(trades, first, last, ev, cfg.walk_forward)
        if cfg.walk_forward.enabled
        else None
    )

    development = part_trades["train"] + part_trades["validation"]
    segments = segment_trades(development, part_trades["oos"], ev)
    nominal = sum(
        1 for s in segments if s.development.p_value is not None and s.development.p_value < 0.05
    )
    surviving = sum(1 for s in segments if s.survives_correction)
    diagnostics = Diagnostics(
        decay=partition_decay(
            stats_by_name["train"], stats_by_name["validation"], stats_by_name["oos"]
        ),
        calibration_all=score_calibration(configured, cfg.confidence),
        calibration_oos=score_calibration(part_trades["oos"], cfg.confidence),
        segments_tested=len(segments),
        segments_nominally_significant=nominal,
        segments_surviving_correction=surviving,
        expected_false_positives=round(0.05 * len(segments), 2),
        notes=(
            "segments are exploratory hypotheses: they were not used to configure anything",
            "performance of the best segment is biased upwards by the act of looking for it",
        ),
    )
    say("sensitivity", 0.85)
    sensitivity = settlement_sensitivity(
        configured,
        m1,
        point,
        ev,
        spread_available=evaluated.bars_with_spread > 0 or spread_filled > 0,
    )

    causality = verify_causality(
        sim, m1, mf, _sample_indices(first, last, cfg.causality_checks, cfg.seed)
    )
    say("parity", 0.88)
    parity = verify_window_parity(
        sim,
        m1,
        mf,
        [t.index for t in trades],
        first=first,
        last=last,
        window=settings.market.history_bars,
        per_group=cfg.parity_checks,
        seed=cfg.seed,
    )

    surrogates: SurrogateResult | None = None
    if cfg.surrogates > 0:
        say("surrogates", 0.9)
        surrogates = run_surrogates(
            m1,
            sim,
            ev,
            runs=cfg.surrogates,
            block=cfg.surrogate_block,
            seed=cfg.seed,
            point=point,
            real_win_rate=overall.win_rate,
            real_decided=overall.decided,
            cancelled=cancelled,
        )

    if cancelled is not None and cancelled():
        raise BacktestCancelledError("backtest cancelled before completion")
    oos_stats = stats_by_name["oos"]
    verdict, detail = derive_verdict(
        oos_stats,
        walk.pooled_fixed if walk is not None else None,
        cfg.confidence,
        family_size=cfg.family_size,
        spread_unfiltered=spread_unfiltered,
    )
    warnings = _warnings(
        m1,
        evaluated.span_days,
        result.summary.signals,
        oos_stats,
        walk,
        causality.passed,
        cfg,
        spread_msg=spread_msg,
        parity=parity,
    )
    say("done", 1.0)
    provenance = build_provenance(
        data=data_summary,
        evaluated=as_read,
        spread_filled_bars=spread_filled,
        settings=settings,
        cfg=cfg,
    )
    report = BacktestReport(
        schema=REPORT_SCHEMA,
        label=cfg.label,
        symbol=cfg.symbol,
        generated_at_utc=timestamp_now(),
        banner=PROXY_BANNER,
        data=data_summary,
        assumptions=_assumptions(settings, cfg, floor),
        config=cfg.model_dump(mode="json"),
        simulation=result.summary,
        overall=overall,
        partitions=tuple(part_reports),
        selection=selection,
        oos_selected=oos_selected,
        walk_forward=walk,
        segments=tuple(segments),
        diagnostics=diagnostics,
        sensitivity=tuple(sensitivity),
        surrogates=surrogates,
        causality=causality,
        parity=parity,
        verdict=verdict,
        verdict_detail=detail,
        warnings=tuple(warnings),
        provenance=provenance,
    )
    fingerprint = result_fingerprint(report.to_dict(), provenance)
    return replace(report, provenance=replace(provenance, result_sha256=fingerprint))


def _warnings(
    m1: CandleArrays,
    span_days: float,
    signals: int,
    oos: PerformanceStats,
    walk: object,
    causality_ok: bool,
    cfg: BacktestConfig,
    *,
    spread_msg: str | None,
    parity: WindowParity,
) -> list[str]:
    out = ["Proxy settlement: results do not describe any broker's real outcomes."]
    if not causality_ok:
        out.append(
            "CAUSALITY SPOT-CHECK FAILED: decisions differed on truncated data. Do not trust this run."
        )
    if spread_msg is not None:
        out.append(f"SPREAD: {spread_msg[0].upper()}{spread_msg[1:]}.")
    if parity.checked > 0 and not parity.passed:
        out.append(
            f"LIVE-WINDOW PARITY: {parity.material_differences} of {parity.checked} sampled decisions "
            f"would have published a different signal when decided from the last {parity.window_bars} "
            "candles only, as the application does. This backtest then describes a slightly different "
            "engine than the one that runs live (see the parity section)."
        )
    if span_days < 30:
        out.append(
            f"Only {span_days:.0f} days of data: market regimes are not represented; treat as a smoke test."
        )
    if not oos.sample_adequate:
        out.append(
            f"Out-of-sample sample is small ({oos.decided} decided signals; {cfg.min_trades_conclusive} needed "
            "for a conclusion). Small samples are not conclusive."
        )
    if signals == 0:
        out.append("The engine published no signals over this data (NO SIGNAL is a valid result).")
    if walk is None and cfg.walk_forward.enabled:
        out.append(
            f"Walk-forward skipped: needs more than {cfg.walk_forward.train_bars + cfg.walk_forward.test_bars} decision bars."
        )
    if len(m1) < 20_000:
        out.append("Fewer than 20,000 bars: estimates of regime-specific behaviour are unreliable.")
    return out
