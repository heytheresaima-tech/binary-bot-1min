"""Inputs, outputs and ports of the signal engine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from binary_bot.core.enums import ClockStatus, StrategyId
from binary_bot.core.models import (
    CandidateRecord,
    RegimeAssessment,
    Signal,
    StrategyEvaluation,
)
from binary_bot.market.data_quality import DataQualityReport
from binary_bot.market.features import MarketView


@dataclass(frozen=True, slots=True)
class EngineInput:
    """Everything the engine may know at the decision time (all causal)."""

    symbol: str
    broker_symbol: str
    view: MarketView
    regime: RegimeAssessment
    data_quality: DataQualityReport
    server_offset_seconds: int | None  # None => server->UTC mapping not verified
    clock_status: ClockStatus
    spread_price: float | None = None  # ask - bid in price units, if known
    candle_detected_utc_ts: float | None = None  # POSIX seconds when the new candle was first seen


@dataclass(frozen=True, slots=True)
class EngineResult:
    symbol: str
    target_open_server: int | None
    signal: Signal | None
    records: tuple[CandidateRecord, ...]
    evaluations: tuple[StrategyEvaluation, ...]
    reasons: tuple[str, ...]  # why there is no signal (or notes for a published one)
    processing_ms: float
    regime_label: str

    @property
    def is_signal(self) -> bool:
        return self.signal is not None


class SignalLedger(Protocol):
    """Read access to already published signals (Layer 9)."""

    def has_signal(self, symbol: str, target_candle_open_server: int) -> bool: ...


class ReliabilityProvider(Protocol):
    """Historical reliability of a (strategy, regime) pair from *independently validated* data.

    Return ``None`` when there is no out-of-sample evidence; the quality model then simply leaves the
    component out instead of inventing a number.
    """

    def reliability(self, strategy_id: StrategyId, regime_label: str) -> float | None: ...


class NullReliability:
    def reliability(self, strategy_id: StrategyId, regime_label: str) -> float | None:
        return None


class EmptyLedger:
    def has_signal(self, symbol: str, target_candle_open_server: int) -> bool:
        return False


QualityComponents = Mapping[str, float | None]
