"""The per-instrument live monitor against a scripted MT5 feed (test double), real engine and real SQLite."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.clock import ServerClock
from binary_bot.core.enums import (
    ClockStatus,
    DataQualityStatus,
    Direction,
    HealthStatus,
    InstrumentPhase,
    OutcomeResult,
    SetupStyle,
    SignalStatus,
    StrategyId,
    StrategyStatus,
)
from binary_bot.core.events import (
    AnalysisCompleted,
    ErrorOccurred,
    Event,
    InstrumentStatusUpdated,
    SignalOutcomeResolved,
    SignalPublished,
)
from binary_bot.core.exceptions import BinaryBotError, DatabaseError
from binary_bot.core.models import DataRequirements
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import CandidateRepository, SignalRepository
from binary_bot.infrastructure.mt5.market_data import MarketDataClient
from binary_bot.infrastructure.mt5.types import RawTick
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import LiveFeatureBuilder
from binary_bot.services.instrument import INCREMENTAL_BARS, InstrumentMonitor
from binary_bot.services.ledger import PublishGuard
from binary_bot.strategies.base import BaseStrategy, Decision, StrategyContext, StrategyRunner
from fixtures.backtest_data import ar1_series
from fixtures.engine_inputs import make_idle, make_stub, permissive_filters
from fixtures.live_feed import MONDAY, OFFSET, POINT, ScriptedFeed

TC, SL = StrategyId.TREND_CONTINUATION, StrategyId.STRUCTURE_LIQUIDITY
CALL, PUT = Direction.CALL, Direction.PUT


class RecordingSink:
    def __init__(self) -> None:
        self.ok: list[str] = []
        self.failures: list[tuple[str, str]] = []

    def report_ok(self, symbol: str) -> None:
        self.ok.append(symbol)

    def report_failure(self, symbol: str, reason: str) -> None:
        self.failures.append((symbol, reason))


@dataclass
class Rig:
    feed: ScriptedFeed
    monitor: InstrumentMonitor
    bus: EventBus
    events: list[Event]
    sink: RecordingSink
    guard: PublishGuard
    db: Database
    server_clock: ServerClock
    client: MarketDataClient
    settings: AppSettings = field(default_factory=AppSettings)

    def of(self, kind: type[Event]) -> list[Event]:
        return [e for e in self.events if isinstance(e, kind)]

    def warm_clock(self, ticks: int = 6) -> None:
        """Feed fresh ticks (as the scheduler would) so the server offset becomes VERIFIED."""
        for k in range(ticks):
            self.feed.set_tick(-float(ticks) + k)
            self.monitor.poll_tick()

    def boundary(self, latency_s: float = 0.4, *, steps: int = 1):  # type: ignore[no-untyped-def]
        """MT5 opens the next minute; returns (boundary_utc, detected_utc) like the scheduler would."""
        self.feed.next_candle(latency_s, steps=steps)
        return self.feed.boundary_utc, self.feed.clock.now_utc()

    def analyse(self, latency_s: float = 0.4, *, steps: int = 1):  # type: ignore[no-untyped-def]
        boundary, detected = self.boundary(latency_s, steps=steps)
        return self.monitor.run_analysis(boundary, detected)


def make_rig(
    db: Database,
    *,
    feed: ScriptedFeed | None = None,
    settings: AppSettings | None = None,
    runner: StrategyRunner | None = None,
    load: bool = True,
    warm: bool = True,
) -> Rig:
    feed = feed or ScriptedFeed()
    settings = settings or AppSettings()
    bus = EventBus()
    events: list[Event] = []
    bus.subscribe(Event, events.append)
    sink, guard = RecordingSink(), PublishGuard()
    client = MarketDataClient(feed.api, feed.clock)
    server_clock = ServerClock(feed.clock)
    monitor = InstrumentMonitor(
        "EURUSD",
        settings=settings,
        client=client,
        server_clock=server_clock,
        clock=feed.clock,
        db=db,
        bus=bus,
        guard=guard,
        data_health=sink,
        runner=runner,
    )
    monitor.bind(client.symbol_spec("EURUSD", feed.broker))
    rig = Rig(feed, monitor, bus, events, sink, guard, db, server_clock, client, settings)
    if load:
        monitor.load_history()
    if warm:
        rig.warm_clock()
    return rig


def permissive_settings() -> AppSettings:
    return AppSettings(
        filters=permissive_filters(min_quality_single=0.0, min_quality_multi=0.0),
    )


def stub_runner(*stubs: BaseStrategy) -> StrategyRunner:
    return StrategyRunner(list(stubs))


def subset(series: CandleArrays, keep: np.ndarray) -> CandleArrays:
    return CandleArrays.from_columns(
        series.time[keep],
        series.open[keep],
        series.high[keep],
        series.low[keep],
        series.close[keep],
        series.volume[keep],
        series.spread[keep],
    )


def with_close(series: CandleArrays, index: int, close: float) -> CandleArrays:
    """A copy of ``series`` where one candle's close (and high, if needed) is restated."""
    high, low = series.high.copy(), series.low.copy()
    closes = series.close.copy()
    closes[index] = close
    high[index] = max(high[index], close)
    low[index] = min(low[index], close)
    return CandleArrays.from_columns(
        series.time, series.open, high, low, closes, series.volume, series.spread
    )


