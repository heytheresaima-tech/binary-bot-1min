"""Replays the live decision path bar by bar over historical candles.

For every decision bar ``i`` the simulator hands the signal engine exactly what the live app would
know when candle ``i`` has just closed (``MarketFeatures.view_at(i)``: closed M1 bars and completed
M5/M15 bars only) and only afterwards looks at candle ``i + 1`` to settle the outcome. The data-quality
gate (layer 1) is evaluated from the same causal information, so gaps and jumps suppress signals in
the backtest exactly as they do live.

Assumptions that cannot be reproduced offline are explicit and reported: the server clock is treated
as verified with a zero offset (the timing gate is a live-only protection), the decision latency is a
configured constant, and the next minute is assumed to open on time.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta

import numpy as np

from binary_bot.backtesting.types import SimulatedTrade, SimulationSummary
from binary_bot.configuration.settings import AppSettings, FilterSettings, SettlementSettings
from binary_bot.core.enums import ClockStatus, OutcomeResult, StrategyStatus
from binary_bot.market.candles import CandleArrays
from binary_bot.market.data_quality import assess_market_data
from binary_bot.market.features import (
    LiveFeatureBuilder,
    MarketFeatures,
    MarketView,
    compute_market_features,
)
from binary_bot.signal_engine.engine import SignalEngine
from binary_bot.signal_engine.settlement import pnl_units, settle
from binary_bot.signal_engine.types import EngineInput, EngineResult
from binary_bot.strategies.base import StrategyRunner
from binary_bot.strategies.regime import classify_regime
from binary_bot.strategies.registry import build_runner

_log = logging.getLogger("binary_bot.backtest")
M1 = 60


class SimulationClock:
    """Time source driven by the simulator (never the wall clock)."""

    def __init__(self) -> None:
        self._now = datetime(1970, 1, 1, tzinfo=UTC)
        self._mono = 0.0

    def set(self, moment: datetime) -> None:
        self._mono += (moment - self._now).total_seconds()
        self._now = moment

    def now_utc(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono


@dataclass(frozen=True, slots=True)
class SimulationParams:
    point: float
    simulated_latency_ms: int = 300
    quality_floor: float = 0.55  # engine publication thresholds used while simulating
    symbol: str = "EURUSD"


@dataclass(frozen=True, slots=True)
class SimulationResult:
    trades: tuple[SimulatedTrade, ...]
    summary: SimulationSummary


def _floor_filters(filters: FilterSettings, floor: float) -> FilterSettings:
    return filters.model_copy(update={"min_quality_single": floor, "min_quality_multi": floor})


class BacktestSimulator:
    def __init__(
        self,
        settings: AppSettings,
        params: SimulationParams,
        runner: StrategyRunner | None = None,
    ) -> None:
        self._settings = settings
        self._params = params
        self._clock = SimulationClock()
        self._filters = _floor_filters(settings.filters, params.quality_floor)
        self._engine = SignalEngine(
            self._filters, runner or build_runner(settings.strategies), self._clock
        )
        self._latency = timedelta(milliseconds=params.simulated_latency_ms)

    @property
    def settings(self) -> AppSettings:
        return self._settings

    @property
    def settlement(self) -> SettlementSettings:
        return self._settings.settlement

    @property
    def first_decision_index(self) -> int:
        return max(self._settings.filters.min_history_bars, self._settings.features.warmup_bars)

    # ------------------------------------------------------------------ one decision
    def decide(self, m1: CandleArrays, i: int, view: MarketView) -> EngineResult:
        """Engine decision at closed-candle index ``i`` using only ``view`` and ``m1[: i + 1]``."""
        times = m1.time
        last_open = int(times[i])
        target_utc = datetime.fromtimestamp(last_open + M1, tz=UTC)
        quality = assess_market_data(
            m1.slice(0, i + 1),
            forming_open=last_open + M1,
            tick_age_s=0.0,
            now_utc=target_utc,
            cfg=self._filters,
            atr=view.m1.atr,
        )
        spread_points = float(m1.spread[i])
        spread_price = spread_points * self._params.point if spread_points > 0 else None
        regime = classify_regime(view, self._settings.regime)
        self._clock.set(target_utc + self._latency)
        return self._engine.analyze(
            EngineInput(
                symbol=self._params.symbol,
                broker_symbol=self._params.symbol,
                view=view,
                regime=regime,
                data_quality=quality,
                server_offset_seconds=0,
                clock_status=ClockStatus.VERIFIED,
                spread_price=spread_price,
            )
        )

    # ------------------------------------------------------------------ full run
    def run(
        self,
        m1: CandleArrays,
        *,
        start: int | None = None,
        stop: int | None = None,
        features: MarketFeatures | None = None,
        progress: Callable[[int, int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> SimulationResult:
        n = len(m1)
        first = max(self.first_decision_index, start or 0)
        last = min(
            n - 2, (stop if stop is not None else n) - 1
        )  # candle i+1 must exist in the data
        mf = features or compute_market_features(m1, self._settings.features)
        trades: list[SimulatedTrade] = []
        skip: Counter[str] = Counter()
        by_strategy: Counter[str] = Counter()
        rejected: Counter[str] = Counter()
        evaluated = skipped = with_candidates = candidates = errors = 0
        total = max(0, last - first + 1)
        for i in range(first, last + 1):
            if cancelled is not None and cancelled():
                break
            if progress is not None and (i - first) % 2000 == 0:
                progress(i - first, total)
            res = self.decide(m1, i, mf.view_at(i))
            if not res.evaluations:  # layer 1 refused the bar
                skipped += 1
                skip[res.reasons[0].split(" - ")[0].split(": ")[-1] if res.reasons else "data"] += 1
                continue
            evaluated += 1
            errors += sum(1 for e in res.evaluations if e.status is StrategyStatus.ERROR)
            if res.records:
                with_candidates += 1
                candidates += len(res.records)
                for rec in res.records:
                    by_strategy[rec.candidate.strategy_id.value] += 1
                    if not rec.accepted and rec.rejection_reasons:
                        rejected[rec.rejection_reasons[0].split(":")[0]] += 1
            if res.signal is not None:
                trades.append(self._trade(m1, mf, i, res))
        if progress is not None:
            progress(total, total)
        summary = SimulationSummary(
            first_index=first,
            last_index=last,
            bars_evaluated=evaluated,
            bars_skipped_data_quality=skipped,
            skip_reasons=dict(skip),
            bars_with_candidates=with_candidates,
            candidates=candidates,
            candidates_by_strategy=dict(by_strategy),
            rejected_by_layer=dict(rejected),
            signals=len(trades),
            strategy_errors=errors,
        )
        return SimulationResult(tuple(trades), summary)

    def _trade(
        self, m1: CandleArrays, mf: MarketFeatures, i: int, res: EngineResult
    ) -> SimulatedTrade:
        sig = res.signal
        if sig is None:  # pragma: no cover - guarded by the caller
            raise ValueError("no signal to settle")
        j = i + 1
        if int(m1.time[j]) != sig.target_candle_open_server:
            settlement = None
        else:
            settlement = settle(
                sig.direction,
                float(m1.open[j]),
                float(m1.close[j]),
                point=self._params.point,
                cfg=self._settings.settlement,
                bar_spread_points=float(m1.spread[j]),
            )
        regime = classify_regime(mf.view_at(i), self._settings.regime)
        setups = sorted(
            {
                r.candidate.setup
                for r in res.records
                if r.accepted and r.candidate.direction is sig.direction
            }
        )
        return SimulatedTrade(
            index=i,
            target_open_server=sig.target_candle_open_server,
            direction=sig.direction,
            quality=sig.signal_quality_score,
            n_strategies=len(sig.contributing_strategies),
            strategies=sig.contributing_strategies,
            setups=tuple(setups),
            trend=regime.trend.value,
            volatility=regime.volatility.value,
            unstable=regime.unstable,
            hour_server=(sig.target_candle_open_server % 86400) // 3600,
            outcome=OutcomeResult.UNRESOLVED if settlement is None else settlement.result,
            entry=None if settlement is None else settlement.entry,
            expiry=None if settlement is None else settlement.expiry,
            net_move_points=None if settlement is None else settlement.net_move_points,
            signal_id=sig.signal_id,
            components=dict(sig.quality_components),
        )


def trade_pnl(trade: SimulatedTrade, cfg: SettlementSettings) -> float:
    return pnl_units(trade.outcome, cfg)


# ----------------------------------------------------------------------------- causality self-check


@dataclass(frozen=True, slots=True)
class CausalityCheck:
    checked: int
    mismatches: int
    detail: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return self.checked > 0 and self.mismatches == 0


def _fingerprint(res: EngineResult) -> tuple[object, ...]:
    sig = res.signal
    return (
        None
        if sig is None
        else (sig.signal_id, sig.signal_quality_score, sig.evidence_fingerprint),
        tuple((e.strategy_id, e.status, e.reason) for e in res.evaluations),
        tuple(r.rejection_reasons for r in res.records),
    )


def _views_differ(a: MarketView, b: MarketView, tail: int = 5) -> str | None:
    """Name of the first feature whose latest values differ between two views, else None."""
    for tf in ("m1", "m5", "m15"):
        fa, fb = getattr(a, tf), getattr(b, tf)
        if len(fa) != len(fb):
            return f"{tf}: {len(fa)} vs {len(fb)} bars"
        for f in fields(fa):
            va, vb = getattr(fa, f.name)[-tail:], getattr(fb, f.name)[-tail:]
            if not np.allclose(va, vb, rtol=1e-9, atol=1e-12, equal_nan=True):
                return f"{tf}.{f.name}"
    return None


def verify_causality(
    simulator: BacktestSimulator,
    m1: CandleArrays,
    mf: MarketFeatures,
    indices: Sequence[int],
) -> CausalityCheck:
    """Features and decisions from the full series must equal those from a truncated series.

    The truncated path is what the live app does (it only has candles up to ``i``). A difference
    means some feature or strategy reads information from the future.
    """
    mismatches: list[str] = []
    builder = LiveFeatureBuilder(simulator.settings.features)
    for i in indices:
        full_view = mf.view_at(i)
        truncated = m1.slice(0, i + 1)
        live_view = builder.build(truncated)
        differs = _views_differ(full_view, live_view)
        if differs is not None:
            mismatches.append(
                f"index {i}: feature {differs} differs between full and truncated series"
            )
            continue
        full = simulator.decide(m1, i, full_view)
        live = simulator.decide(truncated, i, live_view)
        if _fingerprint(full) != _fingerprint(live):
            mismatches.append(f"index {i}: decisions differ between full and truncated series")
    return CausalityCheck(len(indices), len(mismatches), tuple(mismatches[:10]))


def sample_indices(first: int, last: int, count: int, seed: int) -> list[int]:
    if last < first or count <= 0:
        return []
    rng = np.random.default_rng(seed)
    pool = np.arange(first, last + 1)
    pick = rng.choice(pool, size=min(count, len(pool)), replace=False)
    return sorted(int(x) for x in pick)
