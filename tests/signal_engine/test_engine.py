"""The ten-layer engine, end to end, with real strategies and (for layers 7-10) stubbed candidates."""

from __future__ import annotations

import collections
import dataclasses

import pytest

from binary_bot.core.enums import (
    SCORE_LABEL,
    ClockStatus,
    DataQualityStatus,
    Direction,
    FilterLayer,
    ScoreType,
    SignalStatus,
    StrategyId,
    StrategyStatus,
)
from binary_bot.market.data_quality import DataQualityReport
from binary_bot.market.features import compute_market_features
from binary_bot.signal_engine.types import EngineResult
from binary_bot.strategies.base import StrategyRunner
from fixtures.engine_inputs import (
    OFFSET,
    SETTINGS,
    clock_at,
    engine_input,
    make_engine,
    make_idle,
    make_stub,
    permissive_filters,
    real_runner,
    target_utc,
)
from fixtures.scenarios import base_series, view_of
from fixtures.synthetic import random_walk, trending_with_pullbacks

CALL, PUT = Direction.CALL, Direction.PUT
SL, TC, VM = (
    StrategyId.STRUCTURE_LIQUIDITY,
    StrategyId.TREND_CONTINUATION,
    StrategyId.VOLATILITY_MOMENTUM,
)


def stub_engine(*stubs, cfg=None, ledger=None, delay_ms=300.0):  # type: ignore[no-untyped-def]
    view = view_of(base_series())
    clock = clock_at(view, delay_ms)
    engine = make_engine(
        StrategyRunner(stubs), cfg=cfg or permissive_filters(), clock=clock, ledger=ledger
    )
    return engine, view, clock


def layers(result: EngineResult, strategy: StrategyId) -> dict[FilterLayer, bool]:
    rec = next(r for r in result.records if r.candidate.strategy_id is strategy)
    return {d.layer: d.passed for d in rec.decisions}


# ---------------------------------------------------------------------------- L1


def test_critical_data_failure_disables_everything_downstream() -> None:
    spy_calls: list[int] = []

    class Spy(StrategyRunner):
        def run(self, ctx):  # type: ignore[no-untyped-def]
            spy_calls.append(1)
            return super().run(ctx)

    view = view_of(base_series())
    for status in (DataQualityStatus.GAP_DETECTED, DataQualityStatus.STALE, DataQualityStatus.INVALID,
                   DataQualityStatus.FEED_INTERRUPTED, DataQualityStatus.MARKET_CLOSED,
                   DataQualityStatus.INSUFFICIENT_HISTORY):  # fmt: skip
        bad = DataQualityReport(status, f"problem {status.value}", bar_count=len(view.m1))
        engine = make_engine(
            Spy([make_stub(TC, CALL, 0.99)]), cfg=permissive_filters(), clock=clock_at(view)
        )
        res = engine.analyze(engine_input(view, quality=bad))
        assert res.signal is None and res.records == () and res.evaluations == ()
        assert FilterLayer.DATA_INTEGRITY.value in res.reasons[0] and status.value in res.reasons[0]
    assert spy_calls == []  # strategies are not even consulted on bad data


# ---------------------------------------------------------------------------- no candidate


def test_no_candidate_means_no_signal_with_a_reason_per_strategy() -> None:
    engine, view, _ = stub_engine(make_idle(SL), make_idle(TC))
    res = engine.analyze(engine_input(view))
    assert res.signal is None and res.records == ()
    assert res.reasons[0].startswith("NO SIGNAL") and len(res.reasons) == 1 + 2
    assert all("NO_SETUP" in line for line in res.reasons[1:])


def test_too_little_history_for_any_strategy_is_reported_per_strategy() -> None:
    short = view_of(random_walk(130, seed=2))
    res = make_engine(real_runner(), clock=clock_at(short)).analyze(engine_input(short))
    assert res.signal is None and res.records == ()
    assert res.reasons[0].startswith("NO SIGNAL") and len(res.reasons) == 1 + 5
    assert all(e.status is StrategyStatus.INSUFFICIENT_DATA for e in res.evaluations)


