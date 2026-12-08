"""Event types published on the in-process event bus (see application.event_bus)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import (
    ConnectionState,
    DataQualityStatus,
    Direction,
    EngineState,
    HealthStatus,
)
from binary_bot.core.models import AnalysisTiming, Signal, SignalOutcome, StrategyStateView


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    timestamp_utc: datetime = field(default_factory=_now)


@dataclass(frozen=True, slots=True, kw_only=True)
class ConnectionStateChanged(Event):
    old: ConnectionState
    new: ConnectionState
    reason: str
    detail: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class ClockDiagnosticsUpdated(Event):
    diagnostics: ClockDiagnostics


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentSnapshot:
    symbol: str
    broker_symbol: str | None
    bid: float | None
    ask: float | None
    digits: int
    regime_label: str
    last_closed_candle_utc: datetime | None
    last_closed_candle_server: int | None
    tick_age_seconds: float | None
    data_status: DataQualityStatus
    data_status_detail: str
    analysis_state: str
    last_signal: str
    health: HealthStatus
    health_detail: str


@dataclass(frozen=True, slots=True, kw_only=True)
class InstrumentStatusUpdated(Event):
    snapshot: InstrumentSnapshot


@dataclass(frozen=True, slots=True, kw_only=True)
class AnalysisCompleted(Event):
    symbol: str
    candle_open_server: int
    regime_label: str
    strategy_states: tuple[StrategyStateView, ...]
    candidates_total: int
    rejected_count: int
    published: bool
    timing: AnalysisTiming
    note: str = ""
    #: one line for the instrument card ("NO SIGNAL: ..." or the signal summary)
    headline: str = ""
    direction: Direction | None = None  # set only when a signal was published
    data_blocked: bool = False  # layer 1 refused the data, so no strategy was consulted
    quality_score: float | None = None
    regime_detail: str = ""
    regime_score: float | None = None
    regime_reasons: tuple[str, ...] = ()
    #: UTC time of the analysed (target) candle; None while the server clock is unverified
    target_open_utc: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SignalPublished(Event):
    signal: Signal


@dataclass(frozen=True, slots=True, kw_only=True)
class SignalOutcomeResolved(Event):
    outcome: SignalOutcome
    symbol: str


@dataclass(frozen=True, slots=True, kw_only=True)
class HealthReport:
    overall: HealthStatus
    cpu_percent: float
    rss_mb: float
    thread_count: int
    queue_depth: int
    queue_capacity: int
    mt5_response_ms: float | None
    analysis_ms_p50: float | None
    analysis_ms_p95: float | None
    instruments: dict[str, HealthStatus]
    workers_alive: int
    workers_expected: int
    messages: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class HealthReportUpdated(Event):
    report: HealthReport


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineStateChanged(Event):
    old: EngineState
    new: EngineState
    message: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class StartupProgress(Event):
    step_index: int
    step_total: int
    step_name: str
    status: str  # RUNNING | OK | FAILED | SKIPPED
    detail: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class ErrorOccurred(Event):
    source: str
    message: str
    symbol: str | None = None
    fatal: bool = False
