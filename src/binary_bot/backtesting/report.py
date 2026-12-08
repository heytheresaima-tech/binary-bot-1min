"""Backtest report model, JSON export and a plain-text/Markdown rendering."""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np

from binary_bot.backtesting.analysis import (
    Calibration,
    PartitionDecay,
    SegmentRow,
    Selection,
    SensitivityRow,
    WalkForwardResult,
)
from binary_bot.backtesting.metrics import PerformanceStats
from binary_bot.backtesting.parity import WindowParity
from binary_bot.backtesting.provenance import Provenance
from binary_bot.backtesting.simulator import CausalityCheck
from binary_bot.backtesting.surrogates import SurrogateResult
from binary_bot.backtesting.types import DataSummary, SimulationSummary

REPORT_SCHEMA = 2  # 2: provenance, live-window parity, spread coverage
PROXY_BANNER = (
    "PROXY BACKTEST - MT5 candle data with explicit, adjustable settlement assumptions. "
    "It does NOT reproduce any broker's or platform's real results and proves nothing about live profit."
)


@dataclass(frozen=True, slots=True)
class PartitionReport:
    name: str
    first_index: int
    last_index: int
    bars: int
    start_server_time: int | None
    end_server_time: int | None
    stats: PerformanceStats


@dataclass(frozen=True, slots=True)
class Diagnostics:
    decay: PartitionDecay
    calibration_all: Calibration
    calibration_oos: Calibration
    segments_tested: int
    segments_nominally_significant: int
    segments_surviving_correction: int
    expected_false_positives: float
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BacktestReport:
    schema: int
    label: str
    symbol: str
    generated_at_utc: str
    banner: str
    data: DataSummary
    assumptions: Mapping[str, str]
    config: Mapping[str, Any]
    simulation: SimulationSummary
    overall: PerformanceStats
    partitions: tuple[PartitionReport, ...]
    selection: Selection
    oos_selected: PerformanceStats | None
    walk_forward: WalkForwardResult | None
    segments: tuple[SegmentRow, ...]
    diagnostics: Diagnostics
    sensitivity: tuple[SensitivityRow, ...]
    surrogates: SurrogateResult | None
    causality: CausalityCheck
    parity: WindowParity
    verdict: str
    verdict_detail: str
    warnings: tuple[str, ...]
    provenance: Provenance

    def partition(self, name: str) -> PartitionReport:
        return next(p for p in self.partitions if p.name == name)

    def to_dict(self) -> dict[str, Any]:
        out = jsonable(self)
        if not isinstance(out, dict):  # pragma: no cover - a dataclass always maps to a dict
            raise TypeError("report did not serialise to an object")
        return out

    def save_json(self, path: str | Path) -> None:
        file = Path(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(self.to_dict(), indent=2, allow_nan=False), encoding="utf-8")


