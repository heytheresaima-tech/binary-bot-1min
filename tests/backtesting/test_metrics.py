from __future__ import annotations

import numpy as np
import pytest

from binary_bot.backtesting.metrics import (
    VERDICT_BELOW,
    VERDICT_CANDIDATE,
    VERDICT_NO_EDGE,
    VERDICT_NONE,
    VERDICT_SMALL,
    block_bootstrap_ci,
    compute_stats,
    holm_adjust,
    longest_losing_streak,
    max_drawdown,
    p_value_above,
    wilson_interval,
)
from binary_bot.core.enums import OutcomeResult

W, L, T, U = OutcomeResult.WIN, OutcomeResult.LOSS, OutcomeResult.TIE, OutcomeResult.UNRESOLVED
BE = 1 / 1.8


def stats_for(wins: int, losses: int, ties: int = 0, *, min_trades: int = 300, seed: int = 1):  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(seed)
    outcomes = [W] * wins + [L] * losses + [T] * ties
    rng.shuffle(outcomes)  # type: ignore[arg-type]
    pnl = [0.8 if o is W else -1.0 if o is L else 0.0 for o in outcomes]
    return compute_stats(
        outcomes,
        pnl,
        [0.7] * len(outcomes),
        break_even=BE,
        payout=0.8,
        min_trades=min_trades,
        seed=seed,
    )


def test_wilson_interval_matches_reference_values() -> None:
    lo, hi = wilson_interval(50, 100, 0.95)
    assert (lo, hi) == pytest.approx((0.4038, 0.5962), abs=2e-4)
    lo, hi = wilson_interval(0, 20, 0.95)
    assert lo == 0.0 and hi == pytest.approx(0.1611, abs=2e-3)
    assert wilson_interval(0, 0) == (0.0, 1.0)
    narrow = wilson_interval(500, 1000, 0.95)
    assert (
        narrow[1] - narrow[0]
        < wilson_interval(50, 100, 0.95)[1] - wilson_interval(50, 100, 0.95)[0]
    )
    wide = wilson_interval(50, 100, 0.99)
    assert wide[1] - wide[0] > 0.1923


def test_exact_binomial_p_value() -> None:
    assert p_value_above(60, 100, 0.5) == pytest.approx(0.02844, abs=1e-4)
    assert p_value_above(50, 100, 0.5) == pytest.approx(0.5398, abs=1e-3)
    assert p_value_above(0, 0, 0.5) == 1.0
    assert p_value_above(10, 10, 0.5) == pytest.approx(0.5**10)


def test_holm_adjustment_reference_and_monotonicity() -> None:
    assert holm_adjust([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02])
    assert holm_adjust([]) == []
    assert holm_adjust([0.9]) == [0.9]
    adjusted = holm_adjust([0.001, 0.2, 0.2, 0.9])
    assert all(a >= p for a, p in zip(adjusted, [0.001, 0.2, 0.2, 0.9], strict=True))
    assert max(holm_adjust([0.6, 0.7])) <= 1.0


def test_block_bootstrap_interval_contains_the_estimate_and_widens_with_clustering() -> None:
    rng = np.random.default_rng(0)
    iid = (rng.random(400) < 0.5).astype(int).tolist()
    lo, hi = block_bootstrap_ci(iid, seed=1)
    assert lo < float(np.mean(iid)) < hi
    clustered = ([1] * 20 + [0] * 20) * 10  # same 50% rate, strongly clustered
    c_lo, c_hi = block_bootstrap_ci(clustered, block=20, seed=1)
    i_lo, i_hi = block_bootstrap_ci(clustered, block=1, seed=1)
    assert (c_hi - c_lo) > (i_hi - i_lo)  # blocks keep the clustering that a plain interval ignores
    assert block_bootstrap_ci([], seed=1) == (0.0, 1.0)
    assert block_bootstrap_ci(iid, seed=7) == block_bootstrap_ci(iid, seed=7)  # deterministic


def test_drawdown_and_losing_streak() -> None:
    assert max_drawdown([1, 1, -1, -1, -1, 2, -1]) == 3.0
    assert max_drawdown([1, 2, 3]) == 0.0
    assert max_drawdown([-1, -1]) == 2.0
    assert max_drawdown([]) == 0.0
    assert (
        longest_losing_streak([W, L, L, T, L, W, L]) == 3
    )  # ties neither extend nor break a streak
    assert longest_losing_streak([W, W]) == 0


def test_counts_rates_and_expectancy() -> None:
    s = stats_for(60, 40, 10)
    assert (s.n_signals, s.wins, s.losses, s.ties, s.unresolved) == (110, 60, 40, 10, 0)
    assert s.win_rate == pytest.approx(0.6)  # ties are excluded from the win rate
    assert s.expectancy == pytest.approx((60 * 0.8 - 40) / 110)
    assert s.profit_factor == pytest.approx(60 * 0.8 / 40)
    assert s.ci_low is not None and s.ci_low < 0.6 < (s.ci_high or 0)
    assert s.boot_low is not None and s.boot_high is not None
    assert s.mean_quality == pytest.approx(0.7) and s.decided == 100


def test_unresolved_signals_are_counted_but_never_win_or_lose() -> None:
    outcomes = [W, L, U, U]
    s = compute_stats(outcomes, [0.8, -1, 0, 0], [0.6] * 4, break_even=BE, payout=0.8)
    assert s.unresolved == 2 and s.decided == 2 and s.n_signals == 4
    assert s.expectancy == pytest.approx((0.8 - 1) / 2)  # unresolved excluded from the mean


def test_verdict_ladder() -> None:
    assert compute_stats([], [], [], break_even=BE, payout=0.8).verdict == VERDICT_NONE
    assert VERDICT_SMALL in stats_for(40, 10, min_trades=300).verdict  # 80% but only 50 trades
    assert stats_for(150, 250).verdict == VERDICT_BELOW  # 37.5%: CI entirely under break-even
    assert stats_for(200, 200).verdict == VERDICT_BELOW  # 50% on 400 trades: CI tops out at ~54.9%
    assert stats_for(220, 180).verdict == VERDICT_NO_EDGE  # 55%: below break-even but CI reaches it
    assert (
        stats_for(230, 170).verdict == VERDICT_NO_EDGE
    )  # 57.5%: above break-even, CI still includes it
    assert stats_for(260, 140).verdict == VERDICT_CANDIDATE  # 65% on 400 trades


def test_small_sample_never_reports_an_edge_however_good_it_looks() -> None:
    perfect = stats_for(30, 0)
    assert perfect.win_rate == 1.0 and not perfect.sample_adequate
    assert VERDICT_SMALL in perfect.verdict and perfect.verdict != VERDICT_CANDIDATE
    assert (
        perfect.p_value is not None and perfect.p_value < 0.001
    )  # significant, yet still inconclusive


def test_null_data_rarely_produces_a_candidate_edge() -> None:
    rng = np.random.default_rng(42)
    false_positives = 0
    for k in range(200):
        wins = int((rng.random(500) < 0.5).sum())
        if stats_for(wins, 500 - wins, seed=k).verdict == VERDICT_CANDIDATE:
            false_positives += 1
    assert false_positives == 0  # fair coins are far below the 55.6% break-even