# ---------------------------------------------------------------------------- publication


def test_single_valid_candidate_is_published_with_full_provenance() -> None:
    engine, view, _clock = stub_engine(make_stub(TC, CALL, 0.9))
    inp = engine_input(view)
    res = engine.analyze(inp)
    sig = res.signal
    assert sig is not None and res.is_signal and res.reasons == ()
    assert sig.direction is CALL and sig.symbol == "EURUSD" and sig.broker_symbol == "EURUSDm"
    assert sig.status is SignalStatus.PUBLISHED
    assert sig.score_type is ScoreType.SIGNAL_QUALITY_NOT_WIN_PROBABILITY
    assert sig.contributing_strategies == (TC,)
    assert sig.target_candle_open_server == view.target_open
    assert sig.analysis_candle_open_server == view.last_closed_open
    assert sig.target_candle_open_server - sig.analysis_candle_open_server == 60
    assert sig.target_candle_open_utc == target_utc(view)
    assert sig.generated_at_utc.tzinfo is not None and sig.generated_at_local.tzinfo is not None
    assert sig.published_at_utc is not None and sig.published_at_utc >= sig.generated_at_utc
    assert sig.publication_latency_ms == pytest.approx(300.0, abs=0.1)
    assert 0.0 <= sig.signal_quality_score <= 1.0
    assert (
        sig.quality_components["historical_reliability"] is None
    )  # no validated stats => not invented
    assert sig.server_offset_seconds == OFFSET and sig.clock_status == "VERIFIED"
    assert SCORE_LABEL in sig.explanation and "stub trigger" in sig.explanation
    assert FilterLayer.PUBLICATION_GATE.value in sig.passed_filters and sig.rejected_filters == ()
    # every layer decision for the accepted candidate is recorded and passed
    rec = res.records[0]
    assert rec.accepted and rec.rejection_reasons == ()
    assert [d.layer for d in rec.decisions][:2] == [
        FilterLayer.DATA_INTEGRITY,
        FilterLayer.MARKET_REGIME,
    ]
    assert all(d.passed for d in rec.decisions)


def test_decisions_are_deterministic_and_the_id_depends_only_on_the_evidence_slot() -> None:
    engine, view, clock = stub_engine(make_stub(TC, CALL, 0.9))
    a = engine.analyze(engine_input(view)).signal
    clock.advance(0.2)
    b = engine.analyze(engine_input(view)).signal
    assert a is not None and b is not None
    assert a.signal_id == b.signal_id and a.evidence_fingerprint == b.evidence_fingerprint
    assert a.signal_quality_score == b.signal_quality_score


def test_two_independent_strategies_agreeing_score_higher_than_one() -> None:
    one, view, _ = stub_engine(make_stub(TC, CALL, 0.8))
    two, _, _ = stub_engine(make_stub(TC, CALL, 0.8), make_stub(VM, CALL, 0.8))
    s1 = one.analyze(engine_input(view)).signal
    s2 = two.analyze(engine_input(view)).signal
    assert s1 and s2 and s2.signal_quality_score > s1.signal_quality_score
    assert set(s2.contributing_strategies) == {TC, VM}
    assert s2.quality_components["independent_confirmation"] == 0.5


def test_quality_threshold_blocks_weak_candidates_and_keeps_the_diagnostics() -> None:
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.05))
    res = engine.analyze(engine_input(view))
    assert res.signal is None
    rec = res.records[0]
    assert not rec.accepted and rec.rejection_reasons[0].startswith("L10_publication_gate")
    assert "below the single-strategy threshold" in rec.rejection_reasons[0]
    assert (
        layers(res, TC)[FilterLayer.CONFLICT_RESOLUTION] is True
    )  # got that far, died at the gate
    assert res.reasons[0].startswith("NO SIGNAL") and "L10" in res.reasons[1]


