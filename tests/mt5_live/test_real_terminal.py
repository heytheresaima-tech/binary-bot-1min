"""Read-only checks against a REAL MetaTrader 5 terminal. Never run in CI.

Run them yourself on the Windows PC that has the terminal, with the terminal STARTED AND LOGGED IN:

    pytest tests/mt5_live --run-mt5-live -s

Safety, in plain words:

* They only ATTACH to a terminal that is already running and never launch one (if none is running they
  skip and tell you to start it). They never close or restart it; at the end they just detach.
* They read data only. The one write is adding the five pairs to Market Watch (which the application does
  too). Nothing here can trade: the application's MetaTrader calls are limited to an allow-list of read
  functions, and a unit test enforces it.
* They create no files outside pytest's temporary folder and touch none of your settings or data.

What they verify is what docs/MT5_INTEGRATION.md lists as "not verified on a real terminal": connection,
symbol mapping for all five pairs, history, the broker's time convention (the forming candle must be the
current server minute), tick freshness, candle synchronisation across pairs, prompt detection of a new
candle at the minute boundary, terminal reuse (no duplicate launch) and a short run of the whole engine.
The rules that decide pass or fail are in `binary_bot.diagnostics.checks` and are unit-tested; this file
only supplies real data. Expect about 5 minutes (the last test runs two candle boundaries).

The author has not been able to run them, because no terminal was available.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.defaults import SUPPORTED_INSTRUMENTS
from binary_bot.configuration.settings import AppSettings, TerminalSettings
from binary_bot.core.clock import SystemClock
from binary_bot.core.enums import ConnectionState
from binary_bot.core.events import AnalysisCompleted, ErrorOccurred, Event
from binary_bot.diagnostics.checks import (
    CheckResult,
    CheckStatus,
    check_boundary_detection,
    check_terminal_reuse,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from binary_bot.infrastructure.mt5.api import Mt5Gateway, RealMt5Api
from binary_bot.infrastructure.mt5.connection import Mt5ConnectionManager
from binary_bot.infrastructure.mt5.discovery import TerminalCandidate, TerminalDiscovery
from binary_bot.infrastructure.mt5.market_data import MarketDataClient
from binary_bot.market.sessions import is_weekly_closure
from binary_bot.services.runtime import EngineRuntime
from fixtures.live_observations import (
    Observation,
    judge_current_minute,
    judge_observation,
    observe,
    watch_boundary,
)

pytestmark = pytest.mark.mt5_live

FIVE = tuple(SUPPORTED_INSTRUMENTS)
CLOCK = SystemClock()
BOUNDARY_LIMIT_S = 3.0


def show(result: CheckResult) -> None:
    print(f"\n[{result.status.value}] {result.name}: {result.detail}")


def conclude(result: CheckResult) -> None:
    """FAIL fails the test, SKIP skips it (nothing can be concluded now), WARN is shown but passes."""
    show(result)
    if result.status is CheckStatus.SKIP:
        pytest.skip(result.detail)
    assert result.status is not CheckStatus.FAIL, result.detail


# ------------------------------------------------------------------------------------ fixtures


@pytest.fixture(scope="module")
def running_terminal() -> TerminalCandidate:
    pytest.importorskip(
        "MetaTrader5", reason="the MetaTrader5 package exists for 64-bit Windows only"
    )
    discovery = TerminalDiscovery()
    result = discovery.discover()
    if not result.running:
        if result.unreadable_pids:
            pytest.skip(
                "a MetaTrader 5 terminal is running but its path cannot be read (started as "
                "administrator?): run this as the same user, or both elevated"
            )
        pytest.skip(
            "no MetaTrader 5 terminal is running: start it and log in first. These tests only attach "
            "to a running terminal; they never launch one"
        )
    if len(result.running) > 1:
        print(f"\nseveral terminals are running; using {result.running[0].path}")
    return result.running[0]


@pytest.fixture(scope="module")
def gateway(running_terminal: TerminalCandidate) -> Iterator[Mt5Gateway]:
    api = Mt5Gateway(RealMt5Api())
    if not api.initialize(running_terminal.path, timeout_ms=30_000):
        pytest.skip(f"could not attach to {running_terminal.path}: {api.last_error()}")
    yield api
    api.shutdown()  # detaches only; the terminal keeps running


@pytest.fixture(scope="module")
def market(gateway: Mt5Gateway) -> MarketDataClient:
    return MarketDataClient(gateway, CLOCK)


@pytest.fixture(scope="module")
def observation(market: MarketDataClient) -> Observation:
    """About 30 s: history of every pair, then ticks for longer than the freshness limit."""
    return observe(market, FIVE, CLOCK, sleep=time.sleep)


@pytest.fixture(scope="module")
def judged(
    market: MarketDataClient, gateway: Mt5Gateway, observation: Observation
) -> dict[str, CheckResult]:
    results = judge_observation(
        observation,
        expected=FIVE,
        terminal=gateway.terminal_info(),
        weekly_closure=is_weekly_closure(datetime.now(UTC)),
    )
    results.update(judge_current_minute(market, observation, CLOCK, sleep=time.sleep))
    return results


def pair_result(judged: dict[str, CheckResult], kind: str, pair: str) -> CheckResult:
    result = judged.get(f"{kind}:{pair}")
    if result is None:
        pytest.skip(f"{pair} was not observed (see the symbol-mapping test)")
    return result


# ------------------------------------------------------------------------------------- tests


def test_the_terminal_is_connected_to_a_trade_server(judged: dict[str, CheckResult]) -> None:
    conclude(judged["terminal"])


def test_all_five_pairs_resolve_to_this_brokers_symbol_names(
    judged: dict[str, CheckResult],
) -> None:
    conclude(judged["symbols"])


@pytest.mark.parametrize("pair", FIVE)
def test_history_of_each_pair_is_ordered_complete_and_excludes_the_forming_candle(
    judged: dict[str, CheckResult], pair: str
) -> None:
    conclude(pair_result(judged, "history", pair))


def test_the_server_offset_is_measured_from_fresh_ticks(judged: dict[str, CheckResult]) -> None:
    conclude(judged["offset"])


@pytest.mark.parametrize("pair", FIVE)
def test_the_forming_candle_of_each_pair_is_the_current_server_minute(
    judged: dict[str, CheckResult], pair: str
) -> None:
    """The proof of the time convention: bar times are the broker's clock, as the offset says."""
    conclude(pair_result(judged, "minute", pair))


