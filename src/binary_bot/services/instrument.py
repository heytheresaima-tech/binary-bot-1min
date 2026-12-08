"""Live monitor for ONE instrument: tick polling, candle intake, analysis, storage, outcome tracking.

Everything that belongs to a single symbol lives here (its candle store, feature cache, signal engine
and status), so instruments cannot interfere with each other. Every entry point that touches MT5 or the
engine converts exceptions into a recorded health state instead of raising: a broken instrument, or a
strategy bug, never stops the others and never crashes the application.

Ordering guarantees for a published signal:  decide -> store -> publish.  A signal that could not be
stored is never released (see ``PublishGuard``).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import numpy as np

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.clock import Clock, ServerClock
from binary_bot.core.enums import (
    DataQualityStatus,
    HealthStatus,
    InstrumentPhase,
    OutcomeResult,
    StrategyStatus,
)
from binary_bot.core.events import (
    AnalysisCompleted,
    ErrorOccurred,
    InstrumentSnapshot,
    InstrumentStatusUpdated,
    SignalOutcomeResolved,
    SignalPublished,
)
from binary_bot.core.exceptions import BinaryBotError, DatabaseError
from binary_bot.core.models import (
    AnalysisTiming,
    RegimeAssessment,
    Signal,
    SignalOutcome,
    StrategyStateView,
    SymbolSpec,
    TickSnapshot,
)
from binary_bot.diagnostics.report import InstrumentDiagnostics
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import SignalRepository, persist_analysis
from binary_bot.infrastructure.mt5.market_data import MarketDataClient, MarketSnapshot
from binary_bot.market.candles import CandleArrays, CandleStore, MergeResult
from binary_bot.market.data_quality import DataQualityReport, FeedCounters, assess_market_data
from binary_bot.market.features import LiveFeatureBuilder
from binary_bot.market.sessions import is_weekly_closure
from binary_bot.services.ledger import DatabaseSignalLedger, PublishGuard
from binary_bot.signal_engine.engine import SignalEngine
from binary_bot.signal_engine.settlement import MODEL_NAME, settle
from binary_bot.signal_engine.types import EngineInput, EngineResult
from binary_bot.strategies.base import StrategyRunner
from binary_bot.strategies.regime import classify_regime
from binary_bot.strategies.registry import build_runner

_log = logging.getLogger("binary_bot.instrument")

M1 = 60
#: Closed candles fetched at each boundary (history is already stored; this only has to cover a
#: handful of missed minutes and let us notice restated candles).
INCREMENTAL_BARS = 30
#: Consecutive failed MT5 data calls after which the instrument is reported as degraded.
FAILURE_THRESHOLD = 3


class DataHealthSink(Protocol):
    """Feedback channel towards the connection supervisor (aggregated across instruments)."""

    def report_ok(self, symbol: str) -> None: ...

    def report_failure(self, symbol: str, reason: str) -> None: ...


class _NullSink:
    def report_ok(self, symbol: str) -> None:
        return None

    def report_failure(self, symbol: str, reason: str) -> None:
        return None


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    """What one analysis run did (returned for tests and diagnostics; events carry it to the GUI)."""

    symbol: str
    target_open_server: int | None
    published: bool
    signal: Signal | None
    result: EngineResult | None
    timing: AnalysisTiming | None
    note: str


def _row(arrays: CandleArrays, index: int) -> tuple[float, float, float, float]:
    return (
        float(arrays.open[index]),
        float(arrays.high[index]),
        float(arrays.low[index]),
        float(arrays.close[index]),
    )


class InstrumentMonitor:
    """Owns the live state of one instrument (thread-safe; see the lock notes below)."""

    def __init__(
        self,
        logical: str,
        *,
        settings: AppSettings,
        client: MarketDataClient,
        server_clock: ServerClock,
        clock: Clock,
        db: Database,
        bus: EventBus,
        guard: PublishGuard | None = None,
        data_health: DataHealthSink | None = None,
        runner: StrategyRunner | None = None,
    ) -> None:
        self._symbol = logical
        self._settings = settings
        self._client = client
        self._server_clock = server_clock
        self._clock = clock
        self._db = db
        self._bus = bus
        self._guard = guard or PublishGuard()
        self._health_sink: DataHealthSink = data_health or _NullSink()
        self._store = CandleStore(settings.market.history_bars)
        self._features = LiveFeatureBuilder(settings.features)
        self._signals = SignalRepository(db)
        self._engine = SignalEngine(
            settings.filters,
            runner or build_runner(settings.strategies),
            clock,
            DatabaseSignalLedger(self._signals),
        )
        # _state_lock guards every field below; _analysis_lock only prevents overlapping analyses.
        self._state_lock = threading.RLock()
        self._analysis_lock = threading.Lock()
        self._spec: SymbolSpec | None = None
        self._tick: TickSnapshot | None = None
        self._tick_changed_at: float | None = None
        self._known_forming_open: int | None = None
        self._phase = InstrumentPhase.INACTIVE
        self._health = HealthStatus.UNKNOWN
        self._health_detail = "Waiting for the MetaTrader 5 connection."
        self._quality: DataQualityReport | None = None
        self._regime_label = "n/a"
        self._last_signal = "none yet"
        self._consecutive_failures = 0
        self._degraded_by_failures = False
        self._last_analysis_target: int | None = None
        self._last_missed_status: DataQualityStatus | None = None
        self._last_timing: AnalysisTiming | None = None
        self._max_scheduler_delay_ms: float | None = (
            None  # the slowest detection of a new candle so far
        )
        self.analyses_run = 0
        self.candles_missed = 0
        self.analyses_dropped = 0

    # ------------------------------------------------------------------ identity / state queries
    @property
    def symbol(self) -> str:
        return self._symbol

    @property
    def broker_symbol(self) -> str | None:
        with self._state_lock:
            return None if self._spec is None else self._spec.broker_symbol

    def is_ready(self) -> bool:
        """Bound to a broker symbol and holding history, so the scheduler may use it."""
        with self._state_lock:
            return self._spec is not None and self._known_forming_open is not None

    @property
    def stored_candles(self) -> int:
        return len(self._store)

    def candles(self) -> CandleArrays:
        return self._store.snapshot()

    def snapshot(self) -> InstrumentSnapshot:
        with self._state_lock:
            spec, tick, quality = self._spec, self._tick, self._quality
            last_closed = self._store.last_time
            offset = self._server_clock.offset_seconds
            last_utc = (
                None
                if last_closed is None or offset is None
                else datetime.fromtimestamp(last_closed - offset, tz=UTC)
            )
            tick_age = (
                None
                if self._tick_changed_at is None
                else max(0.0, self._clock.monotonic() - self._tick_changed_at)
            )
            status, detail = self._live_data_status(quality, tick_age)
            return InstrumentSnapshot(
                symbol=self._symbol,
                broker_symbol=None if spec is None else spec.broker_symbol,
                bid=None if tick is None else tick.bid,
                ask=None if tick is None else tick.ask,
                digits=5 if spec is None else spec.digits,
                regime_label=self._regime_label,
                last_closed_candle_utc=last_utc,
                last_closed_candle_server=last_closed,
                tick_age_seconds=tick_age,
                data_status=status,
                data_status_detail=detail,
                analysis_state=self._phase.value,
                last_signal=self._last_signal,
                health=self._health,
                health_detail=self._health_detail,
            )

    def _live_data_status(
        self, quality: DataQualityReport | None, tick_age: float | None
    ) -> tuple[DataQualityStatus, str]:
        """Data status for display: the last analysis result, overridden when ticks have gone silent."""
        if quality is None:
            return (
                DataQualityStatus.PENDING,
                "No analysis yet: waiting for the next candle boundary.",
            )
        limit = self._settings.filters.max_tick_age_seconds
        if quality.status is DataQualityStatus.OK and tick_age is not None and tick_age > limit:
            if is_weekly_closure(self._clock.now_utc()):
                return (
                    DataQualityStatus.MARKET_CLOSED,
                    "Market closed for the weekend (no fresh ticks).",
                )
            return (
                DataQualityStatus.FEED_INTERRUPTED,
                f"No new tick for {tick_age:.0f} s (limit {limit:.0f} s).",
            )
        return quality.status, quality.detail

    def publish_status(self) -> None:
        self._bus.publish(InstrumentStatusUpdated(snapshot=self.snapshot()))

    def diagnostics(self) -> InstrumentDiagnostics:
        """Plain numbers for the diagnostics report (nothing is invented for an unbound instrument)."""
        snap = self.snapshot()
        with self._state_lock:
            spec, tick = self._spec, self._tick
            forming = self._known_forming_open
            timing = self._last_timing
            worst_delay = self._max_scheduler_delay_ms
        return InstrumentDiagnostics(
            symbol=self._symbol,
            broker_symbol=snap.broker_symbol,
            phase=snap.analysis_state,
            health=snap.health.value,
            health_detail=snap.health_detail,
            data_status=snap.data_status.value,
            data_status_detail=snap.data_status_detail,
            stored_candles=len(self._store),
            last_closed_open_server=snap.last_closed_candle_server,
            forming_open_server=forming,
            tick_age_s=snap.tick_age_seconds,
            bid=None if tick is None else tick.bid,
            ask=None if tick is None else tick.ask,
            digits=None if spec is None else spec.digits,
            point=None if spec is None else spec.point,
            analyses_run=self.analyses_run,
            candles_missed=self.candles_missed,
            analyses_dropped=self.analyses_dropped,
            last_signal=snap.last_signal,
            scheduler_delay_ms=None if timing is None else timing.scheduler_delay_ms,
            scheduler_delay_max_ms=worst_delay,
            processing_ms=None if timing is None else timing.processing_ms,
            data_latency_ms=None if timing is None else timing.data_latency_ms,
        )

    # ------------------------------------------------------------------ lifecycle
    def bind(self, spec: SymbolSpec) -> None:
        """Attach the verified broker symbol (history is loaded separately)."""
        with self._state_lock:
            self._spec = spec
            self._phase = InstrumentPhase.LOADING_HISTORY
            self._health = HealthStatus.UNKNOWN
            self._health_detail = f"Mapped to broker symbol {spec.broker_symbol}."

    def mark_unavailable(self, reason: str) -> None:
        """The symbol cannot be used (not offered by the broker, not selectable, ...)."""
        with self._state_lock:
            self._spec = None
            self._known_forming_open = None
            self._phase = InstrumentPhase.INACTIVE
            self._health = HealthStatus.FAILED
            self._health_detail = reason
        self.publish_status()

    def suspend(self, reason: str) -> None:
        """MT5 went away: keep the stored history but stop analysing until it is reloaded."""
        with self._state_lock:
            self._known_forming_open = None
            self._phase = InstrumentPhase.INACTIVE
            self._health = HealthStatus.DEGRADED
            self._health_detail = reason
        self.publish_status()

    def load_history(self) -> None:
        """Replace the stored history with a fresh MT5 download (also used after a reconnect)."""
        spec = self._require_spec()
        with self._state_lock:
            self._phase = InstrumentPhase.LOADING_HISTORY
        try:
            snap = self._client.snapshot(spec.broker_symbol, self._settings.market.history_bars)
            if snap is None:
                raise BinaryBotError(f"MT5 returned no candles for {spec.broker_symbol}.")
            self._store.clear()
            self._store.merge_closed(snap.closed)
            self._features.invalidate()
            self._features.prepare(self._store.snapshot())
            with self._state_lock:
                self._known_forming_open = snap.forming.time
                self._consecutive_failures = 0
                self._phase = InstrumentPhase.WAITING_FOR_CANDLE
                self._health = HealthStatus.OK
                self._health_detail = f"{len(self._store)} closed candles loaded."
            self._health_sink.report_ok(self._symbol)
            self._resolve_outcomes(self._store.snapshot())
        except Exception as exc:
            self._record_failure(f"history load failed: {exc}", exc, immediate=True)
            raise
        finally:
            self.publish_status()

    def _require_spec(self) -> SymbolSpec:
        with self._state_lock:
            if self._spec is None:
                raise BinaryBotError(f"{self._symbol} is not bound to a broker symbol.")
            return self._spec

    # ------------------------------------------------------------------ scheduler-facing calls
    def poll_tick(self) -> None:
        """Read the latest tick (bid/ask, freshness) and feed the server-clock estimator."""
        spec = self._require_spec()
        previous = self._tick
        try:
            tick = self._client.poll_tick(spec.broker_symbol, previous)
        except Exception as exc:
            self._record_failure(f"tick poll failed: {exc}", exc)
            return
        if tick is None:
            return
        # Only a change seen BETWEEN two of our own polls proves the tick is live. The very first tick
        # we read may be hours old (closed or quiet market); counting it would let a handful of stale
        # ticks "verify" a wrong server offset.
        self._server_clock.observe_tick(
            tick.server_time_s,
            tick.received_utc.timestamp(),
            fresh=tick.changed and previous is not None,
        )
        with self._state_lock:
            self._tick = tick
            if tick.changed:
                self._tick_changed_at = tick.received_monotonic
            self._consecutive_failures = 0

    def prepare(self) -> None:
        """Warm the higher-timeframe feature cache before the boundary."""
        if not self.is_ready():
            return
        try:
            self._features.prepare(self._store.snapshot())
        except Exception as exc:
            _log.warning("prepare failed for %s: %s", self._symbol, exc, exc_info=True)

    def probe_new_candle(self) -> bool:
        """Cheap check (current + previous bar only): has MT5 started a new M1 candle?"""
        spec = self._require_spec()
        try:
            snap = self._client.snapshot(spec.broker_symbol, 1)
        except Exception as exc:
            self._record_failure(f"candle probe failed: {exc}", exc)
            return False
        if snap is None:
            self._record_failure("candle probe returned no data", None)
            return False
        with self._state_lock:
            known = self._known_forming_open
        self._note_data_ok()
        return known is not None and snap.forming.time > known

    def note_missed_candle(self, boundary_utc: datetime) -> None:
        """No new candle appeared for a whole minute (no ticks: quiet market, holiday or feed stall)."""
        closed = self._store.snapshot()
        with self._state_lock:
            self.candles_missed += 1
            self._phase = InstrumentPhase.DATA_BLOCKED
            forming, changed_at = self._known_forming_open, self._tick_changed_at
        tick_age = None if changed_at is None else self._clock.monotonic() - changed_at
        quality = assess_market_data(
            closed,
            forming_open=forming,
            tick_age_s=tick_age,
            now_utc=self._clock.now_utc(),
            cfg=self._settings.filters,
        )
        self._apply_quality(quality)
        # A weekend is ~2900 silent minutes per symbol: say it once when the state begins (INFO) and
        # keep the repeats out of the default log (DEBUG); the counter above still counts every minute.
        repeated = quality.status is self._last_missed_status
        self._last_missed_status = quality.status
        _log.log(
            logging.DEBUG if repeated else logging.INFO,
            "%s: no new M1 candle after %s (%s)",
            self._symbol,
            boundary_utc.isoformat(),
            quality.status.value,
        )
        self.publish_status()

    def note_dropped(self) -> None:
        with self._state_lock:
            self.analyses_dropped += 1
        _log.warning("%s: analysis dropped (queue full)", self._symbol)

    # ------------------------------------------------------------------ analysis
    def run_analysis(self, boundary_utc: datetime, detected_utc: datetime) -> AnalysisReport:
        """Fetch, merge, analyse, store, publish. Never raises."""
        if not self._analysis_lock.acquire(blocking=False):
            self.note_dropped()
            return AnalysisReport(
                self._symbol, None, False, None, None, None, "previous analysis still running"
            )
        try:
            return self._run_analysis(boundary_utc, detected_utc)
        except Exception as exc:
            return self._analysis_failed(exc)
        finally:
            self._analysis_lock.release()

    def _analysis_failed(self, exc: BaseException) -> AnalysisReport:
        _log.exception("analysis failed for %s", self._symbol)
        self._record_failure(f"analysis error: {type(exc).__name__}: {exc}", exc, immediate=True)
        with self._state_lock:
            self._phase = InstrumentPhase.DATA_BLOCKED
        self._bus.publish(
            ErrorOccurred(
                source=f"instrument.{self._symbol}",
                message=f"Analysis failed: {type(exc).__name__}: {exc}",
                symbol=self._symbol,
            )
        )
        self.publish_status()
        return AnalysisReport(self._symbol, None, False, None, None, None, f"error: {exc}")

    def _fetch(self, spec: SymbolSpec) -> MarketSnapshot:
        snap = self._client.snapshot(spec.broker_symbol, INCREMENTAL_BARS)
        if snap is None:
            raise BinaryBotError("MT5 returned no candles")
        last = self._store.last_time
        if last is not None and int(snap.closed.time[0]) > last + M1:
            # More minutes were missed than one incremental fetch covers: re-download everything.
            _log.info("%s: gap larger than the incremental fetch; reloading history", self._symbol)
            full = self._client.snapshot(spec.broker_symbol, self._settings.market.history_bars)
            if full is not None:
                snap = full
        return snap

    def _merge(self, snap: MarketSnapshot) -> tuple[MergeResult, bool]:
        """Merge closed candles; also report whether the previously stored last candle changed."""
        before = self._store.snapshot()
        merged = self._store.merge_closed(snap.closed)
        restated_last = False
        if len(before):
            after = self._store.snapshot()
            t = int(before.time[-1])
            j = int(np.searchsorted(after.time, t))
            if j < len(after) and int(after.time[j]) == t:
                restated_last = _row(before, len(before) - 1) != _row(after, j)
        if merged.changed_history:
            self._features.invalidate()
        return merged, restated_last

    def _run_analysis(self, boundary_utc: datetime, detected_utc: datetime) -> AnalysisReport:
        spec = self._require_spec()
        started_utc = self._clock.now_utc()
        t0 = time.perf_counter()
        with self._state_lock:
            self._phase = InstrumentPhase.ANALYZING
        self.poll_tick()
        snap = self._fetch(spec)
        merged, restated_last = self._merge(snap)
        self._note_data_ok()
        closed = self._store.snapshot()
        forming_open = snap.forming.time
        with self._state_lock:
            self._known_forming_open = forming_open
            tick, tick_changed_at = self._tick, self._tick_changed_at
        now = self._clock.now_utc()
        tick_age = None if tick_changed_at is None else self._clock.monotonic() - tick_changed_at
        view = self._features.build(closed)
        regime = classify_regime(view, self._settings.regime)
        quality = assess_market_data(
            closed,
            forming_open=forming_open,
            tick_age_s=tick_age,
            now_utc=now,
            cfg=self._settings.filters,
            atr=view.m1.atr,
            feed=FeedCounters(
                rejected_invalid=merged.rejected_invalid,
                reordered=merged.reordered,
                last_closed_restated=restated_last,
            ),
        )
        diagnostics = self._server_clock.diagnostics()
        spread = None if tick is None or tick.ask <= tick.bid else tick.ask - tick.bid
        result = self._engine.analyze(
            EngineInput(
                symbol=self._symbol,
                broker_symbol=spec.broker_symbol,
                view=view,
                regime=regime,
                data_quality=quality,
                server_offset_seconds=diagnostics.server_offset_seconds,
                clock_status=diagnostics.status,
                spread_price=spread,
                candle_detected_utc_ts=detected_utc.timestamp(),
            )
        )
        signal, note = self._store_and_gate(result)
        self._last_missed_status = None  # the feed delivered a candle: the next gap is news again
        finished_utc = self._clock.now_utc()
        offset = diagnostics.server_offset_seconds
        data_latency_ms = (
            None
            if offset is None
            else (detected_utc.timestamp() - (forming_open - offset)) * 1000.0
        )
        timing = AnalysisTiming(
            candle_detected_utc=detected_utc,
            started_utc=started_utc,
            finished_utc=finished_utc,
            scheduler_delay_ms=(detected_utc - boundary_utc).total_seconds() * 1000.0,
            processing_ms=(time.perf_counter() - t0) * 1000.0,
            data_latency_ms=data_latency_ms,
        )
        self._finish(
            result, regime, int(closed.time[-1]) + M1, quality, signal, note, timing, offset
        )
        self._resolve_outcomes(closed)
        self.publish_status()
        return AnalysisReport(
            self._symbol,
            result.target_open_server,
            signal is not None,
            signal,
            result,
            timing,
            note,
        )

    def _store_and_gate(self, result: EngineResult) -> tuple[Signal | None, str]:
        """Persist the analysis; release the signal only if it was stored and publishing is allowed."""
        signal = result.signal
        note = "; ".join(result.reasons)
        try:
            inserted = persist_analysis(self._db, signal, result.records)
        except (DatabaseError, sqlite3.Error) as exc:
            reason = (
                f"Storage failure ({type(exc).__name__}: {exc}); signal publishing is disabled."
            )
            _log.error("%s: %s", self._symbol, reason, exc_info=True)
            self._guard.disable(reason)
            self._bus.publish(
                ErrorOccurred(source="storage", message=reason, symbol=self._symbol, fatal=False)
            )
            return None, reason
        self._guard.enable()
        if signal is None:
            return None, note
        if not inserted:
            return None, "duplicate signal for this candle ignored"
        if not self._guard.allowed:  # pragma: no cover - defensive; enable() just ran
            return None, self._guard.reason or "publishing disabled"
        return signal, note

    def _apply_quality(self, quality: DataQualityReport) -> None:
        with self._state_lock:
            self._quality = quality
            if quality.status is DataQualityStatus.OK:
                self._health, self._health_detail = HealthStatus.OK, "Data healthy."
            elif quality.status is DataQualityStatus.MARKET_CLOSED:
                self._health, self._health_detail = HealthStatus.OK, quality.detail
            else:
                self._health, self._health_detail = HealthStatus.DEGRADED, quality.detail

    def _finish(
        self,
        result: EngineResult,
        regime: RegimeAssessment,
        target_open: int,
        quality: DataQualityReport,
        signal: Signal | None,
        note: str,
        timing: AnalysisTiming,
        server_offset: int | None,
    ) -> None:
        blocked = not result.evaluations
        self._apply_quality(quality)
        with self._state_lock:
            self._last_timing = timing
            delay = timing.scheduler_delay_ms
            if self._max_scheduler_delay_ms is None or delay > self._max_scheduler_delay_ms:
                self._max_scheduler_delay_ms = delay
            self.analyses_run += 1
            self._regime_label = result.regime_label
            self._last_analysis_target = target_open
            self._phase = (
                InstrumentPhase.DATA_BLOCKED
                if blocked
                else InstrumentPhase.SIGNAL
                if signal is not None
                else InstrumentPhase.NO_SIGNAL
            )
            if signal is not None:
                self._last_signal = (
                    f"{signal.direction.value} {signal.signal_quality_score:.2f} "
                    f"at {signal.generated_at_utc:%H:%M:%S} UTC"
                )
        states = tuple(
            StrategyStateView(e.strategy_id, e.status, e.reason) for e in result.evaluations
        )
        rejected = sum(1 for r in result.records if not r.accepted)
        self._bus.publish(
            AnalysisCompleted(
                symbol=self._symbol,
                candle_open_server=target_open,
                regime_label=result.regime_label,
                strategy_states=states,
                candidates_total=len(result.records),
                rejected_count=rejected,
                published=signal is not None,
                timing=timing,
                note=note,
                headline=self._headline(result, signal),
                direction=None if signal is None else signal.direction,
                data_blocked=blocked,
                quality_score=None if signal is None else signal.signal_quality_score,
                regime_detail=regime.detail_label,
                regime_score=regime.score,
                regime_reasons=regime.reasons,
                target_open_utc=(
                    None
                    if server_offset is None
                    else datetime.fromtimestamp(target_open - server_offset, tz=UTC)
                ),
            )
        )
        if signal is not None:
            self._bus.publish(SignalPublished(signal=signal))
        errors = [e for e in result.evaluations if e.status is StrategyStatus.ERROR]
        for evaluation in errors:  # a strategy bug is reported, never fatal
            self._bus.publish(
                ErrorOccurred(
                    source=f"strategy.{evaluation.strategy_id.value}",
                    message=evaluation.reason,
                    symbol=self._symbol,
                )
            )

    @staticmethod
    def _headline(result: EngineResult, signal: Signal | None) -> str:
        if signal is not None:
            return (
                f"{signal.direction.value}  quality {signal.signal_quality_score:.2f}  "
                f"({', '.join(s.value for s in signal.contributing_strategies)})"
            )
        return result.reasons[0] if result.reasons else "NO SIGNAL"

    # ------------------------------------------------------------------ outcome tracking (live proxy)
    def _resolve_outcomes(self, closed: CandleArrays) -> None:
        """Settle stored signals whose target candle has closed (proxy model, never a broker result)."""
        with self._state_lock:
            spec = self._spec
        if spec is None or len(closed) == 0:
            return
        try:
            pending = self._signals.pending_outcomes(self._symbol)
        except (DatabaseError, sqlite3.Error):
            _log.warning("could not read pending outcomes", exc_info=True)
            return
        last_closed = int(closed.time[-1])
        for sig in pending:
            target = sig.target_candle_open_server
            if target > last_closed:
                continue  # the target candle is still forming
            j = int(np.searchsorted(closed.time, target))
            found = j < len(closed) and int(closed.time[j]) == target
            now = self._clock.now_utc()
            if found:
                s = settle(
                    sig.direction,
                    float(closed.open[j]),
                    float(closed.close[j]),
                    point=spec.point,
                    cfg=self._settings.settlement,
                    bar_spread_points=float(closed.spread[j]),
                )
                outcome = SignalOutcome(
                    sig.signal_id, s.result, s.entry, s.expiry, now, MODEL_NAME, s.note
                )
            else:
                outcome = SignalOutcome(
                    sig.signal_id,
                    OutcomeResult.UNRESOLVED,
                    None,
                    None,
                    now,
                    MODEL_NAME,
                    "The target candle is not in the MT5 history (no ticks that minute or history trimmed).",
                )
            try:
                self._signals.save_outcome(outcome)
            except (DatabaseError, sqlite3.Error):
                _log.warning("could not save outcome for %s", sig.signal_id, exc_info=True)
                continue
            self._bus.publish(SignalOutcomeResolved(outcome=outcome, symbol=self._symbol))

    # ------------------------------------------------------------------ health bookkeeping
    def _note_data_ok(self) -> None:
        with self._state_lock:
            self._consecutive_failures = 0
            if (
                self._degraded_by_failures
            ):  # the data calls work again; the next analysis re-checks quality
                self._degraded_by_failures = False
                self._health, self._health_detail = HealthStatus.OK, "MT5 data calls recovered."
        self._health_sink.report_ok(self._symbol)

    def _record_failure(
        self, detail: str, exc: BaseException | None, *, immediate: bool = False
    ) -> None:
        """Count a failed MT5/engine call. One hiccup is tolerated; repeated ones degrade the instrument."""
        with self._state_lock:
            self._consecutive_failures += 1
            failures = self._consecutive_failures
            if immediate or failures >= FAILURE_THRESHOLD:
                self._health = HealthStatus.DEGRADED
                self._health_detail = detail
                self._degraded_by_failures = True
        _log.warning("%s: %s", self._symbol, detail, exc_info=exc)
        if failures >= FAILURE_THRESHOLD:
            self._health_sink.report_failure(self._symbol, detail)