def test_min_independent_strategies_setting_is_enforced() -> None:
    cfg = permissive_filters(min_independent_strategies=2)
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.95), cfg=cfg)
    res = engine.analyze(engine_input(view))
    assert (
        res.signal is None and "1 strategy module(s) agree" in res.records[0].rejection_reasons[0]
    )
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.95), make_stub(SL, CALL, 0.95), cfg=cfg)
    assert engine.analyze(engine_input(view)).signal is not None


# ---------------------------------------------------------------------------- L8 conflicts


def test_clearly_stronger_direction_wins_and_the_loser_is_kept_as_rejected() -> None:
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.98), make_stub(SL, PUT, 0.30))
    res = engine.analyze(engine_input(view))
    assert res.signal is not None and res.signal.direction is CALL
    by = {r.candidate.strategy_id: r for r in res.records}
    assert by[TC].accepted and not by[SL].accepted
    assert "outscored by CALL" in by[SL].rejection_reasons[0]
    assert (
        res.signal.quality_components["independent_confirmation"] == 0.0
    )  # lone voice, halved from 0


def test_unresolved_conflict_rejects_both_sides() -> None:
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.80), make_stub(SL, PUT, 0.80))
    res = engine.analyze(engine_input(view))
    assert res.signal is None
    assert len(res.records) == 2 and not any(r.accepted for r in res.records)
    assert all("unresolved conflict" in r.rejection_reasons[0] for r in res.records)
    assert "margin" in res.records[0].rejection_reasons[0]


def test_conflict_margin_setting_decides_what_is_unresolved() -> None:
    pair = (make_stub(TC, CALL, 0.90), make_stub(SL, PUT, 0.70))
    strict, view, _ = stub_engine(*pair, cfg=permissive_filters(min_conflict_margin=0.5))
    assert strict.analyze(engine_input(view)).signal is None
    loose, view, _ = stub_engine(*pair, cfg=permissive_filters(min_conflict_margin=0.02))
    res = loose.analyze(engine_input(view))
    assert res.signal is not None and res.signal.direction is CALL


def test_conflict_is_decided_by_group_score_not_by_vote_count() -> None:
    # two weak CALL modules against one strong PUT module: outnumbered, yet the PUT group scores higher
    cfg = permissive_filters(
        min_conflict_margin=0.01, min_quality_single=0.0, min_quality_multi=0.0
    )
    engine, view, _ = stub_engine(
        make_stub(TC, CALL, 0.30), make_stub(VM, CALL, 0.30), make_stub(SL, PUT, 0.99), cfg=cfg
    )
    res = engine.analyze(engine_input(view))
    assert res.signal is not None and res.signal.direction is PUT
    assert res.signal.contributing_strategies == (SL,)
    losers = [r for r in res.records if not r.accepted]
    assert {r.candidate.strategy_id for r in losers} == {TC, VM}
    assert all("outscored by PUT" in r.rejection_reasons[0] for r in losers)


# ---------------------------------------------------------------------------- L9 duplicates


def test_duplicate_for_the_same_symbol_and_target_candle_is_never_republished() -> None:
    class Ledger:
        def __init__(self) -> None:
            self.seen: set[tuple[str, int]] = set()

        def has_signal(self, symbol: str, target: int) -> bool:
            return (symbol, target) in self.seen

    ledger = Ledger()
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.95), ledger=ledger)
    first = engine.analyze(engine_input(view))
    assert first.signal is not None
    ledger.seen.add(("EURUSD", view.target_open))
    again = engine.analyze(engine_input(view))
    assert again.signal is None and "already exists" in again.records[0].rejection_reasons[0]
    other_symbol = engine.analyze(engine_input(view, symbol="GBPUSD"))
    assert other_symbol.signal is not None  # isolation between instruments


# ---------------------------------------------------------------------------- L10 timing gate


