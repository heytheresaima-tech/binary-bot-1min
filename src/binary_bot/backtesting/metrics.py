"""Performance statistics that carry their own uncertainty.

Every rate comes with a Wilson interval, a block-bootstrap interval (trades on adjacent minutes are
not independent, so the plain interval is optimistic) and an exact one-sided binomial test against the
*break-even* win rate. A verdict is only ever "candidate edge" when all of these agree on a large
enough sample, and even then it is a hypothesis for independent forward testing, not a profit claim.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy import stats

from binary_bot.core.enums import OutcomeResult

VERDICT_NONE = "NO SIGNALS"
VERDICT_SMALL = "INSUFFICIENT SAMPLE"
VERDICT_BELOW = "BELOW BREAK-EVEN"
VERDICT_NO_EDGE = "NO DETECTABLE EDGE"
VERDICT_CANDIDATE = "CANDIDATE EDGE (needs independent forward validation)"
ALPHA = 0.05


@dataclass(frozen=True, slots=True)
class PerformanceStats:
    n_signals: int
    wins: int
    losses: int
    ties: int
    unresolved: int
    win_rate: float | None  # wins / (wins + losses); ties are excluded
    ci_low: float | None  # Wilson
    ci_high: float | None
    boot_low: float | None  # block bootstrap
    boot_high: float | None
    break_even: float
    p_value: float | None  # exact binomial, H1: win rate > break-even
    expectancy: float | None  # mean profit per resolved trade, in units of stake (ties = 0)
    expectancy_low: float | None
    expectancy_high: float | None
    profit_factor: float | None
    max_drawdown: float  # peak-to-trough of cumulative profit, in units of stake
    longest_losing_streak: int
    mean_quality: float | None
    sample_adequate: bool
    verdict: str

    @property
    def decided(self) -> int:
        return self.wins + self.losses


def wilson_interval(wins: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    z = float(stats.norm.ppf(1.0 - (1.0 - confidence) / 2.0))
    p = wins / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def p_value_above(wins: int, n: int, p0: float) -> float:
    """One-sided exact binomial p-value for H1: true win rate > p0."""
    if n <= 0:
        return 1.0
    return float(stats.binomtest(wins, n, p0, alternative="greater").pvalue)


def holm_adjust(p_values: Sequence[float]) -> list[float]:
    """Holm-Bonferroni adjusted p-values (controls the family-wise error rate)."""
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, min(1.0, (m - rank) * p_values[idx]))
        adjusted[idx] = running
    return adjusted


def block_bootstrap_ci(
    wins_flags: Sequence[int],
    *,
    confidence: float = 0.95,
    block: int = 10,
    resamples: int = 1000,
    seed: int = 0,
) -> tuple[float, float]:
    """Percentile interval of the win rate resampling contiguous blocks of trades (keeps clustering)."""
    arr = np.asarray(wins_flags, dtype=np.float64)
    n = len(arr)
    if n == 0:
        return 0.0, 1.0
    block = max(1, min(block, n))
    rng = np.random.default_rng(seed)
    n_blocks = math.ceil(n / block)
    starts = rng.integers(0, n - block + 1, size=(resamples, n_blocks))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(resamples, -1)[:, :n]
    rates = arr[idx].mean(axis=1)
    alpha = (1.0 - confidence) / 2.0
    return float(np.quantile(rates, alpha)), float(np.quantile(rates, 1.0 - alpha))


def max_drawdown(pnl: Sequence[float]) -> float:
    if len(pnl) == 0:
        return 0.0
    curve = np.cumsum(np.asarray(pnl, dtype=np.float64))
    peaks = np.maximum.accumulate(np.concatenate([[0.0], curve]))[1:]
    return float(np.max(peaks - curve, initial=0.0))


def longest_losing_streak(outcomes: Sequence[OutcomeResult]) -> int:
    best = run = 0
    for o in outcomes:
        if o is OutcomeResult.LOSS:
            run += 1
            best = max(best, run)
        elif o is OutcomeResult.WIN:
            run = 0
    return best


def compute_stats(
    outcomes: Sequence[OutcomeResult],
    pnl: Sequence[float],
    quality: Sequence[float],
    *,
    break_even: float,
    payout: float,
    confidence: float = 0.95,
    min_trades: int = 300,
    seed: int = 0,
    bootstrap: bool = True,
) -> PerformanceStats:
    n_signals = len(outcomes)
    wins = sum(1 for o in outcomes if o is OutcomeResult.WIN)
    losses = sum(1 for o in outcomes if o is OutcomeResult.LOSS)
    ties = sum(1 for o in outcomes if o is OutcomeResult.TIE)
    unresolved = sum(1 for o in outcomes if o is OutcomeResult.UNRESOLVED)
    decided = wins + losses
    resolved = decided + ties
    adequate = decided >= min_trades
    mean_q = float(np.mean(quality)) if len(quality) else None

    win_rate = wins / decided if decided else None
    ci = wilson_interval(wins, decided, confidence) if decided else (None, None)
    boot: tuple[float | None, float | None] = (None, None)
    if bootstrap and decided >= 10:
        flags = [
            1 if o is OutcomeResult.WIN else 0
            for o in outcomes
            if o in (OutcomeResult.WIN, OutcomeResult.LOSS)
        ]
        boot = block_bootstrap_ci(flags, confidence=confidence, seed=seed)
    p_val = p_value_above(wins, decided, break_even) if decided else None

    resolved_pnl = [
        p for p, o in zip(pnl, outcomes, strict=True) if o is not OutcomeResult.UNRESOLVED
    ]
    expectancy = exp_low = exp_high = None
    if resolved > 0:
        arr = np.asarray(resolved_pnl, dtype=np.float64)
        expectancy = float(arr.mean())
        if resolved > 1:
            half = (
                float(stats.norm.ppf(1.0 - (1.0 - confidence) / 2.0))
                * float(arr.std(ddof=1))
                / math.sqrt(resolved)
            )
            exp_low, exp_high = expectancy - half, expectancy + half
    profit_factor = (wins * payout) / losses if losses else None

    if n_signals == 0:
        verdict = VERDICT_NONE
    elif not adequate:
        verdict = f"{VERDICT_SMALL} (n={decided}, at least {min_trades} needed)"
    elif ci[1] is not None and ci[1] < break_even:
        verdict = VERDICT_BELOW
    elif (
        ci[0] is not None
        and ci[0] > break_even
        and boot[0] is not None
        and boot[0] > break_even
        and p_val is not None
        and p_val < ALPHA
    ):
        verdict = VERDICT_CANDIDATE
    else:
        verdict = VERDICT_NO_EDGE

    return PerformanceStats(
        n_signals=n_signals,
        wins=wins,
        losses=losses,
        ties=ties,
        unresolved=unresolved,
        win_rate=win_rate,
        ci_low=ci[0],
        ci_high=ci[1],
        boot_low=boot[0],
        boot_high=boot[1],
        break_even=break_even,
        p_value=p_val,
        expectancy=expectancy,
        expectancy_low=exp_low,
        expectancy_high=exp_high,
        profit_factor=profit_factor,
        max_drawdown=max_drawdown(resolved_pnl),
        longest_losing_streak=longest_losing_streak(outcomes),
        mean_quality=mean_q,
        sample_adequate=adequate,
        verdict=verdict,
    )
