from __future__ import annotations

import dataclasses

from binary_bot.core.enums import Direction, StrategyStatus
from binary_bot.strategies.trend_continuation import TrendContinuationStrategy
from fixtures.scenarios import (
    SETTINGS,
    Bar,
    append_bars,
    atr_of,
    context,
    join,
    scan,
    view_of,
)
from fixtures.synthetic import mean_reverting, trending_with_pullbacks

STRATEGY = TrendContinuationStrategy(SETTINGS.strategies.trend_continuation)


def triggers(m1, *, start=None):  # type: ignore[no-untyped-def]
    return [
        (i, ev)
        for i, ev in scan(STRATEGY, m1, start=start)
        if ev.status is StrategyStatus.TRIGGERED
    ]


def test_uptrend_only_ever_signals_call_and_downtrend_only_put() -> None:
    up = triggers(trending_with_pullbacks(1500, up=True))
    down = triggers(trending_with_pullbacks(1500, up=False))
    assert len(up) >= 10 and len(down) >= 10
    assert {ev.candidate.direction for _, ev in up if ev.candidate} == {Direction.CALL}
    assert {ev.candidate.direction for _, ev in down if ev.candidate} == {Direction.PUT}


def test_candidate_documents_trend_pullback_and_resumption() -> None:
    _, ev = triggers(trending_with_pullbacks(1500, up=True))[0]
    cand = ev.candidate
    assert cand is not None and cand.setup == "pullback_resume_up"
    assert cand.supporting_features["adx_m5"] >= SETTINGS.strategies.trend_continuation.min_adx_m5
    assert 0.2 <= cand.supporting_features["retrace"] <= 0.7
    assert len(cand.trigger_conditions) == 3 and "M5 trend up" in cand.trigger_conditions[0]
    assert cand.invalidating_conditions and "21-EMA" in cand.invalidating_conditions[0]
    assert 0.0 < cand.raw_score <= 1.0
    assert cand.data_requirements.min_m5 == SETTINGS.strategies.trend_continuation.min_htf_bars


def test_no_resumption_bar_means_no_signal() -> None:
    m1 = trending_with_pullbacks(1500, up=True)
    i, _ = triggers(m1)[0]
    cut = m1.slice(0, i)  # everything before the resumption bar
    a = atr_of(cut)
    last = float(cut.close[-1])
    doji = Bar(last, last + 0.2 * a, last - 0.2 * a, last - 0.02 * a)  # closes against the trend
    ev = STRATEGY.evaluate(context(append_bars(cut, [doji])))
    assert ev.status is StrategyStatus.NO_SETUP


def test_opposing_m15_trend_vetoes_instead_of_signalling() -> None:
    up = trending_with_pullbacks(1500, up=True)
    i, _ = triggers(up)[0]
    ctx = context(up.slice(0, i + 1))
    assert STRATEGY.evaluate(ctx).status is StrategyStatus.TRIGGERED
    bearish_m15 = view_of(trending_with_pullbacks(1500, up=False)).m15
    opposed = dataclasses.replace(ctx, view=dataclasses.replace(ctx.view, m15=bearish_m15))
    ev = STRATEGY.evaluate(opposed)
    assert ev.status is StrategyStatus.VETOED and "M15" in ev.reason and ev.candidate is None


def test_ranging_market_never_triggers() -> None:
    assert triggers(mean_reverting(1500)) == []


def test_after_a_down_to_up_reversal_signals_follow_the_new_m5_trend() -> None:
    rev = join(
        trending_with_pullbacks(1100, up=False, seed=3),
        trending_with_pullbacks(500, up=True, seed=4),
    )
    hits = triggers(rev)
    assert any(ev.candidate and ev.candidate.direction is Direction.PUT for _, ev in hits)
    late_calls = [i for i, ev in hits if ev.candidate and ev.candidate.direction is Direction.CALL]
    assert late_calls and min(late_calls) > 1100  # no CALL while the established M5 trend was down


def test_insufficient_higher_timeframe_history() -> None:
    short = trending_with_pullbacks(250, up=True)
    assert STRATEGY.evaluate(context(short)).status is StrategyStatus.INSUFFICIENT_DATA