class Crashing(BaseStrategy):
    id = TC
    title = "crashing"
    setup_styles = {"x": SetupStyle.REVERSAL}

    def __init__(self) -> None:
        super().__init__(True)
        self.requirements = DataRequirements(min_m1=1)

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        raise ValueError("strategy bug")


# ---------------------------------------------------------------------------- start-up and intake


def test_history_load_stores_only_closed_candles_and_arms_the_instrument(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    assert not rig.monitor.is_ready()
    assert rig.monitor.snapshot().analysis_state == InstrumentPhase.LOADING_HISTORY
    rig.monitor.load_history()
    feed = rig.feed
    assert rig.monitor.is_ready() and rig.monitor.stored_candles == 900
    stored = rig.monitor.candles()
    assert int(stored.time[-1]) == feed.last_closed_open == feed.forming_open - 60
    assert feed.forming_open not in set(stored.time.tolist())  # the unfinished candle never enters
    snap = rig.monitor.snapshot()
    assert snap.analysis_state == InstrumentPhase.WAITING_FOR_CANDLE
    assert snap.health is HealthStatus.OK and "900 closed candles" in snap.health_detail
    assert rig.sink.ok == ["EURUSD"] and rig.of(InstrumentStatusUpdated)


def test_a_failed_history_load_is_recorded_and_raised_for_the_supervisor(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    rig.feed.api.rates[rig.feed.broker] = None
    with pytest.raises(BinaryBotError, match="no candles"):
        rig.monitor.load_history()
    snap = rig.monitor.snapshot()
    assert not rig.monitor.is_ready() and snap.health is HealthStatus.DEGRADED
    assert "history load failed" in snap.health_detail


def test_a_new_candle_is_detected_only_when_mt5_starts_one(db: Database) -> None:
    rig = make_rig(db)
    assert rig.monitor.probe_new_candle() is False
    assert rig.monitor.probe_new_candle() is False
    rig.feed.next_candle()
    assert rig.monitor.probe_new_candle() is True
    assert rig.monitor.probe_new_candle() is True  # stays true until an analysis consumes it
    rig.monitor.run_analysis(rig.feed.boundary_utc, rig.feed.clock.now_utc())
    assert rig.monitor.probe_new_candle() is False


def test_ticks_update_bid_ask_and_feed_the_server_clock(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    rig.monitor.load_history()
    assert rig.server_clock.offset_seconds is None  # unknown until fresh ticks arrive
    rig.warm_clock()
    assert rig.server_clock.offset_seconds == OFFSET
    assert rig.server_clock.diagnostics().status is ClockStatus.VERIFIED
    snap = rig.monitor.snapshot()
    assert snap.bid is not None and snap.ask is not None and snap.ask > snap.bid
    assert snap.tick_age_seconds == pytest.approx(0.0, abs=0.01)
    assert snap.last_closed_candle_utc is not None
    assert int(snap.last_closed_candle_utc.timestamp()) == rig.feed.last_closed_open - OFFSET


# ---------------------------------------------------------------------------- analysis


def test_a_quiet_market_gives_no_signal_with_measured_timing(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    report = rig.analyse(latency_s=0.4)
    assert not report.published and report.signal is None and report.result is not None
    assert "NO SIGNAL" in report.note
    timing = report.timing
    assert timing is not None
    assert timing.scheduler_delay_ms == pytest.approx(
        400.0, abs=1.0
    )  # detection vs the PC boundary
    assert timing.data_latency_ms == pytest.approx(400.0, abs=1.0)  # VERIFIED clock => measurable
    assert timing.processing_ms > 0 and timing.finished_utc >= timing.started_utc
    assert timing.candle_detected_utc.tzinfo is not None
    (completed,) = rig.of(AnalysisCompleted)
    assert isinstance(completed, AnalysisCompleted) and not completed.published
    assert completed.candle_open_server == rig.feed.forming_open  # target = the forming candle
    assert completed.data_blocked is False and completed.direction is None
    assert completed.headline.startswith("NO SIGNAL")
    assert completed.regime_detail.startswith(completed.regime_label)
    assert completed.regime_score is not None and 0.0 <= completed.regime_score <= 1.0
    assert (
        completed.target_open_utc == rig.feed.boundary_utc
    )  # server time minus the verified offset
    assert completed.strategy_states[0].status is StrategyStatus.NO_SETUP
    assert not rig.of(SignalPublished)
    assert rig.monitor.snapshot().analysis_state == InstrumentPhase.NO_SIGNAL


def test_data_latency_is_not_invented_while_the_clock_is_unverified(db: Database) -> None:
    rig = make_rig(
        db, warm=False, settings=permissive_settings(), runner=stub_runner(make_idle(TC))
    )
    report = rig.analyse()
    assert report.timing is not None and report.timing.data_latency_ms is None
    (completed,) = rig.of(AnalysisCompleted)
    assert isinstance(completed, AnalysisCompleted)
    assert completed.target_open_utc is None  # no UTC time is claimed without a verified offset


def test_the_real_strategies_run_end_to_end_on_live_style_data(db: Database) -> None:
    rig = make_rig(db)
    report = rig.analyse()
    assert report.result is not None and len(report.result.evaluations) == 5
    assert report.result.regime_label != "n/a"
    assert rig.monitor.snapshot().regime_label == report.result.regime_label
    assert rig.monitor.snapshot().data_status is DataQualityStatus.OK
    assert rig.monitor.analyses_run == 1


def test_a_signal_is_stored_before_it_is_published_and_only_once(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    stored_when_published: list[bool] = []
    rig.bus.subscribe(
        SignalPublished,
        lambda e: stored_when_published.append(
            SignalRepository(db).get(e.signal.signal_id) is not None
        ),
    )
    report = rig.analyse()
    assert report.published and report.signal is not None
    (event,) = rig.of(SignalPublished)
    assert isinstance(event, SignalPublished) and event.signal == report.signal
    assert stored_when_published == [True]  # persisted first, then released
    sig = report.signal
    assert (
        sig.status is SignalStatus.PUBLISHED
        and sig.target_candle_open_server == rig.feed.forming_open
    )
    assert sig.clock_status == "VERIFIED" and sig.server_offset_seconds == OFFSET
    assert SignalRepository(db).count() == 1
    assert len(CandidateRepository(db).recent()) == 1  # diagnostics are kept too
    assert "CALL" in rig.monitor.snapshot().last_signal
    assert rig.monitor.snapshot().analysis_state == InstrumentPhase.SIGNAL


def test_a_published_analysis_reports_the_direction_and_score_of_the_signal_it_produced(
    db: Database,
) -> None:
    """The GUI colours the instrument card from the analysis event: it must match the stored signal."""
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, PUT, 0.9)))
    report = rig.analyse()
    assert report.published and report.signal is not None
    (completed,) = rig.of(AnalysisCompleted)
    assert isinstance(completed, AnalysisCompleted) and completed.published
    assert completed.direction is Direction.PUT is report.signal.direction
    assert completed.quality_score == report.signal.signal_quality_score
    assert completed.quality_score is not None and 0.0 <= completed.quality_score <= 1.0
    assert completed.data_blocked is False and completed.headline.startswith("PUT  quality")


def test_a_rejected_candidate_never_reports_a_direction_or_a_score(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    rig.analyse(latency_s=7.0)  # too late to publish: the candidate is kept, the signal is not
    (completed,) = rig.of(AnalysisCompleted)
    assert isinstance(completed, AnalysisCompleted) and not completed.published
    assert completed.direction is None and completed.quality_score is None


def test_the_same_candle_can_never_be_signalled_twice(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    first = rig.analyse()
    assert first.published
    again = rig.monitor.run_analysis(rig.feed.boundary_utc, rig.feed.clock.now_utc())  # same target
    assert not again.published and again.signal is None
    assert "already" in again.note.lower() or "duplicate" in again.note.lower()
    assert len(rig.of(SignalPublished)) == 1 and SignalRepository(db).count() == 1


def test_a_late_candle_is_analysed_but_never_published(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    report = rig.analyse(latency_s=7.0)  # 7 s after the target opened: far beyond the 3 s limit
    assert not report.published
    assert "late" in report.note.lower() or "latency" in report.note.lower()
    assert not rig.of(SignalPublished) and SignalRepository(db).count() == 0
    assert (
        report.result is not None and report.result.records
    )  # the rejection is kept for diagnostics
    assert rig.monitor.snapshot().analysis_state == InstrumentPhase.NO_SIGNAL


def test_an_unverified_server_clock_blocks_publication(db: Database) -> None:
    rig = make_rig(
        db, warm=False, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9))
    )
    report = rig.analyse()
    assert not report.published and "clock" in report.note.lower()
    assert not rig.of(SignalPublished)


# ---------------------------------------------------------------------------- failures are contained


def test_a_storage_failure_disables_publishing_but_analysis_continues(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    import binary_bot.services.instrument as module

    real = module.persist_analysis

    def failing(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise DatabaseError("disk full")

    monkeypatch.setattr(module, "persist_analysis", failing)
    report = rig.analyse()
    assert not report.published and "Storage failure" in report.note
    assert not rig.guard.allowed and "disk full" in (rig.guard.reason or "")
    assert not rig.of(SignalPublished)  # a signal that could not be recorded is never released
    errors = [e for e in rig.of(ErrorOccurred) if isinstance(e, ErrorOccurred)]
    assert errors and errors[0].source == "storage"
    assert rig.of(AnalysisCompleted)  # diagnostics keep flowing

    monkeypatch.setattr(module, "persist_analysis", real)  # the disk recovers
    recovered = rig.analyse()
    assert recovered.published and rig.guard.allowed and len(rig.of(SignalPublished)) == 1


def test_a_strategy_exception_is_reported_and_the_instrument_carries_on(db: Database) -> None:
    rig = make_rig(
        db, settings=permissive_settings(), runner=stub_runner(Crashing(), make_idle(SL))
    )
    report = rig.analyse()
    assert report.result is not None and not report.published
    assert any(e.status is StrategyStatus.ERROR for e in report.result.evaluations)
    errors = [e for e in rig.of(ErrorOccurred) if isinstance(e, ErrorOccurred)]
    assert (
        errors
        and errors[0].source == f"strategy.{TC.value}"
        and "strategy bug" in errors[0].message
    )
    assert (
        rig.monitor.analyses_run == 1
        and rig.monitor.snapshot().analysis_state == InstrumentPhase.NO_SIGNAL
    )
    assert rig.analyse().result is not None  # and the next minute works


def test_run_analysis_never_raises_even_if_mt5_returns_nothing(db: Database) -> None:
    rig = make_rig(db)
    boundary, detected = rig.boundary()
    rig.feed.api.rates[rig.feed.broker] = None
    report = rig.monitor.run_analysis(boundary, detected)
    assert not report.published and report.result is None and "error" in report.note
    errors = [e for e in rig.of(ErrorOccurred) if isinstance(e, ErrorOccurred)]
    assert errors and errors[0].source == "instrument.EURUSD"
    snap = rig.monitor.snapshot()
    assert (
        snap.health is HealthStatus.DEGRADED and snap.analysis_state == InstrumentPhase.DATA_BLOCKED
    )


def test_repeated_mt5_failures_degrade_the_instrument_and_are_reported_upstream(
    db: Database,
) -> None:
    rig = make_rig(db)
    rig.feed.api.rates[rig.feed.broker] = None
    for _ in range(2):
        assert rig.monitor.probe_new_candle() is False
    assert rig.sink.failures == [] and rig.monitor.snapshot().health is HealthStatus.OK  # tolerated
    rig.monitor.probe_new_candle()
    assert rig.monitor.snapshot().health is HealthStatus.DEGRADED
    assert rig.sink.failures and rig.sink.failures[0][0] == "EURUSD"
    rig.feed.replace_series(rig.feed.series)  # MT5 answers again
    assert rig.monitor.probe_new_candle() is False
    snap = rig.monitor.snapshot()
    assert snap.health is HealthStatus.OK and "recovered" in snap.health_detail
    assert rig.sink.ok[-1] == "EURUSD"


def test_tick_polling_failures_are_contained(db: Database) -> None:
    rig = make_rig(db)
    rig.feed.api.raise_on_terminal_info = None

    def boom(name: str):  # type: ignore[no-untyped-def]
        raise RuntimeError("tick exploded")

    rig.feed.api.tick = boom  # type: ignore[method-assign]
    for _ in range(3):
        rig.monitor.poll_tick()  # must not raise
    assert rig.monitor.snapshot().health is HealthStatus.DEGRADED and rig.sink.failures


def test_overlapping_analyses_are_dropped_not_queued(db: Database) -> None:
    rig = make_rig(db)
    boundary, detected = rig.boundary()
    assert rig.monitor._analysis_lock.acquire(blocking=False)  # an analysis is "in flight"
    try:
        report = rig.monitor.run_analysis(boundary, detected)
    finally:
        rig.monitor._analysis_lock.release()
    assert report.note == "previous analysis still running" and rig.monitor.analyses_dropped == 1
    assert rig.monitor.analyses_run == 0


# ---------------------------------------------------------------------------- data integrity


def test_a_data_gap_blocks_the_analysis_at_layer_one(db: Database) -> None:
    keep = np.delete(
        np.arange(1200), np.arange(880, 892)
    )  # 12 missing minutes in the recent window
    gappy = subset(ar1_series(1200, 0.0, seed=8, start=MONDAY), keep)
    feed = ScriptedFeed(gappy, forming_index=890)
    rig = make_rig(
        db, feed=feed, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9))
    )
    report = rig.analyse()
    assert report.result is not None and report.result.evaluations == ()  # strategies not consulted
    assert not report.published and "data" in report.note.lower()
    snap = rig.monitor.snapshot()
    assert (
        snap.analysis_state == InstrumentPhase.DATA_BLOCKED and snap.health is HealthStatus.DEGRADED
    )
    assert snap.data_status is DataQualityStatus.GAP_DETECTED
    assert not rig.of(SignalPublished)
    (completed,) = rig.of(AnalysisCompleted)
    assert isinstance(completed, AnalysisCompleted) and completed.data_blocked is True


def test_a_restated_last_candle_invalidates_that_analysis(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    assert rig.analyse().published
    k = rig.feed.index - 1  # the candle the first analysis relied on
    changed = with_close(rig.feed.series, k, round(float(rig.feed.series.close[k]) + 5 * POINT, 5))
    rig.feed.replace_series(changed)
    report = rig.analyse()
    assert not report.published
    assert rig.monitor.snapshot().data_status is DataQualityStatus.INVALID
    assert "restated" in rig.monitor.snapshot().data_status_detail
    assert len(rig.of(SignalPublished)) == 1  # only the first one


def test_restated_history_never_leaves_stale_higher_timeframe_features(db: Database) -> None:
    """A restated candle inside an already-completed M5/M15 bar must change those bars' features."""
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    rig.monitor.prepare()  # the HTF cache is warm, as the scheduler leaves it before a boundary
    k = rig.feed.index - 10  # well inside completed M5 and M15 bars, inside the incremental window
    series = rig.feed.series
    rig.feed.replace_series(with_close(series, k, round(float(series.close[k]) + 500 * POINT, 5)))
    rig.analyse()
    stored = rig.monitor.candles()
    live_view = rig.monitor._features.build(stored)
    truth = LiveFeatureBuilder(rig.settings.features).build(stored)  # no cache: ground truth
    for name in ("close", "ema_fast", "atr"):
        for tf in ("m5", "m15"):
            a, b = getattr(getattr(live_view, tf), name), getattr(getattr(truth, tf), name)
            assert np.array_equal(a, b, equal_nan=True), f"stale {tf}.{name}"


def test_a_gap_beyond_the_incremental_fetch_triggers_a_full_reload(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    assert rig.monitor.stored_candles == 900
    steps = INCREMENTAL_BARS + 20  # the app "slept" through 50 minutes
    report = rig.analyse(steps=steps)
    stored = rig.monitor.candles()
    assert rig.monitor.stored_candles == 900 + steps
    assert np.all(np.diff(stored.time) == 60)  # contiguous: nothing was left out
    assert report.result is not None and report.result.evaluations  # and the data was good enough


def test_a_minute_without_ticks_is_reported_with_the_market_state(db: Database) -> None:
    rig = make_rig(db)
    rig.feed.clock.advance(60)  # a whole minute with no new tick
    rig.monitor.note_missed_candle(rig.feed.boundary_utc)
    snap = rig.monitor.snapshot()
    assert snap.analysis_state == InstrumentPhase.DATA_BLOCKED and rig.monitor.candles_missed == 1
    assert snap.data_status in (DataQualityStatus.STALE, DataQualityStatus.FEED_INTERRUPTED)


def _missed_candle_lines(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == level and "no new M1 candle" in r.getMessage()
    ]


def test_a_repeated_missed_candle_is_logged_once_per_state_not_every_minute(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    """A weekend is ~2900 silent minutes per symbol: one INFO line when the state begins, DEBUG after."""
    rig = make_rig(db)
    with caplog.at_level(logging.DEBUG, logger="binary_bot.instrument"):
        for _ in range(5):
            rig.feed.clock.advance(60)
            rig.monitor.note_missed_candle(rig.feed.boundary_utc)
    assert len(_missed_candle_lines(caplog, logging.INFO)) == 1
    assert len(_missed_candle_lines(caplog, logging.DEBUG)) == 4
    assert rig.monitor.candles_missed == 5  # the counter still counts every minute


def test_a_changed_market_state_is_logged_again(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    rig = make_rig(db)  # Monday: a silent minute is a stalled feed
    saturday = datetime(2027, 1, 23, 12, 0, tzinfo=UTC)
    with caplog.at_level(logging.DEBUG, logger="binary_bot.instrument"):
        rig.feed.clock.advance(60)
        rig.monitor.note_missed_candle(rig.feed.boundary_utc)
        rig.feed.clock.set(saturday)  # the same silence, but now it is the weekend
        rig.monitor.note_missed_candle(rig.feed.boundary_utc)
    lines = _missed_candle_lines(caplog, logging.INFO)
    assert len(lines) == 2 and "MARKET_CLOSED" in lines[1] and "MARKET_CLOSED" not in lines[0]


def test_after_a_good_candle_the_next_gap_is_logged_again(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    with caplog.at_level(logging.DEBUG, logger="binary_bot.instrument"):
        rig.feed.clock.advance(60)
        rig.monitor.note_missed_candle(rig.feed.boundary_utc)
        rig.analyse()  # the feed is back: a normal analysis
        rig.feed.clock.advance(60)
        rig.monitor.note_missed_candle(rig.feed.boundary_utc)
    assert len(_missed_candle_lines(caplog, logging.INFO)) == 2


def test_the_first_tick_seen_after_a_start_is_not_evidence_of_a_live_feed(db: Database) -> None:
    """At start-up the last tick of a closed or quiet market looks "new" to a poller that has never seen
    one. Five of them (one per pair) were enough to 'verify' a bogus server offset (e.g. -10 h on a
    Saturday); only a change observed BETWEEN two of our own polls proves the tick is live."""
    rig = make_rig(db, warm=False)
    seen: list[tuple[float, bool]] = []
    real = rig.monitor._server_clock.observe_tick

    def spy(server_time_s: float, local_utc_epoch_s: float, *, fresh: bool) -> None:
        seen.append((server_time_s, fresh))
        real(server_time_s, local_utc_epoch_s, fresh=fresh)

    rig.monitor._server_clock.observe_tick = spy  # type: ignore[method-assign]
    stale = rig.feed.forming_open - 3600  # an hour old on the server clock, and never changing
    rig.feed.api.ticks[rig.feed.broker] = RawTick(stale, stale * 1000, 1.1, 1.10002)
    for _ in range(5):
        rig.monitor.poll_tick()
    assert seen and all(fresh is False for _, fresh in seen), "an unchanged stale tick is no sample"
    assert rig.server_clock.diagnostics().sample_count == 0

    live = rig.feed.forming_open + 3  # now the feed really ticks
    rig.feed.api.ticks[rig.feed.broker] = RawTick(live, live * 1000, 1.1001, 1.10012)
    seen.clear()
    rig.monitor.poll_tick()
    assert seen == [(float(live), True)], "a change seen between two polls is a genuine sample"


def test_the_monitor_describes_itself_for_the_diagnostics_report(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    before = rig.monitor.diagnostics()
    assert before.scheduler_delay_ms is None and before.analyses_run == 0  # nothing analysed yet
    rig.analyse()
    after = rig.monitor.diagnostics()
    assert after.symbol == "EURUSD" and after.broker_symbol == rig.feed.broker
    assert after.stored_candles == rig.monitor.stored_candles
    assert after.forming_open_server == rig.feed.forming_open
    assert after.last_closed_open_server == rig.feed.last_closed_open
    assert after.bid and after.ask and after.ask > after.bid
    assert after.point == POINT and after.digits == 5
    assert after.analyses_run == 1 and after.candles_missed == 0 and after.analyses_dropped == 0
    assert after.scheduler_delay_ms == pytest.approx(400.0, abs=1.0)
    assert after.data_latency_ms == pytest.approx(400.0, abs=1.0)
    assert after.processing_ms is not None and after.processing_ms >= 0.0
    assert after.health == "OK" and after.data_status == "OK"


def test_the_monitor_remembers_its_slowest_detection_of_a_new_candle(db: Database) -> None:
    """The report must judge the worst boundary of the run, not only the latest one."""
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    assert rig.monitor.diagnostics().scheduler_delay_max_ms is None
    rig.analyse(latency_s=4.0)  # MetaTrader 5 showed the new candle four seconds late
    rig.analyse(latency_s=0.4)
    rig.analyse(latency_s=0.9)
    d = rig.monitor.diagnostics()
    assert d.analyses_run == 3
    assert d.scheduler_delay_ms == pytest.approx(900.0, abs=1.0)  # the latest
    assert d.scheduler_delay_max_ms == pytest.approx(4000.0, abs=1.0)  # the slowest of the run


def test_an_unbound_monitor_describes_itself_without_inventing_values(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    rig.monitor.mark_unavailable("No symbol matching EURUSD found at this broker.")
    d = rig.monitor.diagnostics()
    assert d.broker_symbol is None and d.stored_candles == 0
    assert d.forming_open_server is None and d.last_closed_open_server is None and d.bid is None
    assert d.health == "FAILED" and "No symbol matching" in d.health_detail


def test_ticks_going_silent_show_up_on_the_card_between_analyses(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    rig.analyse()
    assert rig.monitor.snapshot().data_status is DataQualityStatus.OK
    rig.feed.clock.advance(30)  # no new tick for 30 s (limit 20 s)
    snap = rig.monitor.snapshot()
    assert (
        snap.data_status is DataQualityStatus.FEED_INTERRUPTED and "30 s" in snap.data_status_detail
    )
    assert snap.tick_age_seconds == pytest.approx(30.0, abs=0.5)


def test_a_fresh_instrument_says_nothing_has_been_assessed_yet(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    snap = rig.monitor.snapshot()
    assert (
        snap.data_status is DataQualityStatus.PENDING
        and "waiting" in snap.data_status_detail.lower()
    )
    assert (
        snap.bid is None
        and snap.last_closed_candle_server is None
        and snap.health is HealthStatus.UNKNOWN
    )


# ---------------------------------------------------------------------------- live outcome tracking (proxy)


@pytest.mark.parametrize("direction", [CALL, PUT])
def test_outcomes_are_settled_by_the_proxy_model_once_the_target_candle_closes(
    db: Database, direction: Direction
) -> None:
    rig = make_rig(
        db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, direction, 0.9))
    )
    first = rig.analyse()
    assert first.signal is not None
    target_index = rig.feed.index  # the candle the signal is about
    assert SignalRepository(db).pending_outcomes("EURUSD")  # not settled while it is still forming
    assert rig.of(SignalOutcomeResolved) == []
    rig.analyse()  # next boundary: the target candle is now closed
    (event,) = rig.of(SignalOutcomeResolved)
    assert isinstance(event, SignalOutcomeResolved)
    series = rig.feed.series
    o, c = float(series.open[target_index]), float(series.close[target_index])
    expected = (
        OutcomeResult.TIE
        if c == o
        else OutcomeResult.WIN
        if (c > o) == (direction is CALL)
        else OutcomeResult.LOSS
    )
    assert event.outcome.result is expected and event.outcome.model == "proxy-mt5-bid-v1"
    assert event.outcome.entry_price == pytest.approx(
        o
    ) and event.outcome.expiry_price == pytest.approx(c)
    stored = SignalRepository(db).get(first.signal.signal_id)
    assert stored is not None and stored.status is SignalStatus.RESOLVED
    assert len(SignalRepository(db).outcome_rows()) == 1


def test_an_outcome_is_unresolved_when_the_target_candle_is_missing_from_history(
    db: Database,
) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    first = rig.analyse()
    assert first.signal is not None
    k = rig.feed.index  # target candle
    series = rig.feed.series
    keep = np.delete(np.arange(len(series)), k)  # the broker later has no bar for that minute
    rig.feed.replace_series(subset(series, keep))
    rig.feed.index = k + 1
    rig.feed.sync()
    rig.feed.set_tick(0.4)
    rig.monitor.run_analysis(rig.feed.boundary_utc, rig.feed.clock.now_utc())
    (event,) = rig.of(SignalOutcomeResolved)
    assert isinstance(event, SignalOutcomeResolved)
    assert (
        event.outcome.result is OutcomeResult.UNRESOLVED
        and "not in the MT5 history" in event.outcome.note
    )
    stored = SignalRepository(db).get(first.signal.signal_id)
    assert stored is not None and stored.status is SignalStatus.EXPIRED


def test_pending_outcomes_from_a_previous_session_are_settled_after_the_history_loads(
    db: Database,
) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    first = rig.analyse()
    assert first.signal is not None
    # the application is closed and restarted three minutes later
    restarted = make_rig(db, feed=rig.feed, load=False, settings=permissive_settings())
    rig.feed.next_candle(steps=3)
    restarted.monitor.load_history()
    assert list(restarted.of(SignalOutcomeResolved))
    assert not SignalRepository(db).pending_outcomes("EURUSD")


# ---------------------------------------------------------------------------- lifecycle states


def test_suspend_keeps_history_but_stops_the_instrument_until_it_is_reloaded(db: Database) -> None:
    rig = make_rig(db)
    rig.monitor.suspend("MetaTrader 5 connection lost.")
    snap = rig.monitor.snapshot()
    assert not rig.monitor.is_ready() and rig.monitor.stored_candles == 900
    assert snap.analysis_state == InstrumentPhase.INACTIVE and snap.health is HealthStatus.DEGRADED
    rig.monitor.load_history()
    assert rig.monitor.is_ready() and rig.monitor.snapshot().health is HealthStatus.OK


def test_an_unavailable_symbol_is_failed_with_the_reason(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    rig.monitor.mark_unavailable("No symbol matching EURUSD found at this broker.")
    snap = rig.monitor.snapshot()
    assert not rig.monitor.is_ready() and rig.monitor.broker_symbol is None
    assert snap.health is HealthStatus.FAILED and "No symbol" in snap.health_detail
    with pytest.raises(BinaryBotError, match="not bound"):
        rig.monitor.load_history()


def test_dropped_analyses_are_counted(db: Database) -> None:
    rig = make_rig(db)
    rig.monitor.note_dropped()
    rig.monitor.note_dropped()
    assert rig.monitor.analyses_dropped == 2


def test_prepare_is_a_noop_without_history_and_never_raises(db: Database) -> None:
    rig = make_rig(db, load=False, warm=False)
    rig.monitor.prepare()  # not ready: nothing to do
    rig.monitor.load_history()
    rig.monitor.prepare()


def test_snapshots_can_be_read_while_analyses_run_on_another_thread(db: Database) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))
    errors: list[BaseException] = []
    stop = threading.Event()

    def reader() -> None:
        try:
            while not stop.is_set():
                rig.monitor.snapshot()
        except BaseException as exc:  # pragma: no cover - only on a thread-safety bug
            errors.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        for _ in range(5):
            rig.analyse()
    finally:
        stop.set()
        thread.join(timeout=5)
    assert errors == [] and rig.monitor.analyses_run == 5


def test_the_clock_fixture_matches_the_feed_assumptions() -> None:
    feed = ScriptedFeed()
    assert feed.clock.now_utc() - feed.boundary_utc == timedelta(seconds=0.4)
    assert feed.forming_open - feed.last_closed_open == 60


# ---------------------------------------------------------------------------- remaining edge cases


def test_a_monitor_without_a_health_sink_still_tracks_its_own_failures(db: Database) -> None:
    feed = ScriptedFeed()
    client = MarketDataClient(feed.api, feed.clock)
    monitor = InstrumentMonitor(
        "EURUSD",
        settings=AppSettings(),
        client=client,
        server_clock=ServerClock(feed.clock),
        clock=feed.clock,
        db=db,
        bus=EventBus(),
    )
    monitor.bind(client.symbol_spec("EURUSD", feed.broker))
    monitor.load_history()
    feed.api.rates[feed.broker] = None
    for _ in range(3):
        monitor.probe_new_candle()
    assert monitor.snapshot().health is HealthStatus.DEGRADED
    feed.sync()
    assert monitor.probe_new_candle() is False
    assert monitor.snapshot().health is HealthStatus.OK


def test_silent_ticks_during_the_weekly_closure_are_shown_as_market_closed(db: Database) -> None:
    # server time of the first candle: Fri 2027-01-22 08:30, so candle 900 is 23:30 server = 21:30 UTC
    friday_evening = 1_800_606_600
    series = ar1_series(1200, 0.0, seed=8, start=friday_evening)
    rig = make_rig(
        db,
        feed=ScriptedFeed(series),
        settings=permissive_settings(),
        runner=stub_runner(make_idle(TC)),
    )
    assert rig.feed.boundary_utc.isoformat().startswith("2027-01-22T21:30")
    rig.analyse()
    rig.feed.clock.advance(45)  # the weekend has started: no tick for 45 s
    snap = rig.monitor.snapshot()
    assert (
        snap.data_status is DataQualityStatus.MARKET_CLOSED and "weekend" in snap.data_status_detail
    )


def test_a_missing_tick_is_tolerated(db: Database) -> None:
    rig = make_rig(db)
    del rig.feed.api.ticks[rig.feed.broker]
    rig.monitor.poll_tick()  # nothing to read: no crash, no state change
    assert rig.monitor.snapshot().health is HealthStatus.OK


def test_a_failing_feature_warm_up_is_logged_and_the_analysis_still_works(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_idle(TC)))

    def broken(arrays: CandleArrays) -> None:
        raise RuntimeError("warm-up bug")

    monkeypatch.setattr(rig.monitor._features, "prepare", broken)
    rig.monitor.prepare()  # must not raise
    assert rig.analyse().result is not None  # the boundary build computes everything it needs


def test_database_errors_while_settling_outcomes_are_contained(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(db, settings=permissive_settings(), runner=stub_runner(make_stub(TC, CALL, 0.9)))
    assert rig.analyse().published

    def broken_pending(self: SignalRepository, symbol: str | None = None) -> list[object]:
        raise DatabaseError("locked")

    monkeypatch.setattr(SignalRepository, "pending_outcomes", broken_pending)
    assert rig.analyse().result is not None  # the analysis itself is unaffected
    assert rig.of(SignalOutcomeResolved) == []
    monkeypatch.undo()

    def broken_save(self: SignalRepository, outcome: object) -> None:
        raise DatabaseError("locked")

    monkeypatch.setattr(SignalRepository, "save_outcome", broken_save)
    rig.analyse()
    assert rig.of(SignalOutcomeResolved) == []  # not announced because it was not stored


# ------------------------------------------------------------------------------- performance budget
#
# Not a benchmark: generous limits that only a gross regression (an accidental quadratic loop, a leak)
# would break. Measured numbers are printed with `pytest -s`; see docs/TESTING.md.


def _long_feed(minutes: int) -> ScriptedFeed:
    series = ar1_series(2000 + minutes + 20, 0.0, seed=8, start=MONDAY)
    return ScriptedFeed(series=series, broker="EURUSDm", forming_index=2000)


def test_an_analysis_uses_a_small_fraction_of_the_publication_budget(
    db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = make_rig(db, feed=_long_feed(80))
    millis = sorted(
        report.timing.processing_ms
        for report in (rig.analyse() for _ in range(80))
        if report.timing is not None
    )
    assert len(millis) == 80
    p50, p95 = millis[len(millis) // 2], millis[int(len(millis) * 0.95)]
    with capsys.disabled():
        print(
            f"\nanalysis time over 80 minutes, 2000-bar history: p50 {p50:.1f} ms, p95 {p95:.1f} ms"
        )
    budget = (
        rig.settings.filters.max_publication_latency_ms
    )  # 3000 ms from candle open to publication
    assert (
        p95 < 0.10 * budget
    )  # an analysis may use at most a tenth of the budget even on a slow runner


@pytest.mark.slow
def test_memory_stays_flat_over_a_long_run(
    db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    import gc

    import psutil

    rig = make_rig(db, feed=_long_feed(420))
    process = psutil.Process()
    readings: dict[int, float] = {}
    for minute in range(1, 421):
        rig.analyse()
        if minute in (50, 420):
            gc.collect()
            readings[minute] = process.memory_info().rss / 1e6
    growth = readings[420] - readings[50]
    with capsys.disabled():
        print(f"\nmemory after 50 / 420 analyses: {readings[50]:.1f} / {readings[420]:.1f} MB")
    assert len(rig.monitor.candles()) == rig.settings.market.history_bars  # the store is bounded
    assert growth < 30.0  # about seven hours of minutes: no leak per analysis