def test_ticks_are_fresh(judged: dict[str, CheckResult]) -> None:
    conclude(judged["ticks"])


def test_the_five_pairs_agree_about_the_current_candle(judged: dict[str, CheckResult]) -> None:
    result = judged["sync"]
    show(result)
    if result.status is CheckStatus.SKIP:
        pytest.skip(result.detail)
    # A one-minute difference was already retried three times, so it is persistent, not a boundary.
    assert result.status is CheckStatus.PASS, result.detail


def test_a_new_candle_is_detected_promptly_at_the_minute_boundary(
    market: MarketDataClient, judged: dict[str, CheckResult], observation: Observation
) -> None:
    if judged["ticks"].status is not CheckStatus.PASS:
        pytest.skip("ticks are not flowing on every pair: the market may be closed")

    def forming(pair: str) -> int | None:
        snapshot = market.snapshot(observation.brokers[pair], 1)
        return None if snapshot is None else snapshot.forming.time

    delays, never = watch_boundary(
        forming,
        sorted(observation.brokers),
        now=lambda: CLOCK.now_utc().timestamp(),
        sleep=time.sleep,
    )
    assert not never, f"no new candle within 80 s on: {', '.join(never)}"
    result = check_boundary_detection(delays, limit_s=BOUNDARY_LIMIT_S)
    show(result)
    # Slower than the engine's own lateness limit means every signal would be rejected as late, so a
    # mere WARN is a failure here (the check grades severity; this test asks "is it fast enough?").
    assert result.status is CheckStatus.PASS, result.detail


