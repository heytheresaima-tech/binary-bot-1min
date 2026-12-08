from __future__ import annotations

import numpy as np
import pytest

from binary_bot.backtesting.analysis import Evaluator
from binary_bot.backtesting.config import BacktestConfig
from binary_bot.backtesting.simulator import BacktestSimulator, SimulationParams
from binary_bot.backtesting.surrogates import block_resample, run_surrogates
from binary_bot.configuration.settings import AppSettings
from binary_bot.market.candles import CandleArrays, invalid_row_mask
from fixtures.backtest_data import ar1_series
from fixtures.synthetic import trending_with_pullbacks

SETTINGS = AppSettings()
POINT = 1e-5


def lag1_autocorr(c: CandleArrays) -> float:
    r = np.diff(np.log(c.close))
    return float(np.corrcoef(r[:-1], r[1:])[0, 1])


def test_surrogate_keeps_the_time_axis_and_produces_valid_candles() -> None:
    real = ar1_series(3000, 0.2, seed=1)
    fake = block_resample(real, block=20, seed=3, point=POINT)
    assert len(fake) == len(real)
    assert np.array_equal(fake.time, real.time)
    assert np.array_equal(fake.volume, real.volume) and np.array_equal(fake.spread, real.spread)
    assert not invalid_row_mask(fake).any()
    assert np.allclose(
        np.round(fake.close / POINT) * POINT, fake.close
    )  # prices sit on the tick grid
    assert fake.open[0] == pytest.approx(real.open[0], abs=POINT)


def test_surrogate_is_deterministic_per_seed_and_differs_between_seeds() -> None:
    real = ar1_series(1500, 0.0, seed=2)
    a = block_resample(real, block=10, seed=5, point=POINT)
    b = block_resample(real, block=10, seed=5, point=POINT)
    c = block_resample(real, block=10, seed=6, point=POINT)
    assert np.array_equal(a.close, b.close) and not np.array_equal(a.close, c.close)


def test_surrogate_preserves_the_bar_shape_distribution() -> None:
    real = ar1_series(6000, 0.0, seed=3)
    fake = block_resample(real, block=25, seed=1, point=POINT)
    real_ret, fake_ret = np.log(real.close / real.open), np.log(fake.close / fake.open)
    assert float(np.std(fake_ret)) == pytest.approx(float(np.std(real_ret)), rel=0.08)
    real_rng, fake_rng = (real.high - real.low), (fake.high - fake.low)
    assert float(np.mean(fake_rng)) == pytest.approx(float(np.mean(real_rng)), rel=0.08)


def test_block_one_destroys_serial_dependence_that_longer_blocks_keep() -> None:
    real = ar1_series(12000, 0.35, seed=4)
    assert lag1_autocorr(real) > 0.25
    iid = block_resample(real, block=1, seed=1, point=POINT)
    blocked = block_resample(real, block=50, seed=1, point=POINT)
    assert abs(lag1_autocorr(iid)) < 0.06  # all dependence gone
    assert lag1_autocorr(blocked) > 0.2  # within-block dependence survives (documented limitation)


def mid_lag_autocorr(c: CandleArrays, lags: range = range(6, 16)) -> float:
    r = np.diff(np.log(c.close))
    r = r - r.mean()
    return float(np.mean([np.corrcoef(r[:-k], r[k:])[0, 1] for k in lags]))


def test_surrogate_scrambles_the_ordering_of_legs_but_keeps_the_marginal_drift() -> None:
    trending = trending_with_pullbacks(4000, up=True, vol=3e-4, leg=25, pullback=8)
    assert abs(mid_lag_autocorr(trending)) > 0.1  # legs and pullbacks alternate on a ~33-bar cycle
    for seed in range(4):
        fake = block_resample(trending, block=3, seed=seed, point=POINT)
        assert abs(mid_lag_autocorr(fake)) < 0.05  # that ordering is gone
    # what a surrogate keeps is the marginal distribution, including the average drift
    drift = float(np.mean(np.diff(np.log(trending.close))))
    fake_drift = float(
        np.mean(np.diff(np.log(block_resample(trending, block=3, seed=0, point=POINT).close)))
    )
    assert fake_drift == pytest.approx(drift, rel=0.5)


def test_tiny_series_pass_through() -> None:
    one = ar1_series(1)
    assert block_resample(one, block=10, seed=1, point=POINT) is one
    assert len(block_resample(ar1_series(5), block=500, seed=1, point=POINT)) == 5


