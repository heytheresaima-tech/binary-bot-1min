"""TEST-ONLY factories for domain objects."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from binary_bot.core.enums import Direction, ScoreType, SignalStatus, StrategyId
from binary_bot.core.models import Signal


def make_signal(
    *,
    symbol: str = "EURUSD",
    direction: Direction = Direction.CALL,
    target_server: int = 1_800_000_060,
    generated_at: datetime | None = None,
    quality: float = 0.7,
    strategies: tuple[StrategyId, ...] = (StrategyId.TREND_CONTINUATION,),
    regime: str = "STRONG_UPTREND",
    signal_id: str | None = None,
    explanation: str = "test explanation",
) -> Signal:
    generated_at = generated_at or datetime(2026, 12, 7, 10, 0, 1, tzinfo=UTC)
    return Signal(
        signal_id=signal_id or f"BB1-{symbol}-{target_server}-{direction.value}",
        symbol=symbol,
        broker_symbol=symbol + "m",
        direction=direction,
        generated_at_utc=generated_at,
        generated_at_local=generated_at.astimezone(),
        published_at_utc=generated_at + timedelta(milliseconds=50),
        target_candle_open_utc=generated_at.replace(microsecond=0),
        target_candle_open_server=target_server,
        analysis_candle_open_server=target_server - 60,
        data_timestamp=generated_at,
        publication_latency_ms=350.0,
        signal_quality_score=quality,
        score_type=ScoreType.SIGNAL_QUALITY_NOT_WIN_PROBABILITY,
        contributing_strategies=strategies,
        passed_filters=("L1_data_integrity", "L2_market_regime"),
        rejected_filters=(),
        market_regime=regime,
        explanation=explanation,
        status=SignalStatus.PUBLISHED,
        quality_components={"strategy_validation": 0.6, "historical_reliability": None},
        evidence_fingerprint="abc123",
        server_offset_seconds=7200,
        clock_status="VERIFIED",
    )