def jsonable(value: object) -> object:
    """Plain JSON types: dataclasses/mappings/sequences recursed, enums to values, NaN/inf to null."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, np.generic):
        return jsonable(value.item())
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str | int | bool) or value is None:
        return value
    if isinstance(value, Sequence):
        return [jsonable(v) for v in value]
    return str(value)


# --------------------------------------------------------------------------- rendering


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def _num(x: float | None, nd: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{nd}f}"


def stats_row(label: str, s: PerformanceStats) -> str:
    ci = "n/a" if s.ci_low is None or s.ci_high is None else f"{s.ci_low:.1%}-{s.ci_high:.1%}"
    boot = (
        "n/a"
        if s.boot_low is None or s.boot_high is None
        else f"{s.boot_low:.1%}-{s.boot_high:.1%}"
    )
    return (
        f"| {label} | {s.n_signals} | {s.wins}/{s.losses}/{s.ties} | {_pct(s.win_rate)} | {ci} | {boot} | "
        f"{_num(s.p_value, 4)} | {_num(s.expectancy)} | {s.verdict} |"
    )


STATS_HEADER = (
    "| Group | Signals | W/L/T | Win rate | Wilson CI | Block-bootstrap CI | p vs break-even | Expectancy/stake | Verdict |\n"
    "|---|---:|---:|---:|---|---|---:|---:|---|"
)


def render_markdown(report: BacktestReport) -> str:
    r = report
    lines: list[str] = [
        f"# Backtest report - {r.symbol}" + (f" - {r.label}" if r.label else ""),
        "",
    ]
    lines += [f"> **{r.banner}**", ""]
    lines += [
        f"Generated {r.generated_at_utc}. Break-even win rate (assumed payout): {r.overall.break_even:.1%}.",
        "",
    ]
    lines += ["## Verdict", "", f"**{r.verdict}**", "", r.verdict_detail, ""]
    if r.warnings:
        lines += ["### Warnings", ""] + [f"- {w}" for w in r.warnings] + [""]
    d = r.data
    lines += [
        "## Data",
        "",
        f"- {d.bars} closed M1 bars from `{d.source}` spanning {d.span_days} days "
        f"(server-time epochs {d.first_server_time} - {d.last_server_time})",
        f"- removed: {d.rows_removed_invalid} invalid, {d.rows_removed_duplicate} duplicate, "
        f"{d.rows_reordered} out-of-order; gaps over threshold: {d.gaps_over_threshold} "
        f"(longest {d.longest_gap_minutes} min); point size {d.point:g}",
        f"- spread recorded on {d.bars_with_spread} of {d.bars} bars"
        + (
            f"; an assumed {r.config['assumed_spread_points']:g} points stands in for the other "
            f"{r.provenance.spread_filled_bars}"
            if r.provenance.spread_filled_bars
            else ""
        ),
        "",
        "## Assumptions",
        "",
    ]
    lines += [f"- **{k}**: {v}" for k, v in r.assumptions.items()]
    lines += [
        "",
        "## Results (configured publication thresholds)",
        "",
        STATS_HEADER,
        stats_row("All data", r.overall),
    ]
    for p in r.partitions:
        lines.append(stats_row(f"{p.name} ({p.bars} bars)", p.stats))
    if r.oos_selected is not None:
        lines.append(stats_row(f"OOS @ selected threshold {r.selection.threshold}", r.oos_selected))
    lines += [
        "",
        "## Threshold selection (train + validation only)",
        "",
        f"- rule: {r.selection.rule}",
        f"- outcome: {r.selection.reason}",
        "",
    ]
    lines += [
        "| Threshold | Train signals | Train win rate | Validation signals | Validation win rate |",
        "|---:|---:|---:|---:|---:|",
    ]
    for row in r.selection.sweep:
        lines.append(
            f"| {row.threshold:.2f} | {row.train.decided} | {_pct(row.train.win_rate)} | "
            f"{row.validation.decided} | {_pct(row.validation.win_rate)} |"
        )
    if r.walk_forward is not None:
        wf = r.walk_forward
        lines += [
            "",
            "## Walk-forward",
            "",
            wf.note,
            "",
            STATS_HEADER,
            stats_row("pooled, configured thresholds", wf.pooled_fixed),
            stats_row("pooled, selected thresholds", wf.pooled_selected),
            "",
        ]
        lines.append(
            f"Folds with at least 5 trades whose win rate beat break-even (configured thresholds): "
            f"{wf.folds_fixed_above_break_even} of {wf.folds_fixed_with_trades}."
        )
        lines += [
            "",
            "| Fold | Test bars | Selected threshold | Signals (configured) | Win rate (configured) |",
            "|---:|---|---:|---:|---:|",
        ]
        for f in wf.folds:
            thr = "abstain" if f.selected_threshold is None else f"{f.selected_threshold:.2f}"
            lines.append(
                f"| {f.k} | {f.test[0]}-{f.test[1]} | {thr} | {f.test_fixed.decided} | {_pct(f.test_fixed.win_rate)} |"
            )
    dg = r.diagnostics
    lines += ["", "## Overfitting diagnostics", "", f"- {dg.decay.note}"]
    lines += [
        f"- score vs outcome (all): {dg.calibration_all.note}",
        f"- score vs outcome (out-of-sample): {dg.calibration_oos.note}",
    ]
    lines += [
        f"- segments tested: {dg.segments_tested}; nominally significant: {dg.segments_nominally_significant}; "
        f"surviving Holm correction: {dg.segments_surviving_correction}; "
        f"false positives expected by chance: {dg.expected_false_positives:.1f}"
    ]
    lines += [f"- {n}" for n in dg.notes]
    if r.surrogates is not None:
        lines += [
            "",
            "## Structure-destroyed control (block-resampled prices)",
            "",
            f"- {r.surrogates.note}",
            f"- runs: {r.surrogates.runs}",
        ]
    lines += ["", "## Settlement sensitivity (same signals, harsher assumptions)", "", STATS_HEADER]
    lines += [stats_row(s.scenario, s.stats) for s in r.sensitivity]
    lines += ["", "## Segments (exploratory; development data with out-of-sample comparison)", ""]
    lines += [
        "| Dimension | Segment | Dev signals | Dev win rate | Holm p | Survives | OOS signals | OOS win rate | Persists OOS |",
        "|---|---|---:|---:|---:|---|---:|---:|---|",
    ]
    for s in r.segments:
        persists = "n/a" if s.persists_oos is None else ("yes" if s.persists_oos else "no")
        lines.append(
            f"| {s.dimension} | {s.key} | {s.development.decided} | {_pct(s.development.win_rate)} | "
            f"{_num(s.p_adjusted, 3)} | {'yes' if s.survives_correction else 'no'} | {s.oos.decided} | "
            f"{_pct(s.oos.win_rate)} | {persists} |"
        )
    sm = r.simulation
    lines += [
        "",
        "## Simulation",
        "",
        f"- bars evaluated: {sm.bars_evaluated}; skipped by the data-quality gate: {sm.bars_skipped_data_quality}",
        f"- bars with at least one strategy candidate: {sm.bars_with_candidates}; candidates: {sm.candidates}; signals at the simulation floor: {sm.signals}",
        f"- candidates by strategy: {dict(sm.candidates_by_strategy)}",
        f"- rejections by first failing layer: {dict(sm.rejected_by_layer)}",
        f"- strategy errors: {sm.strategy_errors}",
        f"- causality spot-check: {r.causality.checked - r.causality.mismatches}/{r.causality.checked} decisions identical on truncated data",
        "",
        "## Live-window parity (does the application decide like this backtest?)",
        "",
        r.parity.note,
    ]
    lines += [f"- {e}" for e in r.parity.examples]
    lines += ["", *_provenance_lines(r.provenance), ""]
    return "\n".join(lines)


def _provenance_lines(p: Provenance) -> list[str]:
    span = (
        ""
        if p.evaluated_first_server_time is None or p.evaluated_last_server_time is None
        else f" ({p.evaluated_first_server_time} - {p.evaluated_last_server_time})"
    )
    lines = [
        "## Provenance",
        "",
        f"- software {p.software_version}; Python {p.python_version}; NumPy {p.numpy_version}; "
        f"SciPy {p.scipy_version}",
        f"- data source `{p.source}`"
        + (f": SHA-256 `{p.source_sha256}` ({p.source_bytes} bytes)" if p.source_sha256 else ""),
        f"- evaluated: {p.evaluated_bars} bars{span}; candles SHA-256 `{p.candles_sha256}`",
        f"- settings SHA-256 `{p.settings_sha256}`; configuration SHA-256 `{p.config_sha256}`",
        f"- **result fingerprint `{p.result_sha256}`**: the same data, settings, configuration and "
        "seed give the same fingerprint (numbers are compared to nine significant digits). A "
        "different fingerprint on another machine can come from different library versions "
        "(recorded above).",
    ]
    return lines


def timestamp_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
