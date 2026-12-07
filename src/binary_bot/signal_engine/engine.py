"""The ten-layer signal engine.

    L1  data integrity            (instrument level; critical failure disables publishing)
    L2  market regime             \\
    L3  structural confirmation    |
    L4  momentum confirmation      |  per candidate, all evaluated so diagnostics are complete
    L5  volatility validation      |
    L6  candle quality            /
    L7  strategy agreement        (independent modules per direction)
    L8  conflict resolution       (objective margin rule; unresolved => reject both)
    L9  duplicate prevention      (one signal per symbol and target candle)
    L10 publication gate          (quality threshold, verified clock, latency)

The engine never invents a candidate: with no valid, fully validated setup the result is NO SIGNAL.
Every rejected candidate is returned with the decisions that rejected it (and later persisted).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from binary_bot.configuration.settings import FilterSettings
from binary_bot.core.clock import Clock
from binary_bot.core.enums import (
    SCORE_LABEL,
    ClockStatus,
    Direction,
    FilterLayer,
    ScoreType,
    SignalStatus,
    StrategyStatus,
)
from binary_bot.core.models import (
    CandidateRecord,
    FilterDecision,
    Signal,
    StrategyCandidate,
    StrategyEvaluation,
)
from binary_bot.signal_engine.layers import (
    LayerOutcome,
    layer_candle,
    layer_momentum,
    layer_regime,
    layer_structure,
    layer_volatility,
)
from binary_bot.signal_engine.scoring import (
    confirmation_component,
    evidence_fingerprint,
    quality_score,
    signal_id,
)
from binary_bot.signal_engine.types import (
    EmptyLedger,
    EngineInput,
    EngineResult,
    NullReliability,
    ReliabilityProvider,
    SignalLedger,
)
from binary_bot.strategies.base import StrategyContext, StrategyRunner

_log = logging.getLogger("binary_bot.signal_engine")
_EARLY_TOLERANCE_MS = 1000.0  # a signal may not be released more than this before the target opens
_VERIFIED = (ClockStatus.VERIFIED, ClockStatus.DRIFT_WARNING)


@dataclass(slots=True)
class _Work:
    cand: StrategyCandidate
    decisions: list[FilterDecision] = field(default_factory=list)
    components: dict[str, float | None] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    def add(self, outcome: LayerOutcome, key: str) -> None:
        self.decisions.append(outcome.decision)
        self.components[key] = outcome.component
        if not outcome.decision.passed:
            self.failures.append(f"{outcome.decision.layer.value}: {outcome.decision.reason}")

    def reject(self, layer: FilterLayer, reason: str, score: float | None = None) -> None:
        self.decisions.append(FilterDecision(layer, False, score, reason))
        self.failures.append(f"{layer.value}: {reason}")

    def accept(self, layer: FilterLayer, reason: str, score: float | None = None) -> None:
        self.decisions.append(FilterDecision(layer, True, score, reason))


@dataclass(frozen=True, slots=True)
class _Group:
    direction: Direction
    members: tuple[_Work, ...]
    components: Mapping[str, float | None]
    score: float


def _mean(values: Sequence[float | None]) -> float | None:
    real = [v for v in values if v is not None]
    return sum(real) / len(real) if real else None


class SignalEngine:
    def __init__(
        self,
        cfg: FilterSettings,
        runner: StrategyRunner,
        clock: Clock,
        ledger: SignalLedger | None = None,
        reliability: ReliabilityProvider | None = None,
    ) -> None:
        self._cfg = cfg
        self._runner = runner
        self._clock = clock
        self._ledger = ledger or EmptyLedger()
        self._reliability = reliability or NullReliability()

    # ------------------------------------------------------------------ public
    def analyze(self, inp: EngineInput) -> EngineResult:
        started = time.perf_counter()
        generated = self._clock.now_utc()
        target = inp.view.target_open
        label = inp.regime.detail_label

        def finish(
            signal: Signal | None,
            records: Sequence[CandidateRecord],
            evals: Sequence[StrategyEvaluation],
            reasons: Sequence[str],
        ) -> EngineResult:
            return EngineResult(
                inp.symbol,
                target,
                signal,
                tuple(records),
                tuple(evals),
                tuple(reasons),
                (time.perf_counter() - started) * 1000.0,
                label,
            )

        # ---- L1: a critical data-integrity failure disables everything downstream
        if not inp.data_quality.usable:
            return finish(
                None,
                (),
                (),
                (
                    f"{FilterLayer.DATA_INTEGRITY.value}: {inp.data_quality.status.value} - "
                    f"{inp.data_quality.detail}",
                ),
            )

        target_utc = self._server_to_utc(target, inp.server_offset_seconds)
        ctx = StrategyContext(inp.symbol, inp.view, inp.regime, generated, target_utc)
        evals = self._runner.run(ctx)
        candidates = [e.candidate for e in evals if e.candidate is not None]
        if not candidates:
            return finish(None, (), evals, self._no_candidate_reasons(evals))

        l1 = FilterDecision(
            FilterLayer.DATA_INTEGRITY, True, 1.0, inp.data_quality.detail,
            {"bars": float(inp.data_quality.bar_count)},
        )  # fmt: skip
        vol = layer_volatility(inp.view, self._cfg, inp.spread_price)  # candidate independent
        works = [self._evaluate_candidate(inp, c, l1, vol) for c in candidates]

        survivors = [w for w in works if not w.failures]
        groups = self._layer7_agreement(inp, survivors)
        winner = self._layer8_conflict(groups)
        signal: Signal | None = None
        if winner is not None:
            winner = self._layer9_duplicates(inp, winner)
        if winner is not None:
            signal = self._layer10_publish(inp, winner, generated, target_utc)

        records = [self._record(w, signal) for w in works]
        reasons = self._reasons(signal, works)
        return finish(signal, records, evals, reasons)

    # ------------------------------------------------------------------ L2-L6
    def _evaluate_candidate(
        self, inp: EngineInput, cand: StrategyCandidate, l1: FilterDecision, vol: LayerOutcome
    ) -> _Work:
        work = _Work(cand)
        work.decisions.append(l1)
        work.add(layer_regime(inp.regime, cand, self._cfg), "regime_compatibility")
        work.add(layer_structure(inp.view, cand, self._cfg), "structural_alignment")
        work.add(layer_momentum(inp.view, cand, self._cfg), "momentum_strength")
        work.add(vol, "volatility_suitability")
        work.add(layer_candle(inp.view, cand, self._cfg), "candle_quality")
        work.components["strategy_validation"] = cand.raw_score
        return work

    # ------------------------------------------------------------------ L7
    def _layer7_agreement(self, inp: EngineInput, survivors: Sequence[_Work]) -> list[_Group]:
        groups: list[_Group] = []
        by_dir: dict[Direction, list[_Work]] = {Direction.CALL: [], Direction.PUT: []}
        for w in survivors:
            by_dir[w.cand.direction].append(w)
        for direction, members in by_dir.items():
            if not members:
                continue
            n = len({m.cand.strategy_id for m in members})
            names = ", ".join(sorted(m.cand.strategy_id.value for m in members))
            if n < self._cfg.min_independent_strategies:
                for m in members:
                    m.reject(
                        FilterLayer.STRATEGY_AGREEMENT,
                        f"{n} strategy module(s) agree on {direction.value}; "
                        f"{self._cfg.min_independent_strategies} required",
                    )
                continue
            for m in members:
                m.accept(
                    FilterLayer.STRATEGY_AGREEMENT,
                    f"{n} independent strategy module(s) agree on {direction.value}: {names}",
                    float(n),
                )
            opposing = len(by_dir[direction.opposite])
            groups.append(self._group(inp, direction, members, opposing))
        return groups

    def _group(
        self, inp: EngineInput, direction: Direction, members: Sequence[_Work], n_oppose: int
    ) -> _Group:
        comps: dict[str, float | None] = {
            "strategy_validation": max(m.cand.raw_score for m in members),
            "structural_alignment": _mean(
                [m.components.get("structural_alignment") for m in members]
            ),
            "momentum_strength": _mean([m.components.get("momentum_strength") for m in members]),
            "regime_compatibility": _mean(
                [m.components.get("regime_compatibility") for m in members]
            ),
            "volatility_suitability": _mean(
                [m.components.get("volatility_suitability") for m in members]
            ),
            "candle_quality": _mean([m.components.get("candle_quality") for m in members]),
            "independent_confirmation": confirmation_component(len(members), n_oppose),
            "historical_reliability": _mean(
                [
                    self._reliability.reliability(m.cand.strategy_id, inp.regime.label)
                    for m in members
                ]
            ),
        }
        score, _ = quality_score(comps, self._cfg.weights)
        return _Group(direction, tuple(members), comps, score)

    # ------------------------------------------------------------------ L8
    def _layer8_conflict(self, groups: Sequence[_Group]) -> _Group | None:
        layer = FilterLayer.CONFLICT_RESOLUTION
        if not groups:
            return None
        if len(groups) == 1:
            g = groups[0]
            for m in g.members:
                m.accept(layer, "no validated candidate in the opposite direction", g.score)
            return g
        ranked = sorted(groups, key=lambda g: g.score, reverse=True)
        top, other = ranked[0], ranked[1]
        margin = top.score - other.score
        if margin < self._cfg.min_conflict_margin:
            reason = (
                f"unresolved conflict: {top.direction.value} {top.score:.2f} vs "
                f"{other.direction.value} {other.score:.2f} (margin {margin:.2f} < "
                f"{self._cfg.min_conflict_margin:g})"
            )
            for g in groups:
                for m in g.members:
                    m.reject(layer, reason, g.score)
            return None
        for m in other.members:
            m.reject(
                layer,
                f"outscored by {top.direction.value} ({top.score:.2f} vs {other.score:.2f}, "
                f"margin {margin:.2f})",
                other.score,
            )
        for m in top.members:
            m.accept(
                layer,
                f"{top.direction.value} outscored {other.direction.value} "
                f"({top.score:.2f} vs {other.score:.2f}, margin {margin:.2f} >= "
                f"{self._cfg.min_conflict_margin:g})",
                top.score,
            )
        return top

    # ------------------------------------------------------------------ L9
    def _layer9_duplicates(self, inp: EngineInput, group: _Group) -> _Group | None:
        layer = FilterLayer.DUPLICATE_PREVENTION
        target = inp.view.target_open
        if self._ledger.has_signal(inp.symbol, target):
            for m in group.members:
                m.reject(
                    layer, f"a signal for {inp.symbol} / target candle {target} already exists"
                )
            return None
        for m in group.members:
            m.accept(layer, "no earlier signal for this symbol and target candle")
        return group

    # ------------------------------------------------------------------ L10
    def _layer10_publish(
        self, inp: EngineInput, group: _Group, generated: datetime, target_utc: datetime | None
    ) -> Signal | None:
        layer = FilterLayer.PUBLICATION_GATE
        cfg = self._cfg
        now = self._clock.now_utc()
        n = len(group.members)
        threshold = cfg.min_quality_multi if n >= 2 else cfg.min_quality_single
        problems: list[str] = []
        if group.score < threshold:
            problems.append(
                f"quality {group.score:.2f} below the {'multi' if n >= 2 else 'single'}-strategy "
                f"threshold {threshold:.2f}"
            )
        if inp.clock_status is ClockStatus.DRIFT_EXCESSIVE:
            problems.append("PC clock drift is excessive; timing cannot be trusted")
        elif cfg.require_verified_clock and inp.clock_status not in _VERIFIED:
            problems.append(f"clock synchronisation {inp.clock_status.value}: not verified")
        latency_ms: float | None = None
        if target_utc is not None:
            latency_ms = (now - target_utc).total_seconds() * 1000.0
            if latency_ms > cfg.max_publication_latency_ms:
                problems.append(
                    f"late: {latency_ms:.0f} ms after the target candle opened "
                    f"(limit {cfg.max_publication_latency_ms} ms)"
                )
            elif latency_ms < -_EARLY_TOLERANCE_MS:
                problems.append(
                    f"clock inconsistency: decision {-latency_ms:.0f} ms BEFORE the target candle "
                    "opens, which is impossible for a closed candle"
                )
        if inp.candle_detected_utc_ts is not None:
            internal = (now.timestamp() - inp.candle_detected_utc_ts) * 1000.0
            if internal > cfg.max_publication_latency_ms:
                problems.append(
                    f"late: {internal:.0f} ms between detecting the new candle and the decision "
                    f"(limit {cfg.max_publication_latency_ms} ms)"
                )
        if problems:
            reason = "; ".join(problems)
            for m in group.members:
                m.reject(layer, reason, group.score)
            return None
        for m in group.members:
            m.accept(
                layer,
                f"quality {group.score:.2f} >= {threshold:.2f}"
                + (f", {latency_ms:.0f} ms after target open" if latency_ms is not None else ""),
                group.score,
            )
        return self._build_signal(inp, group, generated, now, target_utc, latency_ms)

    def _build_signal(
        self,
        inp: EngineInput,
        group: _Group,
        generated: datetime,
        now: datetime,
        target_utc: datetime | None,
        latency_ms: float | None,
    ) -> Signal:
        members = sorted(group.members, key=lambda m: m.cand.strategy_id.value)
        cands = [m.cand for m in members]
        target = inp.view.target_open
        last_open = inp.view.last_closed_open
        data_ts = self._server_to_utc(last_open, inp.server_offset_seconds)
        passed = tuple(
            dict.fromkeys(d.layer.value for m in members for d in m.decisions if d.passed)
        )
        components = {k: (None if v is None else round(v, 4)) for k, v in group.components.items()}
        return Signal(
            signal_id=signal_id(inp.symbol, target, group.direction),
            symbol=inp.symbol,
            broker_symbol=inp.broker_symbol,
            direction=group.direction,
            generated_at_utc=generated,
            generated_at_local=generated.astimezone(),
            published_at_utc=now,
            target_candle_open_utc=target_utc,
            target_candle_open_server=target,
            analysis_candle_open_server=last_open,
            data_timestamp=data_ts,
            publication_latency_ms=None if latency_ms is None else round(latency_ms, 1),
            signal_quality_score=round(group.score, 4),
            score_type=ScoreType.SIGNAL_QUALITY_NOT_WIN_PROBABILITY,
            contributing_strategies=tuple(c.strategy_id for c in cands),
            passed_filters=passed,
            rejected_filters=(),
            market_regime=inp.regime.detail_label,
            explanation=self._explain(inp, group, cands, target_utc),
            status=SignalStatus.PUBLISHED,
            quality_components=components,
            evidence_fingerprint=evidence_fingerprint(cands),
            server_offset_seconds=inp.server_offset_seconds,
            clock_status=inp.clock_status.value,
            candidate_created_at_utc=min(c.evaluated_at_utc for c in cands),
            validated_at_utc=now,
        )

    # ------------------------------------------------------------------ output helpers
    @staticmethod
    def _server_to_utc(server_epoch: int, offset: int | None) -> datetime | None:
        if offset is None:
            return None
        return datetime.fromtimestamp(server_epoch - offset, tz=UTC)

    @staticmethod
    def _explain(
        inp: EngineInput,
        group: _Group,
        cands: Sequence[StrategyCandidate],
        target_utc: datetime | None,
    ) -> str:
        when = (
            f"target candle opens {target_utc:%H:%M:%S} UTC"
            if target_utc
            else "target candle = next M1 bar"
        )
        lines = [f"{group.direction.value} {inp.symbol}, 1-minute expiry ({when})."]
        for c in cands:
            lines.append(f"- {c.strategy_id.value} / {c.setup}: {c.explanation}")
            lines.extend(f"    - {t}" for t in c.trigger_conditions)
        lines.append(f"Regime: {inp.regime.detail_label}. {' '.join(inp.regime.reasons[:1])}")
        lines.append(f"{SCORE_LABEL}: {group.score:.2f}.")
        return "\n".join(lines)

    @staticmethod
    def _record(w: _Work, signal: Signal | None) -> CandidateRecord:
        accepted = (
            not w.failures
            and signal is not None
            and w.cand.direction is signal.direction
            and w.cand.strategy_id in signal.contributing_strategies
        )
        scores: dict[str, float | None] = {"raw_score": w.cand.raw_score}
        scores.update({k: (None if v is None else round(v, 4)) for k, v in w.components.items()})
        return CandidateRecord(w.cand, tuple(w.decisions), accepted, tuple(w.failures), scores)

    @staticmethod
    def _no_candidate_reasons(evals: Sequence[StrategyEvaluation]) -> tuple[str, ...]:
        head = "NO SIGNAL: no strategy found a valid setup on the last closed candle"
        lines = [head]
        for e in evals:
            if e.status in (StrategyStatus.DISABLED,):
                continue
            lines.append(f"{e.strategy_id.value}: {e.status.value} - {e.reason}")
        return tuple(lines)

    @staticmethod
    def _reasons(signal: Signal | None, works: Sequence[_Work]) -> tuple[str, ...]:
        if signal is not None:
            return ()
        lines = [f"NO SIGNAL: {len(works)} candidate(s) generated but none passed validation"]
        for w in works:
            first = w.failures[0] if w.failures else "rejected"
            lines.append(
                f"{w.cand.strategy_id.value} {w.cand.direction.value} ({w.cand.setup}): {first}"
            )
        return tuple(lines)
