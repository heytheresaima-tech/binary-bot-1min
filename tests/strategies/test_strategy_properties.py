"""Properties every strategy must satisfy: causality, determinism, selectivity, fault isolation."""

from __future__ import annotations

import collections
import dataclasses

import numpy as np
import pytest

from binary_bot.core.enums import StrategyId, StrategyStatus
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import LiveFeatureBuilder, compute_market_features
from binary_bot.strategies.base import BaseStrategy, Decision, StrategyContext, StrategyRunner
from binary_bot.strategies.regime import classify_regime
from binary_bot.strategies.registry import build_runner, build_strategies
from fixtures.scenarios import NOW, SETTINGS, context, scan, view_of
from fixtures.synthetic import mean_reverting, random_walk, trending_with_pullbacks

SERIES = {
    "random": lambda: random_walk(1800, seed=3),
    "trend": lambda: trending_with_pullbacks(1800, up=True),
    "range": lambda: mean_reverting(1800),
}


def runner():  # type: ignore[no-untyped-def]
    return build_runner(SETTINGS.strategies)


def signature(evals):  # type: ignore[no-untyped-def]
    return [
        (
            e.strategy_id,
            e.status,
            e.candidate.direction if e.candidate else None,
            e.candidate.raw_score if e.candidate else None,
            e.reason,
        )
        for e in evals
    ]


def test_registry_builds_all_five_independent_modules() -> None:
    strategies = build_strategies(SETTINGS.strategies)
    assert [s.id for s in strategies] == list(StrategyId)
    assert len({s.id for s in strategies}) == 5 and all(s.title for s in strategies)


@pytest.mark.parametrize("name", list(SERIES))
def test_live_and_backtest_paths_agree_and_never_see_the_future(name: str) -> None:
    m1 = SERIES[name]()
    mf = compute_market_features(m1, SETTINGS.features)
    rn = runner()
    for i in range(SETTINGS.features.warmup_bars + 5, len(m1), 97):
        full_view = mf.view_at(i)  # features computed over the WHOLE series, then sliced
        live_view = LiveFeatureBuilder(SETTINGS.features).build(
            m1.slice(0, i + 1)
        )  # only the past exists
        a = rn.run(
            StrategyContext("EURUSD", full_view, classify_regime(full_view, SETTINGS.regime), NOW)
        )
        b = rn.run(
            StrategyContext("EURUSD", live_view, classify_regime(live_view, SETTINGS.regime), NOW)
        )
        assert signature(a) == signature(b), f"{name} @ {i}"


def test_destroying_every_future_candle_cannot_change_a_past_decision() -> None:
    m1 = SERIES["random"]()
    i = 1100
    rn = runner()
    before = rn.run(context(m1.slice(0, i + 1)))
    rng = np.random.default_rng(0)
    n_future = len(m1) - (i + 1)
    junk = CandleArrays.from_columns(
        m1.time[i + 1 :],
        m1.open[i + 1 :] + rng.normal(0, 0.01, n_future),
        m1.high[i + 1 :] + 0.05,
        m1.low[i + 1 :] - 0.05,
        m1.close[i + 1 :] + rng.normal(0, 0.01, n_future),
        m1.volume[i + 1 :],
        m1.spread[i + 1 :],
    )
    corrupted = CandleArrays.from_columns(
        np.concatenate([m1.time[: i + 1], junk.time]),
        np.concatenate([m1.open[: i + 1], junk.open]),
        np.concatenate([m1.high[: i + 1], junk.high]),
        np.concatenate([m1.low[: i + 1], junk.low]),
        np.concatenate([m1.close[: i + 1], junk.close]),
        np.concatenate([m1.volume[: i + 1], junk.volume]),
        np.concatenate([m1.spread[: i + 1], junk.spread]),
    )
    mf = compute_market_features(corrupted, SETTINGS.features)
    view = mf.view_at(i)
    after = rn.run(StrategyContext("EURUSD", view, classify_regime(view, SETTINGS.regime), NOW))
    assert signature(before) == signature(after)


def test_evaluation_is_deterministic() -> None:
    ctx = context(SERIES["trend"]().slice(0, 1500))
    rn = runner()
    assert signature(rn.run(ctx)) == signature(rn.run(ctx))