def test_late_signal_is_rejected_not_published_late() -> None:
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.95), delay_ms=3500.0)
    res = engine.analyze(engine_input(view))
    assert res.signal is None
    assert "late: 3500 ms after the target candle opened" in res.records[0].rejection_reasons[0]


def test_latency_limit_is_configurable_and_inclusive_of_the_boundary() -> None:
    cfg = permissive_filters(max_publication_latency_ms=1000)
    ok, view, _ = stub_engine(make_stub(TC, CALL, 0.95), cfg=cfg, delay_ms=900.0)
    assert ok.analyze(engine_input(view)).signal is not None
    late, view, _ = stub_engine(make_stub(TC, CALL, 0.95), cfg=cfg, delay_ms=1001.0)
    assert late.analyze(engine_input(view)).signal is None


def test_unverified_server_clock_blocks_publication_by_default() -> None:
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.95))
    res = engine.analyze(engine_input(view, offset=None, clock_status=ClockStatus.UNVERIFIED))
    assert res.signal is None and "not verified" in res.records[0].rejection_reasons[0]
    relaxed, view, _ = stub_engine(
        make_stub(TC, CALL, 0.95), cfg=permissive_filters(require_verified_clock=False)
    )
    ok = relaxed.analyze(engine_input(view, offset=None, clock_status=ClockStatus.UNVERIFIED))
    assert ok.signal is not None and ok.signal.target_candle_open_utc is None
    assert ok.signal.publication_latency_ms is None  # never invented when it cannot be measured


def test_excessive_clock_drift_always_blocks_even_when_verification_is_optional() -> None:
    engine, view, _ = stub_engine(
        make_stub(TC, CALL, 0.95), cfg=permissive_filters(require_verified_clock=False)
    )
    res = engine.analyze(engine_input(view, clock_status=ClockStatus.DRIFT_EXCESSIVE))
    assert res.signal is None and "drift is excessive" in res.records[0].rejection_reasons[0]
    warn = engine.analyze(engine_input(view, clock_status=ClockStatus.DRIFT_WARNING))
    assert warn.signal is not None  # a warning is shown but does not block


def test_decision_before_the_target_opens_is_flagged_as_clock_inconsistency() -> None:
    engine, view, clock = stub_engine(make_stub(TC, CALL, 0.95))
    clock.advance(-5.0)  # clock now 4.7 s BEFORE the candle we claim to be trading
    res = engine.analyze(engine_input(view))
    assert res.signal is None and "clock inconsistency" in res.records[0].rejection_reasons[0]


def test_slow_internal_pipeline_is_rejected_even_when_wall_clock_looks_fine() -> None:
    engine, view, clock = stub_engine(make_stub(TC, CALL, 0.95))
    detected = clock.now_utc().timestamp() - 4.0  # candle seen 4 s before the decision
    res = engine.analyze(engine_input(view, detected_ts=detected))
    assert (
        res.signal is None
        and "between detecting the new candle" in res.records[0].rejection_reasons[0]
    )


# ---------------------------------------------------------------------------- real strategies


def test_strategy_crash_is_contained_and_remaining_strategies_still_decide() -> None:
    class Boom(type(make_stub(VM, CALL, 0.5))):  # type: ignore[misc]
        def _evaluate(self, ctx):  # type: ignore[no-untyped-def]
            raise RuntimeError("bug")

    engine, view, _ = stub_engine(Boom(), make_stub(TC, CALL, 0.95))
    res = engine.analyze(engine_input(view))
    statuses = {e.strategy_id: e.status for e in res.evaluations}
    assert statuses[VM] is StrategyStatus.ERROR and statuses[TC] is StrategyStatus.TRIGGERED
    assert res.signal is not None and res.signal.contributing_strategies == (TC,)


