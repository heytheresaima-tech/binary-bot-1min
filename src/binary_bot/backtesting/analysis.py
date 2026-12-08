"""Out-of-sample analysis of simulated trades: partitions, selection, walk-forward, segmentation and
overfitting diagnostics.

Discipline enforced by construction:
  * the signal engine has no parameters fitted to data, so the only tunable knob is the publication
    threshold on the quality score; it is chosen from *train and validation* trades only
    (`select_on_development` never receives out-of-sample trades);
  * the out-of-sample partition is evaluated once, for the configured thresholds and for the selected
    one - the sweep table deliberately shows no out-of-sample column to avoid human cherry-picking;
  * segment hypotheses are generated on development data, corrected for multiple testing (Holm) and
    only then compared with the out-of-sample partition.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from scipy import stats as sp_stats

from binary_bot.backtesting.config import BacktestConfig, SplitConfig, WalkForwardConfig
from binary_bot.backtesting.metrics import (
    ALPHA,
    PerformanceStats,
    compute_stats,
    holm_adjust,
    wilson_interval,
)
from binary_bot.backtesting.types import SimulatedTrade
from binary_bot.configuration.settings import AppSettings, SettlementSettings
from binary_bot.core.enums import OutcomeResult
from binary_bot.market.candles import CandleArrays
from binary_bot.signal_engine.settlement import break_even_win_rate, pnl_units, settle

# --------------------------------------------------------------------------- partitions


@dataclass(frozen=True, slots=True)
class Partition:
    name: str
    start: int  # first decision-bar index (inclusive)
    stop: int  # last decision-bar index + 1

    @property
    def size(self) -> int:
        return max(0, self.stop - self.start)

    def contains(self, index: int) -> bool:
        return self.start <= index < self.stop


def make_partitions(first: int, last: int, cfg: SplitConfig) -> dict[str, Partition]:
    """Chronological train / validation / oos over decision indices [first, last] with embargoes."""
    total = last - first + 1
    if total <= 0:
        return {n: Partition(n, first, first) for n in ("train", "validation", "oos")}
    n_train = int(total * cfg.train_fraction)
    n_val = int(total * cfg.validation_fraction)
    e = cfg.embargo_bars
    train = Partition("train", first, first + n_train)
    val = Partition("validation", train.stop + e, train.stop + e + n_val)
    oos = Partition("oos", val.stop + e, last + 1)
    return {"train": train, "validation": val, "oos": oos}


@dataclass(frozen=True, slots=True)
class Fold:
    k: int
    train: Partition
    test: Partition


def walk_forward_folds(first: int, last: int, cfg: WalkForwardConfig) -> list[Fold]:
    step = cfg.step_bars or cfg.test_bars
    folds: list[Fold] = []
    start = first
    k = 0
    while True:
        train_start = first if cfg.anchored else start
        train_stop = start + cfg.train_bars
        test_start = train_stop + cfg.embargo_bars
        test_stop = test_start + cfg.test_bars
        if test_stop > last + 1:
            break
        folds.append(
            Fold(
                k,
                Partition("train", train_start, train_stop),
                Partition("test", test_start, test_stop),
            )
        )
        start += step
        k += 1
    return folds


def in_partition(trades: Sequence[SimulatedTrade], part: Partition) -> list[SimulatedTrade]:
    return [t for t in trades if part.contains(t.index)]


# --------------------------------------------------------------------------- evaluator


class Evaluator:
    """Turns lists of simulated trades into statistics under one fixed set of assumptions."""

    def __init__(self, settings: AppSettings, cfg: BacktestConfig) -> None:
        self.settings = settings
        self.cfg = cfg
        self.settlement: SettlementSettings = settings.settlement
        self.break_even = break_even_win_rate(self.settlement)

    def configured(self, trades: Sequence[SimulatedTrade]) -> list[SimulatedTrade]:
        f = self.settings.filters
        return [
            t
            for t in trades
            if t.quality >= (f.min_quality_multi if t.n_strategies >= 2 else f.min_quality_single)
        ]

    @staticmethod
    def at_threshold(trades: Sequence[SimulatedTrade], threshold: float) -> list[SimulatedTrade]:
        return [t for t in trades if t.quality >= threshold]

    def stats(
        self, trades: Sequence[SimulatedTrade], *, bootstrap: bool = True, seed_offset: int = 0
    ) -> PerformanceStats:
        ordered = sorted(trades, key=lambda t: t.index)
        return compute_stats(
            [t.outcome for t in ordered],
            [pnl_units(t.outcome, self.settlement) for t in ordered],
            [t.quality for t in ordered],
            break_even=self.break_even,
            payout=self.settlement.payout_ratio,
            confidence=self.cfg.confidence,
            min_trades=self.cfg.min_trades_conclusive,
            seed=self.cfg.seed + seed_offset,
            bootstrap=bootstrap,
        )


# --------------------------------------------------------------------------- selection


@dataclass(frozen=True, slots=True)
class SweepRow:
    threshold: float
    train: PerformanceStats
    validation: PerformanceStats  # NOTE: no out-of-sample column on purpose


@dataclass(frozen=True, slots=True)
class Selection:
    threshold: float | None
    rule: str
    reason: str
    sweep: tuple[SweepRow, ...]


def select_on_development(
    train: Sequence[SimulatedTrade],
    validation: Sequence[SimulatedTrade],
    ev: Evaluator,
) -> Selection:
    """Pick the publication threshold using ONLY train and validation trades.

    Rule (maximin): among thresholds with enough decided trades in both partitions, take the one whose
    *worse* partition win rate is highest, and only if that worse rate exceeds break-even. Otherwise
    abstain: no threshold earned the right to be traded.
    """
    rule = (
        "maximise min(train, validation) win rate (ties go to the lowest threshold, i.e. the largest "
        f"sample); require > break-even and at least {ev.cfg.min_trades_selection} decided trades in "
        "each partition; otherwise abstain"
    )
    rows: list[SweepRow] = []
    best: tuple[float, float] | None = None  # (score, threshold)
    for q in ev.cfg.threshold_grid:
        tr = ev.stats(ev.at_threshold(train, q), bootstrap=False)
        va = ev.stats(ev.at_threshold(validation, q), bootstrap=False)
        rows.append(SweepRow(q, tr, va))
        enough = (
            tr.decided >= ev.cfg.min_trades_selection and va.decided >= ev.cfg.min_trades_selection
        )
        if not enough or tr.win_rate is None or va.win_rate is None:
            continue
        score = min(tr.win_rate, va.win_rate)
        if best is None or score > best[0]:
            best = (score, q)
    if best is None:
        return Selection(
            None, rule, "no threshold had enough trades in both partitions", tuple(rows)
        )
    if best[0] <= ev.break_even:
        return Selection(
            None,
            rule,
            f"best worse-partition win rate {best[0]:.1%} does not exceed break-even "
            f"{ev.break_even:.1%}: abstain",
            tuple(rows),
        )
    return Selection(
        best[1],
        rule,
        f"threshold {best[1]:.2f}: worse-partition win rate {best[0]:.1%}",
        tuple(rows),
    )


# --------------------------------------------------------------------------- walk-forward


@dataclass(frozen=True, slots=True)
class FoldResult:
    k: int
    train: tuple[int, int]
    test: tuple[int, int]
    selected_threshold: float | None
    selection_reason: str
    test_fixed: PerformanceStats  # configured thresholds, no selection
    test_selected: PerformanceStats | None  # threshold chosen on this fold's training window


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    folds: tuple[FoldResult, ...]
    pooled_fixed: PerformanceStats
    pooled_selected: PerformanceStats
    folds_total: int
    folds_abstained: int
    folds_fixed_above_break_even: int
    folds_fixed_with_trades: int
    note: str


def run_walk_forward(
    trades: Sequence[SimulatedTrade], first: int, last: int, ev: Evaluator, cfg: WalkForwardConfig
) -> WalkForwardResult | None:
    folds = walk_forward_folds(first, last, cfg)
    if not folds:
        return None
    results: list[FoldResult] = []
    pooled_fixed: list[SimulatedTrade] = []
    pooled_selected: list[SimulatedTrade] = []
    fixed_above = fixed_with = abstained = 0
    for fold in folds:
        train_trades = in_partition(trades, fold.train)
        test_trades = in_partition(trades, fold.test)
        # the walk-forward train window is split in two so the same maximin rule applies
        mid = fold.train.start + int(fold.train.size * 0.6)
        sel = select_on_development(
            [t for t in train_trades if t.index < mid],
            [t for t in train_trades if t.index >= mid + cfg.embargo_bars],
            ev,
        )
        fixed = ev.configured(test_trades)
        pooled_fixed.extend(fixed)
        fixed_stats = ev.stats(fixed, bootstrap=False, seed_offset=fold.k)
        if fixed_stats.decided >= 5:
            fixed_with += 1
            if fixed_stats.win_rate is not None and fixed_stats.win_rate > ev.break_even:
                fixed_above += 1
        chosen_stats: PerformanceStats | None = None
        if sel.threshold is None:
            abstained += 1
        else:
            chosen = ev.at_threshold(test_trades, sel.threshold)
            pooled_selected.extend(chosen)
            chosen_stats = ev.stats(chosen, bootstrap=False, seed_offset=fold.k)
        results.append(
            FoldResult(
                fold.k,
                (fold.train.start, fold.train.stop),
                (fold.test.start, fold.test.stop),
                sel.threshold,
                sel.reason,
                fixed_stats,
                chosen_stats,
            )
        )
    note = (
        f"{len(folds)} fold(s); the threshold was re-selected on each training window only. "
        f"{abstained} fold(s) abstained because no threshold beat break-even in training."
    )
    return WalkForwardResult(
        tuple(results),
        ev.stats(pooled_fixed, seed_offset=101),
        ev.stats(pooled_selected, seed_offset=102),
        len(folds),
        abstained,
        fixed_above,
        fixed_with,
        note,
    )


# --------------------------------------------------------------------------- segmentation

Dimension = Callable[[SimulatedTrade], Sequence[str]]


def _quality_bucket(t: SimulatedTrade) -> str:
    low = math.floor(t.quality * 20) / 20
    return f"{low:.2f}-{low + 0.05:.2f}"


DIMENSIONS: dict[str, Dimension] = {
    "strategy": lambda t: [s.value for s in t.strategies],
    "setup": lambda t: list(t.setups),
    "direction": lambda t: [t.direction.value],
    "trend_regime": lambda t: [t.trend],
    "volatility": lambda t: [t.volatility],
    "agreement": lambda t: ["1 strategy" if t.n_strategies == 1 else "2+ strategies"],
    "server_hour": lambda t: [
        f"{(t.hour_server // 4) * 4:02d}-{(t.hour_server // 4) * 4 + 3:02d}h"
    ],
    "quality": lambda t: [_quality_bucket(t)],
}


@dataclass(frozen=True, slots=True)
class SegmentRow:
    dimension: str
    key: str
    development: PerformanceStats
    oos: PerformanceStats
    p_adjusted: float | None
    survives_correction: bool
    persists_oos: bool | None  # None: too few out-of-sample trades to say


def segment_trades(
    development: Sequence[SimulatedTrade], oos: Sequence[SimulatedTrade], ev: Evaluator
) -> list[SegmentRow]:
    pending: list[tuple[str, str, PerformanceStats, PerformanceStats]] = []
    for dim, fn in DIMENSIONS.items():
        keys = sorted({k for t in development for k in fn(t)})
        for key in keys:
            dev_t = [t for t in development if key in fn(t)]
            oos_t = [t for t in oos if key in fn(t)]
            dev_s = ev.stats(dev_t, bootstrap=False)
            if dev_s.decided < ev.cfg.min_segment_trades:
                continue
            pending.append((dim, key, dev_s, ev.stats(oos_t, bootstrap=False)))
    p_raw = [s.p_value if s.p_value is not None else 1.0 for _, _, s, _ in pending]
    adjusted = holm_adjust(p_raw)
    rows: list[SegmentRow] = []
    for (dim, key, dev_s, oos_s), p_adj in zip(pending, adjusted, strict=True):
        survives = p_adj < ALPHA and dev_s.win_rate is not None and dev_s.win_rate > ev.break_even
        persists: bool | None = None
        if oos_s.decided >= ev.cfg.min_segment_trades and oos_s.win_rate is not None:
            persists = oos_s.win_rate > ev.break_even
        rows.append(SegmentRow(dim, key, dev_s, oos_s, p_adj, survives, persists))
    return rows


# --------------------------------------------------------------------------- diagnostics


@dataclass(frozen=True, slots=True)
class CalibrationBucket:
    low: float
    high: float
    n: int
    win_rate: float | None
    ci_low: float | None
    ci_high: float | None


@dataclass(frozen=True, slots=True)
class Calibration:
    n: int
    buckets: tuple[CalibrationBucket, ...]
    spearman_rho: float | None
    p_value: float | None
    informative: bool
    note: str


def score_calibration(
    trades: Sequence[SimulatedTrade], confidence: float = 0.95, bins: int = 4
) -> Calibration:
    """Does a higher Signal Quality Score actually go with winning more often? (Often: no.)"""
    decided = [t for t in trades if t.outcome in (OutcomeResult.WIN, OutcomeResult.LOSS)]
    n = len(decided)
    if n < 20:
        return Calibration(
            n, (), None, None, False, f"only {n} decided trades; calibration not assessable"
        )
    scores = np.array([t.quality for t in decided])
    wins = np.array([1.0 if t.outcome is OutcomeResult.WIN else 0.0 for t in decided])
    edges = np.quantile(scores, np.linspace(0.0, 1.0, bins + 1))
    buckets: list[CalibrationBucket] = []
    for b in range(bins):
        lo, hi = float(edges[b]), float(edges[b + 1])
        mask = (scores >= lo) & ((scores <= hi) if b == bins - 1 else (scores < hi))
        k, m = int(wins[mask].sum()), int(mask.sum())
        ci = wilson_interval(k, m, confidence) if m else (None, None)
        buckets.append(CalibrationBucket(lo, hi, m, k / m if m else None, ci[0], ci[1]))
    rho: float | None = None
    p: float | None = None
    if len(set(scores.tolist())) > 1 and 0 < wins.sum() < n:
        res = sp_stats.spearmanr(scores, wins)
        rho, p = float(res.statistic), float(res.pvalue)
    informative = rho is not None and p is not None and rho > 0 and p < ALPHA
    if rho is None:
        note = "score/outcome correlation undefined"
    elif informative:
        note = f"higher scores won more often (rho={rho:+.3f}, p={p:.3g}); still not a probability"
    else:
        note = f"no reliable relation between score and outcome (rho={rho:+.3f}, p={p:.3g})"
    return Calibration(n, tuple(buckets), rho, p, informative, note)


@dataclass(frozen=True, slots=True)
class PartitionDecay:
    train_win_rate: float | None
    validation_win_rate: float | None
    oos_win_rate: float | None
    oos_minus_train: float | None
    p_train_exceeds_oos: float | None
    degraded: bool
    note: str


def partition_decay(
    train: PerformanceStats, val: PerformanceStats, oos: PerformanceStats
) -> PartitionDecay:
    if train.win_rate is None or oos.win_rate is None or train.decided < 10 or oos.decided < 10:
        return PartitionDecay(
            train.win_rate, val.win_rate, oos.win_rate, None, None, False,
            "too few trades in a partition to compare training and out-of-sample results",
        )  # fmt: skip
    n1, n2 = train.decided, oos.decided
    pooled = (train.wins + oos.wins) / (n1 + n2)
    se = math.sqrt(max(pooled * (1 - pooled) * (1 / n1 + 1 / n2), 1e-12))
    z = (train.win_rate - oos.win_rate) / se
    p = float(1.0 - sp_stats.norm.cdf(z))
    delta = oos.win_rate - train.win_rate
    degraded = p < 0.10
    note = f"out-of-sample win rate is {delta:+.1%} versus training (one-sided p={p:.3g}); " + (
        "this decay is the typical signature of overfitting" if degraded else "no significant decay"
    )
    return PartitionDecay(train.win_rate, val.win_rate, oos.win_rate, delta, p, degraded, note)


# --------------------------------------------------------------------------- settlement sensitivity


@dataclass(frozen=True, slots=True)
class SensitivityRow:
    scenario: str
    stats: PerformanceStats


NO_SPREAD_LABEL = (
    "bar spread charged against the trader (not measurable: the data has no spread, "
    "so this row repeats the first)"
)


def settlement_sensitivity(
    trades: Sequence[SimulatedTrade],
    m1: CandleArrays,
    point: float,
    ev: Evaluator,
    *,
    spread_available: bool = True,
) -> list[SensitivityRow]:
    """Re-settle the same signals under harsher assumptions to show how fragile a result is."""
    base = ev.settlement
    scenarios: list[tuple[str, SettlementSettings]] = [
        ("as configured", base),
        (
            "bar spread charged against the trader" if spread_available else NO_SPREAD_LABEL,
            base.model_copy(update={"spread_mode": "bar_spread"}),
        ),
        ("entry slippage 5 points", base.model_copy(update={"entry_slippage_points": 5.0})),
        ("ties counted as losses", base.model_copy(update={"tie_rule": "loss"})),
        ("tie band +-2 points", base.model_copy(update={"tie_tolerance_points": 2.0})),
    ]
    out: list[SensitivityRow] = []
    for name, cfg in scenarios:
        outcomes: list[OutcomeResult] = []
        pnl: list[float] = []
        for t in trades:
            j = t.index + 1
            if j >= len(m1) or int(m1.time[j]) != t.target_open_server:
                outcomes.append(OutcomeResult.UNRESOLVED)
                pnl.append(0.0)
                continue
            s = settle(
                t.direction,
                float(m1.open[j]),
                float(m1.close[j]),
                point=point,
                cfg=cfg,
                bar_spread_points=float(m1.spread[j]),
            )
            outcomes.append(s.result)
            pnl.append(pnl_units(s.result, cfg))
        out.append(
            SensitivityRow(
                name,
                compute_stats(
                    outcomes,
                    pnl,
                    [t.quality for t in trades],
                    break_even=break_even_win_rate(cfg),
                    payout=cfg.payout_ratio,
                    confidence=ev.cfg.confidence,
                    min_trades=ev.cfg.min_trades_conclusive,
                    bootstrap=False,
                ),
            )
        )
    return out