def test_the_application_attaches_to_the_running_terminal_and_never_starts_a_second_one(
    running_terminal: TerminalCandidate,
) -> None:
    discovery = TerminalDiscovery()
    before = {c.running_pid for c in discovery.running_terminals() if c.running_pid}
    manager = Mt5ConnectionManager(
        Mt5Gateway(RealMt5Api()),
        TerminalSettings(auto_launch=False),  # attach only: launching is not allowed here
        discovery,
        CLOCK,
        wait_for_broker_s=30.0,
    )
    deadline = time.monotonic() + 90.0
    while manager.state not in (ConnectionState.CONNECTED, ConnectionState.ERROR):
        assert time.monotonic() < deadline, "the connection did not settle within 90 s"
        time.sleep(min(manager.step(), 2.0))
    snapshot = manager.snapshot()
    after = {c.running_pid for c in discovery.running_terminals() if c.running_pid}
    try:
        assert manager.state is ConnectionState.CONNECTED, f"{snapshot.reason}: {snapshot.detail}"
        conclude(
            check_terminal_reuse(
                before,
                after,
                reused_running_terminal=snapshot.reused_running_terminal,
                launched_by_us=snapshot.launched_by_us,
            )
        )
    finally:
        manager.shutdown()  # detaches; close_terminal_on_exit is off, so the terminal stays open


@pytest.mark.slow
def test_the_whole_engine_runs_two_candle_boundaries_on_the_real_terminal(
    running_terminal: TerminalCandidate, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Every thread of the application against the real terminal for about two minutes.

    Read-only: it attaches (auto-launch off), keeps its database in a temporary folder, saves no
    settings and shows nothing to anyone; the analyses and any signal exist only inside this test.
    """
    if is_weekly_closure(datetime.now(UTC)):
        pytest.skip("the market is closed for the weekend")
    folder = tmp_path_factory.mktemp("live-engine")
    db = Database(folder / "live.sqlite3")
    apply_migrations(db)
    bus, events = EventBus(), []
    bus.subscribe(Event, events.append)
    settings = AppSettings(
        terminal=TerminalSettings(auto_launch=False, terminal_path=running_terminal.path)
    )
    runtime = EngineRuntime(settings, db, bus, CLOCK, RealMt5Api())
    runtime.start()
    try:
        deadline = time.monotonic() + 300.0
        while time.monotonic() < deadline:
            ready = [s for s, m in runtime.monitors.items() if m.is_ready()]
            done = [e for e in list(events) if isinstance(e, AnalysisCompleted)]
            per_symbol = {s: sum(1 for e in done if e.symbol == s) for s in ready}
            if ready and all(count >= 2 for count in per_symbol.values()):
                break
            time.sleep(1.0)
        connection = runtime.connection()
        ready = [s for s, m in runtime.monitors.items() if m.is_ready()]
        done = [e for e in list(events) if isinstance(e, AnalysisCompleted)]
        print(f"\nconnection: {connection.state.value}; instruments ready: {ready}")
        for symbol in ready:
            mine = [e for e in done if e.symbol == symbol]
            delays = [round(e.timing.scheduler_delay_ms) for e in mine]
            print(
                f"  {symbol}: {len(mine)} analyses, scheduler delay ms {delays}, "
                f"processing ms {[round(e.timing.processing_ms) for e in mine]}"
            )
        assert connection.state is ConnectionState.CONNECTED, (
            f"{connection.reason}: {connection.detail}"
        )
        assert len(ready) >= 1, "no instrument became ready: " + str(
            {s: m.snapshot().health_detail for s, m in runtime.monitors.items()}
        )
        assert all(sum(1 for e in done if e.symbol == s) >= 2 for s in ready), (
            "not every ready instrument completed two analyses in 5 minutes"
        )
        worst = max(e.timing.scheduler_delay_ms for e in done)
        assert worst < 3000.0, f"a new candle was detected {worst:.0f} ms after the boundary"
        fatal = [e for e in list(events) if isinstance(e, ErrorOccurred) and e.fatal]
        assert not fatal, [e.message for e in fatal]
    finally:
        runtime.stop(timeout_s=15.0)
        db.close()
    still_running = [c for c in TerminalDiscovery().running_terminals() if c.running_pid]
    assert still_running, "the terminal was closed by the application: it must never do that"
