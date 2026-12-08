"""Common strategy interface, scoring helpers and a fault-isolating runner.

Every strategy is an independent module that sees only a :class:`StrategyContext` (a causal market
view plus the regime) and returns a :class:`StrategyEvaluation`. Strategies never talk to each other;
combining them is the signal engine's job. A strategy can only produce a candidate when real,
finite features satisfy its explicit conditions - there is no fallback path that invents a signal.
"""

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from binary_bot.core.enums import Direction, SetupStyle, StrategyId, StrategyStatus
from binary_bot.core.exceptions import StrategyError
from binary_bot.core.models import (
    DataRequirements,
    RegimeAssessment,
    StrategyCandidate,
    StrategyEvaluation,
)
from binary_bot.market.features import MarketView

_log = logging.getLogger("binary_bot.strategies")


@dataclass(frozen=True, slots=True)
class StrategyContext:
    symbol: str
    view: MarketView
    regime: RegimeAssessment
    evaluated_at_utc: datetime
    target_open_utc: datetime | None = None
    spread_points: float | None = None
    pip_size: float | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    status: StrategyStatus
    reason: str
    candidate: StrategyCandidate | None = None


def finite(*values: float) -> bool:
    return all(math.isfinite(v) for v in values)


def clip01(x: float) -> float:
    """Clamp to [0, 1]; NaN maps to 0. Always returns a built-in float."""
    value = float(x)
    return 0.0 if value != value else min(1.0, max(0.0, value))


def ramp(x: float, lo: float, hi: float) -> float:
    """0 at/below `lo`, 1 at/above `hi`, linear in between."""
    if hi == lo:
        return 1.0 if x >= hi else 0.0
    return clip01((x - lo) / (hi - lo))


def peak(x: float, centre: float, half_width: float) -> float:
    """1 at `centre`, falling linearly to 0 at +-`half_width`."""
    return clip01(1.0 - abs(x - centre) / half_width) if half_width > 0 else 0.0


class ScoreBuilder:
    """Transparent weighted mean of named 0..1 components (kept for the explanation)."""

    def __init__(self) -> None:
        self._parts: list[tuple[str, float, float]] = []

    def add(self, name: str, value: float, weight: float = 1.0) -> ScoreBuilder:
        self._parts.append((name, clip01(value), weight))
        return self

    @property
    def score(self) -> float:
        total = sum(w for _, _, w in self._parts)
        return 0.0 if total <= 0 else sum(v * w for _, v, w in self._parts) / total

    @property
    def components(self) -> dict[str, float]:
        return {name: round(v, 4) for name, v, _ in self._parts}


class BaseStrategy(ABC):
    id: ClassVar[StrategyId]
    title: ClassVar[str]
    #: every setup name a strategy can emit, with its nature; undeclared setups are a bug (raises)
    setup_styles: ClassVar[Mapping[str, SetupStyle]]
    requirements: DataRequirements  # set per instance (depends on settings)

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    # -- template -------------------------------------------------------------
    def evaluate(self, ctx: StrategyContext) -> StrategyEvaluation:
        started = time.perf_counter_ns()

        def done(decision: Decision) -> StrategyEvaluation:
            return StrategyEvaluation(
                self.id,
                decision.status,
                decision.candidate,
                decision.reason,
                (time.perf_counter_ns() - started) // 1000,
            )

        if not self.enabled:
            return done(Decision(StrategyStatus.DISABLED, "disabled in settings"))
        req, v = self.requirements, ctx.view
        if len(v.m1) < req.min_m1 or len(v.m5) < req.min_m5 or len(v.m15) < req.min_m15:
            return done(
                Decision(
                    StrategyStatus.INSUFFICIENT_DATA,
                    f"needs M1>={req.min_m1}, M5>={req.min_m5}, M15>={req.min_m15} bars "
                    f"(have {len(v.m1)}/{len(v.m5)}/{len(v.m15)})",
                )
            )
        return done(self._evaluate(ctx))

    @abstractmethod
    def _evaluate(self, ctx: StrategyContext) -> Decision: ...

    # -- helpers for subclasses ------------------------------------------------
    @staticmethod
    def no_setup(reason: str) -> Decision:
        return Decision(StrategyStatus.NO_SETUP, reason)

    @staticmethod
    def vetoed(reason: str) -> Decision:
        return Decision(StrategyStatus.VETOED, reason)

    @staticmethod
    def insufficient(reason: str) -> Decision:
        return Decision(StrategyStatus.INSUFFICIENT_DATA, reason)

    def triggered(
        self,
        ctx: StrategyContext,
        direction: Direction,
        setup: str,
        triggers: Sequence[str],
        features: Mapping[str, float],
        invalidations: Sequence[str],
        raw_score: float,
        explanation: str,
    ) -> Decision:
        style = self.setup_styles.get(setup)
        if style is None:
            raise StrategyError(f"{self.id.value} emitted undeclared setup {setup!r}")
        candidate = StrategyCandidate(
            strategy_id=self.id,
            symbol=ctx.symbol,
            direction=direction,
            evaluated_at_utc=ctx.evaluated_at_utc,
            target_candle_open_server=ctx.view.target_open,
            target_candle_open_utc=ctx.target_open_utc,
            setup=setup,
            style=style,
            trigger_conditions=tuple(triggers),
            supporting_features={k: round(float(v), 6) for k, v in features.items()},
            invalidating_conditions=tuple(invalidations),
            raw_score=round(clip01(raw_score), 4),
            data_requirements=self.requirements,
            explanation=explanation,
        )
        return Decision(StrategyStatus.TRIGGERED, f"{setup} -> {direction.value}", candidate)


class StrategyRunner:
    """Runs strategies independently; one failing never affects the others or the application."""

    def __init__(self, strategies: Sequence[BaseStrategy]) -> None:
        self._strategies = tuple(strategies)

    @property
    def strategies(self) -> tuple[BaseStrategy, ...]:
        return self._strategies

    def run(self, ctx: StrategyContext) -> list[StrategyEvaluation]:
        out: list[StrategyEvaluation] = []
        for strategy in self._strategies:
            started = time.perf_counter_ns()
            try:
                out.append(strategy.evaluate(ctx))
            except Exception as exc:
                _log.exception("strategy %s failed", strategy.id.value)
                out.append(
                    StrategyEvaluation(
                        strategy.id,
                        StrategyStatus.ERROR,
                        None,
                        f"{type(exc).__name__}: {exc}",
                        (time.perf_counter_ns() - started) // 1000,
                    )
                )
        return out
