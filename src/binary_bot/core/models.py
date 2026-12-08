"""Strongly typed domain models.

Market-data containers are lightweight frozen dataclasses. The published :class:`Signal` is a
validated, immutable pydantic model because it crosses persistence and UI boundaries.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from binary_bot.core.enums import (
    Direction,
    FilterLayer,
    OutcomeResult,
    ScoreType,
    SetupStyle,
    SignalStatus,
    StrategyId,
    StrategyStatus,
    TrendRegime,
    VolatilityLevel,
    VolatilityTrend,
)

# --------------------------------------------------------------------------- market data


@dataclass(frozen=True, slots=True)
class Candle:
    """One OHLC bar. `time` is the MT5 bar-open timestamp (server epoch seconds)."""

    time: int
    open: float
    high: float
    low: float
    close: float
    tick_volume: float = 0.0
    spread: float = 0.0


@dataclass(frozen=True, slots=True)
class TickSnapshot:
    server_time_s: float
    bid: float
    ask: float
    received_utc: datetime
    received_monotonic: float
    changed: bool


@dataclass(frozen=True, slots=True)
class SymbolSpec:
    """Verified mapping of a logical instrument to a broker symbol."""

    logical: str
    broker_symbol: str
    digits: int
    point: float
    base_currency: str
    quote_currency: str
    trade_mode: int
    visible: bool
    path: str = ""

    @property
    def pip_size(self) -> float:
        """Conventional pip: 10 points on 3/5-digit quotes, else 1 point."""
        return self.point * (10 if self.digits in (3, 5) else 1)


@dataclass(frozen=True, slots=True)
class DataRequirements:
    min_m1: int
    min_m5: int = 0
    min_m15: int = 0


# --------------------------------------------------------------------------- regime


@dataclass(frozen=True, slots=True)
class RegimeAssessment:
    """Explainable regime classification with its quantitative evidence."""

    trend: TrendRegime
    direction: int  # +1 up, -1 down, 0 none
    trend_score: float
    volatility: VolatilityLevel
    volatility_trend: VolatilityTrend
    unstable: bool
    score: float
    evidence: Mapping[str, float]
    reasons: tuple[str, ...]

    @property
    def label(self) -> str:
        if self.unstable:
            return "UNSTABLE"
        return self.trend.value

    @property
    def detail_label(self) -> str:
        tags = [self.label]
        if self.volatility is not VolatilityLevel.UNKNOWN:
            tags.append(f"VOL_{self.volatility.value}")
        if self.volatility_trend not in (VolatilityTrend.UNKNOWN, VolatilityTrend.STABLE):
            tags.append(self.volatility_trend.value)
        return " | ".join(tags)


# --------------------------------------------------------------------------- strategies


@dataclass(frozen=True, slots=True)
class StrategyCandidate:
    strategy_id: StrategyId
    symbol: str
    direction: Direction
    evaluated_at_utc: datetime
    target_candle_open_server: int
    target_candle_open_utc: datetime | None
    setup: str
    style: SetupStyle
    trigger_conditions: tuple[str, ...]
    supporting_features: Mapping[str, float]
    invalidating_conditions: tuple[str, ...]
    raw_score: float
    data_requirements: DataRequirements
    explanation: str


@dataclass(frozen=True, slots=True)
class StrategyEvaluation:
    strategy_id: StrategyId
    status: StrategyStatus
    candidate: StrategyCandidate | None
    reason: str
    duration_us: int = 0


@dataclass(frozen=True, slots=True)
class FilterDecision:
    layer: FilterLayer
    passed: bool
    score: float | None
    reason: str
    details: Mapping[str, float | str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CandidateRecord:
    """A strategy candidate together with every validation decision applied to it."""

    candidate: StrategyCandidate
    decisions: tuple[FilterDecision, ...]
    accepted: bool
    rejection_reasons: tuple[str, ...]
    component_scores: Mapping[str, float | None] = field(default_factory=dict)


# --------------------------------------------------------------------------- signals


class Signal(BaseModel):
    """A validated, published signal. Only produced by the signal engine's publication gate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    signal_id: str = Field(min_length=8)
    symbol: str
    broker_symbol: str
    direction: Direction
    timeframe: Literal["M1"] = "M1"
    expiry_seconds: int = Field(default=60, ge=1)
    generated_at_utc: AwareDatetime
    generated_at_local: AwareDatetime
    published_at_utc: AwareDatetime | None = None
    target_candle_open_utc: AwareDatetime | None
    target_candle_open_server: int
    analysis_candle_open_server: int
    data_timestamp: AwareDatetime | None
    publication_latency_ms: float | None
    signal_quality_score: float = Field(ge=0.0, le=1.0)
    score_type: ScoreType = ScoreType.SIGNAL_QUALITY_NOT_WIN_PROBABILITY
    contributing_strategies: tuple[StrategyId, ...] = Field(min_length=1)
    passed_filters: tuple[str, ...]
    rejected_filters: tuple[str, ...]
    market_regime: str
    explanation: str
    status: SignalStatus = SignalStatus.PUBLISHED
    quality_components: Mapping[str, float | None] = Field(default_factory=dict)
    evidence_fingerprint: str = ""
    server_offset_seconds: int | None = None
    clock_status: str = "UNVERIFIED"
    candidate_created_at_utc: AwareDatetime | None = None
    validated_at_utc: AwareDatetime | None = None

    @field_validator("symbol")
    @classmethod
    def _symbol_upper(cls, value: str) -> str:
        return value.upper()


@dataclass(frozen=True, slots=True)
class SignalOutcome:
    signal_id: str
    result: OutcomeResult
    entry_price: float | None
    expiry_price: float | None
    resolved_at_utc: datetime
    model: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisTiming:
    """Observed (never invented) timing of one analysis run."""

    candle_detected_utc: datetime
    started_utc: datetime
    finished_utc: datetime
    scheduler_delay_ms: float
    processing_ms: float
    data_latency_ms: float | None


@dataclass(frozen=True, slots=True)
class StrategyStateView:
    strategy_id: StrategyId
    status: StrategyStatus
    reason: str


__all__ = [
    "AnalysisTiming",
    "CandidateRecord",
    "Candle",
    "DataRequirements",
    "FilterDecision",
    "OutcomeResult",
    "RegimeAssessment",
    "Signal",
    "SignalOutcome",
    "StrategyCandidate",
    "StrategyEvaluation",
    "StrategyStateView",
    "StrategyStatus",
    "SymbolSpec",
    "TickSnapshot",
]