def test_strategies_are_selective_never_one_signal_per_minute() -> None:
    for name in SERIES:
        m1 = SERIES[name]()
        counts: dict[StrategyId, collections.Counter[StrategyStatus]] = collections.defaultdict(
            collections.Counter
        )
        bars = 0
        any_trigger = 0
        mf = compute_market_features(m1, SETTINGS.features)
        rn = runner()
        for i in range(SETTINGS.features.warmup_bars + 60, len(m1)):
            view = mf.view_at(i)
            evals = rn.run(
                StrategyContext("EURUSD", view, classify_regime(view, SETTINGS.regime), NOW)
            )
            bars += 1
            any_trigger += any(e.status is StrategyStatus.TRIGGERED for e in evals)
            for e in evals:
                counts[e.strategy_id][e.status] += 1
        for sid, c in counts.items():
            assert c[StrategyStatus.TRIGGERED] / bars < 0.10, (name, sid, dict(c))
            assert c[StrategyStatus.NO_SETUP] / bars > 0.6, (name, sid, dict(c))
            assert c[StrategyStatus.ERROR] == 0
        assert any_trigger / bars < 0.30, name


def test_candidates_are_complete_and_internally_consistent() -> None:
    m1 = SERIES["random"]()
    n = 0
    for i, ev in scan(build_strategies(SETTINGS.strategies)[0], m1) + scan(
        build_strategies(SETTINGS.strategies)[3], m1
    ):
        cand = ev.candidate
        if cand is None:
            assert ev.status is not StrategyStatus.TRIGGERED
            continue
        n += 1
        assert ev.status is StrategyStatus.TRIGGERED
        assert cand.strategy_id is ev.strategy_id and cand.symbol == "EURUSD"
        assert cand.target_candle_open_server == int(m1.time[i]) + 60
        assert 0.0 <= cand.raw_score <= 1.0 and isinstance(cand.raw_score, float)
        assert cand.trigger_conditions and cand.invalidating_conditions and cand.explanation
        assert all(
            isinstance(v, float) and np.isfinite(v) for v in cand.supporting_features.values()
        )
        assert cand.evaluated_at_utc == NOW and cand.setup
    assert n > 10


class Boom(BaseStrategy):
    id = StrategyId.VOLATILITY_MOMENTUM
    title = "boom"

    def __init__(self) -> None:
        super().__init__(True)
        from binary_bot.core.models import DataRequirements

        self.requirements = DataRequirements(min_m1=1)

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        raise ZeroDivisionError("bug in a strategy")


def test_a_crashing_strategy_is_contained_and_others_still_run() -> None:
    good = build_strategies(SETTINGS.strategies)
    rn = StrategyRunner([good[0], Boom(), good[4]])
    out = rn.run(context(SERIES["random"]().slice(0, 1200)))
    assert [e.strategy_id for e in out] == [good[0].id, StrategyId.VOLATILITY_MOMENTUM, good[4].id]
    assert out[1].status is StrategyStatus.ERROR and "ZeroDivisionError" in out[1].reason
    assert out[0].status is not StrategyStatus.ERROR and out[2].status is not StrategyStatus.ERROR


@pytest.mark.parametrize("n", [1, 2, 3, 10, 50, 119, 150])
def test_tiny_histories_yield_insufficient_data_never_exceptions(n: int) -> None:
    view = view_of(random_walk(n))
    ctx = StrategyContext("EURUSD", view, classify_regime(view, SETTINGS.regime), NOW)
    for ev in build_runner(SETTINGS.strategies).run(ctx):
        assert ev.status in (StrategyStatus.INSUFFICIENT_DATA, StrategyStatus.NO_SETUP), (n, ev)
        assert ev.candidate is None


def test_non_finite_features_never_produce_a_candidate() -> None:
    ctx = context(SERIES["trend"]().slice(0, 1500))
    broken = dataclasses.replace(
        ctx.view.m1,
        atr=np.full(len(ctx.view.m1), np.nan),
        z=np.full(len(ctx.view.m1), np.nan),
        roc_fast=np.full(len(ctx.view.m1), np.nan),
    )
    ctx2 = dataclasses.replace(ctx, view=dataclasses.replace(ctx.view, m1=broken))
    for ev in build_runner(SETTINGS.strategies).run(ctx2):
        assert ev.candidate is None
        assert ev.status in (
            StrategyStatus.INSUFFICIENT_DATA,
            StrategyStatus.NO_SETUP,
            StrategyStatus.VETOED,
        )
