"""TEST-ONLY helpers for the GUI tests: a stand-in engine, event factories and a ready-made window."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import AppPaths, AppSettings, SettingsStore
from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import (
    ClockStatus,
    ConnectionState,
    DataQualityStatus,
    Direction,
    EngineState,
    FilterLayer,
    HealthStatus,
    OutcomeResult,
    SetupStyle,
    StrategyId,
    StrategyStatus,
)
from binary_bot.core.events import (
    AnalysisCompleted,
    HealthReport,
    InstrumentSnapshot,
)
from binary_bot.core.models import (
    AnalysisTiming,
    CandidateRecord,
    DataRequirements,
    FilterDecision,
    StrategyCandidate,
    StrategyStateView,
)
from binary_bot.diagnostics.report import DiagnosticsInputs
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot
from binary_bot.market.candles import CandleArrays
from fixtures.clocks import ManualClock
from fixtures.diagnostics_inputs import make_inputs

SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")
NOW = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)


def make_connection(
    state: ConnectionState = ConnectionState.DISCONNECTED,
    detail: str = "",
    path: str | None = None,
    attempt: int = 0,
    notice: str = "",
) -> ConnectionSnapshot:
    return ConnectionSnapshot(
        state=state,
        reason=state.value.lower(),
        detail=detail,
        terminal_path=path,
        terminal=None,
        attempt=attempt,
        launched_by_us=False,
        reused_running_terminal=False,
        notice=notice,
    )


def make_snapshot(
    symbol: str = "EURUSD",
    *,
    bid: float | None = 1.08512,
    ask: float | None = 1.08519,
    digits: int = 5,
    phase: str = "NO_SIGNAL",
    regime: str = "RANGE",
    health: HealthStatus = HealthStatus.OK,
    data: DataQualityStatus = DataQualityStatus.OK,
    data_detail: str = "",
    health_detail: str = "Data healthy.",
    tick_age: float | None = 1.4,
    candle: datetime | None = NOW,
    broker: str | None = "EURUSDm",
) -> InstrumentSnapshot:
    return InstrumentSnapshot(
        symbol=symbol,
        broker_symbol=broker,
        bid=bid,
        ask=ask,
        digits=digits,
        regime_label=regime,
        last_closed_candle_utc=candle,
        last_closed_candle_server=None if candle is None else int(candle.timestamp()),
        tick_age_seconds=tick_age,
        data_status=data,
        data_status_detail=data_detail,
        analysis_state=phase,
        last_signal="none yet",
        health=health,
        health_detail=health_detail,
    )


STRATEGY_STATES = (
    StrategyStateView(
        StrategyId.STRUCTURE_LIQUIDITY, StrategyStatus.NO_SETUP, "no sweep in 5 bars"
    ),
    StrategyStateView(StrategyId.TREND_CONTINUATION, StrategyStatus.TRIGGERED, "M5 and M15 up"),
    StrategyStateView(StrategyId.VOLATILITY_MOMENTUM, StrategyStatus.NO_SETUP, "ROC too low"),
    StrategyStateView(StrategyId.ADVANCED_PRICE_ACTION, StrategyStatus.NO_SETUP, "no pattern"),
    StrategyStateView(StrategyId.STATISTICAL_REVERSION, StrategyStatus.VETOED, "trend veto"),
)


def make_analysis(
    symbol: str = "EURUSD",
    *,
    published: bool = False,
    direction: Direction | None = None,
    score: float | None = None,
    note: str = "L5_volatility_validation: spread too wide; L7_strategy_agreement: single strategy",
    headline: str = "L5_volatility_validation: spread too wide",
    blocked: bool = False,
    target_open_utc: datetime | None = NOW + timedelta(seconds=60),
    scheduler_delay_ms: float = 212.0,
    data_latency_ms: float | None = 340.0,
) -> AnalysisCompleted:
    timing = AnalysisTiming(
        candle_detected_utc=NOW,
        started_utc=NOW + timedelta(milliseconds=5),
        finished_utc=NOW + timedelta(milliseconds=43),
        scheduler_delay_ms=scheduler_delay_ms,
        processing_ms=38.0,
        data_latency_ms=data_latency_ms,
    )
    return AnalysisCompleted(
        symbol=symbol,
        candle_open_server=1_800_000_060,
        regime_label="RANGE",
        strategy_states=() if blocked else STRATEGY_STATES,
        candidates_total=0 if blocked else 2,
        rejected_count=0 if blocked else (0 if published else 2),
        published=published,
        timing=timing,
        note=note,
        headline=headline,
        direction=direction,
        quality_score=score,
        data_blocked=blocked,
        regime_detail="RANGE | VOL_NORMAL",
        regime_score=0.62,
        regime_reasons=("ADX 14 below 18", "efficiency ratio 0.12"),
        target_open_utc=target_open_utc,
    )


def make_health(**overrides: object) -> HealthReport:
    values: dict[str, object] = {
        "overall": HealthStatus.OK,
        "cpu_percent": 4.0,
        "rss_mb": 212.0,
        "thread_count": 14,
        "queue_depth": 0,
        "queue_capacity": 32,
        "mt5_response_ms": 7.2,
        "analysis_ms_p50": 41.0,
        "analysis_ms_p95": 88.0,
        "instruments": dict.fromkeys(SYMBOLS, HealthStatus.OK),
        "workers_alive": 6,
        "workers_expected": 6,
        "messages": (),
    }
    values.update(overrides)
    return HealthReport(**values)  # type: ignore[arg-type]


def make_clock_diag(
    status: ClockStatus = ClockStatus.VERIFIED, offset: int | None = 7200
) -> ClockDiagnostics:
    return ClockDiagnostics(
        status=status,
        server_offset_seconds=offset,
        skew_ms=140.0 if offset is not None else None,
        sample_count=22 if offset is not None else 0,
        local_utc=NOW,
        local_utc_offset=timedelta(hours=6),
        warnings=(),
    )


@dataclass
class StubEngine:
    """TEST DOUBLE of the live engine: fixed answers, and a record of what the GUI asked for."""

    state: EngineState = EngineState.RUNNING
    conn: ConnectionSnapshot = field(
        default_factory=lambda: make_connection(ConnectionState.CONNECTED)
    )
    snapshots: dict[str, InstrumentSnapshot] = field(default_factory=dict)
    health: HealthReport = field(default_factory=make_health)
    clock_diag: ClockDiagnostics = field(default_factory=make_clock_diag)
    started: int = 0
    stopped: int = 0
    retries: int = 0
    stop_raises: bool = False
    stop_threads: list[int] = field(default_factory=list)
    report_requests: list[tuple[str, int]] = field(default_factory=list)  # (mode, thread)
    report_raises: bool = False

    def start(self) -> None:
        self.started += 1

    def stop(self, timeout_s: float = 10.0) -> None:
        self.stopped += 1
        self.stop_threads.append(threading.get_ident())
        if self.stop_raises:
            raise RuntimeError("stop failed")

    def retry_connection(self) -> None:
        self.retries += 1

    def connection(self) -> ConnectionSnapshot:
        return self.conn

    def instrument_snapshots(self) -> Mapping[str, InstrumentSnapshot]:
        return self.snapshots

    def health_report(self) -> HealthReport:
        return self.health

    def clock_diagnostics(self) -> ClockDiagnostics:
        return self.clock_diag

    def candles(self, symbol: str) -> CandleArrays:
        return CandleArrays.empty()

    def diagnostics_inputs(
        self, *, mode: str, duration_s: float | None = None
    ) -> DiagnosticsInputs:
        self.report_requests.append((mode, threading.get_ident()))
        if self.report_raises:
            raise RuntimeError("the engine could not be read")
        return replace(make_inputs(), mode=mode, duration_s=duration_s)


@dataclass
class GuiEnv:
    ctx: object
    bus: EventBus
    engine: StubEngine
    clock: ManualClock
    db: Database
    paths: AppPaths
    store: SettingsStore
    data_dir: Path
    settings: AppSettings = field(default_factory=AppSettings)


def seed_signals(db: Database, now: datetime = NOW) -> dict[str, object]:
    """Store five signals (different pairs, directions, ages, strategies) and three proxy outcomes."""
    from binary_bot.core.models import SignalOutcome
    from binary_bot.infrastructure.database.repositories import SignalRepository
    from fixtures.factories import make_signal

    repo = SignalRepository(db)
    plan = (
        # key, symbol, direction, quality, age, strategies, regime, outcome
        ("s1", "EURUSD", Direction.CALL, 0.70, timedelta(minutes=10),
         (StrategyId.TREND_CONTINUATION,), "STRONG_UPTREND", OutcomeResult.WIN),
        ("s2", "GBPUSD", Direction.PUT, 0.64, timedelta(hours=2),
         (StrategyId.STRUCTURE_LIQUIDITY,), "RANGE", OutcomeResult.LOSS),
        ("s3", "USDJPY", Direction.CALL, 0.58, timedelta(days=3),
         (StrategyId.VOLATILITY_MOMENTUM,), "WEAK_TREND", None),
        ("s4", "AUDUSD", Direction.PUT, 0.80, timedelta(days=20),
         (StrategyId.STRUCTURE_LIQUIDITY, StrategyId.ADVANCED_PRICE_ACTION), "RANGE", OutcomeResult.TIE),
        ("s5", "EURUSD", Direction.PUT, 0.66, timedelta(days=40),
         (StrategyId.STATISTICAL_REVERSION,), "RANGE", OutcomeResult.UNRESOLVED),
    )  # fmt: skip
    out: dict[str, object] = {}
    for index, (key, symbol, direction, quality, age, strategies, regime, result) in enumerate(
        plan
    ):
        signal = make_signal(
            symbol=symbol,
            direction=direction,
            quality=quality,
            strategies=strategies,
            regime=regime,
            generated_at=now - age,
            target_server=1_800_000_000 + 60 * index,
            signal_id=f"BB1M-SEED-{key.upper()}-{symbol}",
            explanation=f"{key} explanation for {symbol}",
        )
        assert repo.insert(signal)
        out[key] = signal
        if result is not None:
            repo.save_outcome(
                SignalOutcome(
                    signal.signal_id,
                    result,
                    1.1 if result is not OutcomeResult.UNRESOLVED else None,
                    1.1005 if result is not OutcomeResult.UNRESOLVED else None,
                    now,
                    "proxy-mt5-bid-v1",
                )
            )
    return out


def make_rejected(
    symbol: str = "EURUSD",
    strategy: StrategyId = StrategyId.TREND_CONTINUATION,
    direction: Direction = Direction.CALL,
    target: int = 1_800_000_060,
    score: float = 0.55,
    reasons: tuple[str, ...] = ("L5_volatility_validation: spread too wide", "L7: single strategy"),
) -> CandidateRecord:
    """A candidate that the validation layers turned down (what the History/Live pages list)."""
    candidate = StrategyCandidate(
        strategy_id=strategy,
        symbol=symbol,
        direction=direction,
        evaluated_at_utc=NOW,
        target_candle_open_server=target,
        target_candle_open_utc=NOW,
        setup="pullback",
        style=SetupStyle.CONTINUATION,
        trigger_conditions=("a",),
        supporting_features={"adx": 25.0},
        invalidating_conditions=("b",),
        raw_score=score,
        data_requirements=DataRequirements(100),
        explanation="why",
    )
    decisions = (FilterDecision(FilterLayer.VOLATILITY_VALIDATION, False, 0.2, reasons[0]),)
    return CandidateRecord(candidate, decisions, False, reasons, {"regime": 0.8})