def _setup(n: int) -> tuple[CandleArrays, BacktestSimulator, Evaluator]:
    cfg = BacktestConfig(min_trades_conclusive=50)
    sim = BacktestSimulator(SETTINGS, SimulationParams(POINT, 300, 0.55))
    return ar1_series(n, 0.0, seed=8), sim, Evaluator(SETTINGS, cfg)


@pytest.mark.slow
def test_dependence_present_on_real_but_not_surrogates_is_ranked_above_them() -> None:
    real = ar1_series(3000, 0.30, seed=6)  # driftless, with planted serial momentum
    sim = BacktestSimulator(SETTINGS, SimulationParams(POINT, 300, 0.55))
    ev = Evaluator(SETTINGS, BacktestConfig())
    real_stats = ev.stats(ev.configured(sim.run(real).trades), bootstrap=False)
    assert real_stats.win_rate is not None and real_stats.win_rate > 0.62
    out = run_surrogates(
        real, sim, ev, runs=5, block=1, seed=1, point=POINT,
        real_win_rate=real_stats.win_rate, real_decided=real_stats.decided,
    )  # fmt: skip
    assert out.runs == 5 and len(out.win_rates) == 5
    assert out.mean_win_rate is not None and out.mean_win_rate < real_stats.win_rate - 0.08
    assert abs(out.mean_win_rate - 0.5) < 0.06  # without the dependence the engine has no edge
    assert out.empirical_p == pytest.approx(1 / 6)  # the real series beats every surrogate
    assert out.real_win_rate == real_stats.win_rate


@pytest.mark.slow
def test_a_drift_alone_is_not_credited_to_structure() -> None:
    drifting = trending_with_pullbacks(2600, up=True, vol=3e-4, leg=25, pullback=8)
    drifting = CandleArrays.from_columns(
        drifting.time, drifting.open, drifting.high, drifting.low, drifting.close,
        drifting.volume, np.full(len(drifting), 3.0),
    )  # fmt: skip
    sim = BacktestSimulator(SETTINGS, SimulationParams(POINT, 300, 0.55))
    ev = Evaluator(SETTINGS, BacktestConfig())
    real_stats = ev.stats(ev.configured(sim.run(drifting).trades), bootstrap=False)
    out = run_surrogates(
        drifting, sim, ev, runs=4, block=5, seed=1, point=POINT,
        real_win_rate=real_stats.win_rate, real_decided=real_stats.decided,
    )  # fmt: skip
    # the marginal drift survives resampling, so drift-following signals keep winning on the surrogates:
    # the comparison must NOT attribute that success to ordering structure
    assert out.mean_win_rate is not None and out.mean_win_rate > 0.8
    assert (
        out.empirical_p is not None and out.empirical_p > 0.05 and "not distinguishable" in out.note
    )


@pytest.mark.slow
def test_null_series_is_not_distinguishable_from_its_surrogates_and_says_so() -> None:
    real, sim, ev = _setup(2500)
    real_stats = ev.stats(ev.configured(sim.run(real).trades), bootstrap=False)
    out = run_surrogates(
        real, sim, ev, runs=6, block=20, seed=2, point=POINT,
        real_win_rate=real_stats.win_rate, real_decided=real_stats.decided,
    )  # fmt: skip
    assert out.empirical_p is not None and out.empirical_p > 0.05
    assert "not distinguishable" in out.note and "20 bars" in out.note
    assert out.std_win_rate is not None and len(out.signal_counts) == out.runs == 6


def test_cancellation_and_degenerate_inputs() -> None:
    real, sim, ev = _setup(300)  # too short for any decision
    out = run_surrogates(
        real, sim, ev, runs=3, block=10, seed=1, point=POINT, real_win_rate=0.6, real_decided=10
    )
    assert out.win_rates == () and out.mean_win_rate is None and "no decided trades" in out.note
    stopped = run_surrogates(
        real, sim, ev, runs=5, block=10, seed=1, point=POINT, real_win_rate=None, real_decided=0,
        cancelled=lambda: True,
    )  # fmt: skip
    assert stopped.runs == 0
    real2, sim2, ev2 = _setup(2500)
    none_real = run_surrogates(
        real2, sim2, ev2, runs=1, block=10, seed=1, point=POINT, real_win_rate=None, real_decided=0
    )
    assert (
        none_real.empirical_p is None and "real series produced no decided trades" in none_real.note
    )