def _scan(m1, *, step=1, start=None):  # type: ignore[no-untyped-def]
    mf = compute_market_features(m1, SETTINGS.features)
    runner = real_runner()
    out = []
    for i in range(start or SETTINGS.features.warmup_bars + 60, len(m1), step):
        view = mf.view_at(i)
        engine = make_engine(runner, clock=clock_at(view))
        out.append((i, view, engine.analyze(engine_input(view))))
    return out


def test_uptrend_produces_only_call_signals_and_downtrend_only_put() -> None:
    up = [r.signal for _, _, r in _scan(trending_with_pullbacks(1700, up=True)) if r.signal]
    down = [r.signal for _, _, r in _scan(trending_with_pullbacks(1700, up=False)) if r.signal]
    assert len(up) >= 5 and len(down) >= 5
    assert {s.direction for s in up} == {CALL} and {s.direction for s in down} == {PUT}
    for s in up + down:
        assert s.signal_quality_score >= min(
            SETTINGS.filters.min_quality_single, SETTINGS.filters.min_quality_multi
        )


def test_engine_stays_selective_on_noise_it_does_not_fire_every_minute() -> None:
    results = _scan(random_walk(2200, seed=11))
    bars = len(results)
    published = sum(1 for _, _, r in results if r.signal)
    with_candidates = sum(1 for _, _, r in results if r.records)
    assert published / bars < 0.08
    assert with_candidates / bars < 0.25
    assert collections.Counter(r.signal is None for _, _, r in results)[True] > 0.9 * bars


def test_every_rejected_candidate_explains_itself() -> None:
    rejected = 0
    for _, _, res in _scan(random_walk(2200, seed=5), step=1):
        for rec in res.records:
            if not rec.accepted:
                rejected += 1
                assert rec.rejection_reasons and all(": " in r for r in rec.rejection_reasons)
                failed = [d for d in rec.decisions if not d.passed]
                assert failed and failed[0].reason
    assert rejected > 20


def test_published_signals_never_depend_on_candles_after_the_decision_bar() -> None:
    m1 = random_walk(2200, seed=11)
    mf = compute_market_features(m1, SETTINGS.features)
    for i in range(SETTINGS.features.warmup_bars + 60, len(m1), 7):
        full = make_engine(clock=clock_at(mf.view_at(i))).analyze(engine_input(mf.view_at(i)))
        live_view = view_of(m1.slice(0, i + 1))
        live = make_engine(clock=clock_at(live_view)).analyze(engine_input(live_view))
        assert (full.signal is None) == (live.signal is None), i
        if full.signal and live.signal:
            assert full.signal.signal_id == live.signal.signal_id
            assert full.signal.signal_quality_score == live.signal.signal_quality_score
            assert full.signal.evidence_fingerprint == live.signal.evidence_fingerprint


def test_accepted_candidates_passed_every_layer_and_all_others_failed_one() -> None:
    seen_accepted = seen_rejected = 0
    for _, _, res in _scan(trending_with_pullbacks(1500, up=True)):
        sig = res.signal
        for rec in res.records:
            if rec.accepted:
                seen_accepted += 1
                assert sig is not None and rec.candidate.strategy_id in sig.contributing_strategies
                assert rec.candidate.direction is sig.direction
                assert all(d.passed for d in rec.decisions) and not rec.rejection_reasons
            else:
                seen_rejected += 1
                assert any(not d.passed for d in rec.decisions) and rec.rejection_reasons
    assert seen_accepted > 0 and seen_rejected > 0


def test_result_carries_timing_and_regime_for_diagnostics() -> None:
    engine, view, _ = stub_engine(make_stub(TC, CALL, 0.95))
    res = engine.analyze(engine_input(view))
    assert res.processing_ms >= 0.0 and res.target_open_server == view.target_open
    assert "VOL_" in res.regime_label or res.regime_label


def test_engine_input_is_immutable() -> None:
    inp = engine_input(view_of(base_series()))
    with pytest.raises(dataclasses.FrozenInstanceError):
        inp.symbol = "X"  # type: ignore[misc]
