"""TEST-ONLY helpers for signal-engine tests. Never imported by production code."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from binary_bot.configuration.settings import AppSettings, FilterSettings
from binary_bot.core.enums import (
    ClockStatus,
    DataQualityStatus,
    Direction,
    SetupStyle,
    StrategyId,
    StrategyStatus,
)
from binary_bot.core.models import DataRequirements, StrategyCandidate
from binary_bot.market.data_quality import DataQualityReport
from binary_bot.market.features import MarketView
from binary_bot.signal_engine.engine import SignalEngine
from binary_bot.signal_engine.types import EngineInput
from binary_bot.strategies.base import BaseStrategy, Decision, StrategyContext, StrategyRunner
from binary_bot.strategies.regime import classify_regime
from binary_bot.strategies.registry import build_runner
from fixtures.clocks import ManualClock

SETTINGS = AppSettings()
OFFSET = 7200  # server = UTC + 2 h in these tests (a *test input*; production measures it)


def permissive_filters(**overrides: object) -> FilterSettings:
    """Opens the per-candidate gates (L2-L6) so tests can exercise L7-L10 in isolation."""
    base = {
        "min_regime_compatibility": 0.0,
        "min_structural_alignment": 0.0,
        "min_momentum_strength": 0.0,
        "atr_pct_min": 0.0,
        "atr_pct_max": 100.0,
        "min_range_atr": 0.0,
        "max_range_atr": 20.0,
        "max_opposing_wick_ratio": 1.0,
        "min_body_ratio": 0.0,
        "allow_unstable_regime": True,
    }
    base.update(overrides)
    return FilterSettings.model_validate(base)


def ok_quality(view: MarketView) -> DataQualityReport:
    return DataQualityReport(
        DataQualityStatus.OK,
        "data complete",
        bar_count=len(view.m1),
        last_closed_open=view.last_closed_open,
    )


def target_utc(view: MarketView, offset: int = OFFSET) -> datetime:
    return datetime.fromtimestamp(view.target_open - offset, tz=UTC)


def engine_input(
    view: MarketView,
    *,
    symbol: str = "EURUSD",
    offset: int | None = OFFSET,
    clock_status: ClockStatus = ClockStatus.VERIFIED,
    quality: DataQualityReport | None = None,
    spread_price: float | None = None,
    detected_ts: float | None = None,
) -> EngineInput:
    return EngineInput(
        symbol=symbol,
        broker_symbol=symbol + "m",
        view=view,
        regime=classify_regime(view, SETTINGS.regime),
        data_quality=quality or ok_quality(view),
        server_offset_seconds=offset,
        clock_status=clock_status,
        spread_price=spread_price,
        candle_detected_utc_ts=detected_ts,
    )


def clock_at(view: MarketView, delay_ms: float = 300.0, offset: int = OFFSET) -> ManualClock:
    """A clock reading `delay_ms` after the target candle opened."""
    return ManualClock(target_utc(view, offset) + timedelta(milliseconds=delay_ms))


def make_stub(
    sid: StrategyId,
    direction: Direction,
    raw_score: float,
    *,
    style: SetupStyle = SetupStyle.REVERSAL,
    setup: str = "stub_setup",
) -> BaseStrategy:
    """A strategy that always proposes the given candidate (to test the engine's L7-L10 logic)."""

    class _Stub(BaseStrategy):
        id = sid
        title = "stub"
        setup_styles = {setup: style}

        def __init__(self) -> None:
            super().__init__(True)
            self.requirements = DataRequirements(min_m1=1)

        def _evaluate(self, ctx: StrategyContext) -> Decision:
            cand = StrategyCandidate(
                strategy_id=sid,
                symbol=ctx.symbol,
                direction=direction,
                evaluated_at_utc=ctx.evaluated_at_utc,
                target_candle_open_server=ctx.view.target_open,
                target_candle_open_utc=ctx.target_open_utc,
                setup=setup,
                style=style,
                trigger_conditions=(f"stub trigger {direction.value}",),
                supporting_features={"raw": raw_score},
                invalidating_conditions=("stub invalidation",),
                raw_score=raw_score,
                data_requirements=self.requirements,
                explanation=f"stub {sid.value} {direction.value}",
            )
            return Decision(StrategyStatus.TRIGGERED, "stub", cand)

    return _Stub()


def make_idle(sid: StrategyId) -> BaseStrategy:
    """A strategy that never finds a setup."""

    class _Idle(BaseStrategy):
        id = sid
        title = "idle"
        setup_styles = {"unused": SetupStyle.REVERSAL}

        def __init__(self) -> None:
            super().__init__(True)
            self.requirements = DataRequirements(min_m1=1)

        def _evaluate(self, ctx: StrategyContext) -> Decision:
            return self.no_setup("nothing to see")

    return _Idle()


def real_runner() -> StrategyRunner:
    return build_runner(SETTINGS.strategies)


def make_engine(
    runner: StrategyRunner | None = None,
    *,
    cfg: FilterSettings | None = None,
    clock: ManualClock,
    ledger: object | None = None,
    reliability: object | None = None,
) -> SignalEngine:
    return SignalEngine(
        cfg or SETTINGS.filters,
        runner or real_runner(),
        clock,
        ledger,  # type: ignore[arg-type]
        reliability,  # type: ignore[arg-type]
    )
