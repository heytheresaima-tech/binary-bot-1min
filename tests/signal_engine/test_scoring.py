from __future__ import annotations

import pytest

from binary_bot.configuration.settings import QualityWeights
from binary_bot.core.enums import SCORE_LABEL, Direction, ScoreType, StrategyId
from binary_bot.signal_engine.scoring import (
    COMPONENT_ORDER,
    confirmation_component,
    evidence_fingerprint,
    quality_score,
    signal_id,
)
from fixtures.engine_inputs import make_stub
from fixtures.scenarios import context
from fixtures.synthetic import random_walk

W = QualityWeights()
FULL = dict.fromkeys(COMPONENT_ORDER, 0.8)


def test_components_cover_every_weight_so_none_is_silently_ignored() -> None:
    assert set(COMPONENT_ORDER) == set(W.model_dump())


def test_uniform_components_give_exactly_that_score() -> None:
    score, used = quality_score(FULL, W)
    assert score == pytest.approx(0.8)
    assert sum(used.values()) == pytest.approx(1.0)


def test_missing_component_is_dropped_and_weights_renormalised_not_zero_filled() -> None:
    with_hist = dict(FULL)
    without = {**FULL, "historical_reliability": None}
    s_without, used = quality_score(without, W)
    assert "historical_reliability" not in used and sum(used.values()) == pytest.approx(1.0)
    assert s_without == pytest.approx(0.8)  # a missing input neither inflates nor deflates
    zero_filled = {**FULL, "historical_reliability": 0.0}
    assert quality_score(zero_filled, W)[0] < s_without < 1.0
    assert quality_score(with_hist, W)[0] == pytest.approx(0.8)


def test_score_is_monotonic_in_every_component_and_bounded() -> None:
    base, _ = quality_score({**FULL, "historical_reliability": None}, W)
    for name in COMPONENT_ORDER[:-1]:
        up, _ = quality_score({**FULL, name: 1.0, "historical_reliability": None}, W)
        down, _ = quality_score({**FULL, name: 0.0, "historical_reliability": None}, W)
        assert down < base < up
    assert quality_score(dict.fromkeys(COMPONENT_ORDER, 5.0), W)[0] == 1.0  # clamped, never > 1
    assert quality_score(dict.fromkeys(COMPONENT_ORDER, -3.0), W)[0] == 0.0


def test_zero_weight_removes_a_component_and_nothing_measurable_is_an_error() -> None:
    weights = QualityWeights(strategy_validation=0.0)
    _, used = quality_score({**FULL, "strategy_validation": 1.0}, weights)
    assert "strategy_validation" not in used
    with pytest.raises(ValueError, match="no quality component"):
        quality_score(dict.fromkeys(COMPONENT_ORDER), W)


def test_confirmation_rewards_independent_agreement_and_penalises_opposition() -> None:
    assert confirmation_component(1, 0) == 0.0
    assert confirmation_component(2, 0) == 0.5
    assert confirmation_component(3, 0) == 0.75
    assert confirmation_component(3, 1) == pytest.approx(0.375)
    assert confirmation_component(0, 0) == 0.0


def test_signal_id_is_deterministic_and_discriminating() -> None:
    a = signal_id("EURUSD", 1_800_000_060, Direction.CALL)
    assert a == signal_id("eurusd", 1_800_000_060, Direction.CALL)
    assert a.startswith("BB1M-") and len(a) == 25
    assert a != signal_id("EURUSD", 1_800_000_120, Direction.CALL)
    assert a != signal_id("EURUSD", 1_800_000_060, Direction.PUT)
    assert a != signal_id("GBPUSD", 1_800_000_060, Direction.CALL)


def test_score_label_never_claims_a_probability() -> None:
    assert SCORE_LABEL == "Signal Quality Score \u2014 Not Win Probability"
    assert ScoreType.SIGNAL_QUALITY_NOT_WIN_PROBABILITY.value


def test_evidence_fingerprint_is_order_independent_and_evidence_sensitive() -> None:
    ctx = context(random_walk(400, seed=1))
    a = make_stub(StrategyId.STRUCTURE_LIQUIDITY, Direction.CALL, 0.7).evaluate(ctx).candidate
    b = make_stub(StrategyId.TREND_CONTINUATION, Direction.CALL, 0.7).evaluate(ctx).candidate
    c = make_stub(StrategyId.TREND_CONTINUATION, Direction.CALL, 0.9).evaluate(ctx).candidate
    assert a and b and c
    assert evidence_fingerprint([a, b]) == evidence_fingerprint([b, a])
    assert evidence_fingerprint([a, b]) != evidence_fingerprint([a, c])
