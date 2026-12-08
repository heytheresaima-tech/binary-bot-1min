"""TEST SUPPORT for the live-terminal suite: observe a (real or simulated) terminal, then let the shared
checks in `binary_bot.diagnostics.checks` judge what was seen.

The clock and the sleep function are injected, so the same code runs against a real terminal in real time
(`tests/mt5_live`) and instantly against the clock-driven module double in `tests/unit`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from binary_bot.core.clock import Clock, ServerClock
from binary_bot.core.exceptions import SymbolMappingError
from binary_bot.diagnostics.checks import (
    CheckResult,
    CheckStatus,
    check_candle_synchronisation,
    check_forming_candle_is_current_minute,
    check_history,
    check_server_offset,
    check_symbol_mapping,
    check_terminal_connected,
    check_tick_freshness,
)
from binary_bot.infrastructure.mt5.market_data import MarketDataClient, MarketSnapshot
from binary_bot.infrastructure.mt5.types import TerminalStatus
from binary_bot.market.symbols import SymbolResolution

M1 = 60.0


@dataclass(slots=True)
class Observation:
    resolutions: dict[str, SymbolResolution]
    snapshots: dict[str, MarketSnapshot] = field(default_factory=dict)
    brokers: dict[str, str] = field(default_factory=dict)
    tick_ages_s: dict[str, float | None] = field(default_factory=dict)
    unavailable: dict[str, str] = field(default_factory=dict)
    server_clock: ServerClock | None = None


def observe(
    market: MarketDataClient,
    logicals: Sequence[str],
    clock: Clock,
    *,
    sleep: Callable[[float], None],
    closed_bars: int = 500,
    tick_seconds: float = 25.0,  # longer than the 20 s freshness limit, or a frozen feed looks fresh
    poll_s: float = 0.25,
) -> Observation:
    """Resolve the pairs, load history for each, then watch ticks for a while (offset and freshness).

    The only write to the terminal is what the application does too: adding a pair to Market Watch.
    """
    observation = Observation(market.resolve_symbols(logicals))
    for logical, resolution in observation.resolutions.items():
        if not resolution.ok or resolution.broker_symbol is None or resolution.ambiguous:
            continue
        broker = resolution.broker_symbol
        try:
            market.symbol_spec(logical, broker)
        except SymbolMappingError as exc:
            observation.unavailable[logical] = str(exc)
            continue
        snapshot = market.snapshot(broker, closed_bars)
        if snapshot is None:
            observation.unavailable[logical] = "the terminal returned no candles"
            continue
        observation.brokers[logical] = broker
        observation.snapshots[logical] = snapshot

    server_clock = ServerClock(clock)
    previous: dict[str, object] = {}
    last_change: dict[str, float] = {}
    started = clock.monotonic()
    while clock.monotonic() - started < tick_seconds:
        for logical, broker in observation.brokers.items():
            tick = market.poll_tick(broker, previous.get(logical))  # type: ignore[arg-type]
            if tick is None:
                continue
            server_clock.observe_tick(
                tick.server_time_s,
                tick.received_utc.timestamp(),
                fresh=tick.changed and logical in previous,  # the first tick we read proves nothing
            )
            if tick.changed:
                last_change[logical] = tick.received_monotonic
            previous[logical] = tick
        sleep(poll_s)
    now = clock.monotonic()
    observation.tick_ages_s = {
        logical: (now - last_change[logical] if logical in last_change else None)
        for logical in observation.brokers
    }
    observation.server_clock = server_clock
    return observation


def watch_boundary(
    forming_open: Callable[[str], int | None],
    pairs: Sequence[str],
    *,
    now: Callable[[], float],
    sleep: Callable[[float], None],
    poll_s: float = 0.2,
    timeout_s: float = 80.0,
) -> tuple[dict[str, float], list[str]]:
    """Seconds after the next PC-clock minute boundary at which each pair's forming candle changed.

    Returns (delays, pairs that never changed within the timeout).
    """
    if (boundary_in := (now() // M1 + 1) * M1 - now()) < 5.0:  # too close: start a minute later
        sleep(boundary_in + 5.0)
    baseline = {pair: forming_open(pair) for pair in pairs}
    boundary = (now() // M1 + 1) * M1
    delays: dict[str, float] = {}
    while now() < boundary + timeout_s and len(delays) < len(pairs):
        sleep(poll_s)
        moment = now()
        if moment < boundary:
            continue
        for pair in pairs:
            if pair in delays:
                continue
            current, before = forming_open(pair), baseline[pair]
            if current is not None and before is not None and current > before:
                delays[pair] = moment - boundary
    return delays, [pair for pair in pairs if pair not in delays]


def forming_opens(observation: Observation) -> Mapping[str, int]:
    return {logical: snap.forming.time for logical, snap in observation.snapshots.items()}


def fresh_forming_opens(
    market: MarketDataClient, brokers: Mapping[str, str], clock: Clock
) -> tuple[dict[str, int], float]:
    """The forming candle of every pair read back-to-back, and the PC time (epoch s) right after."""
    opens: dict[str, int] = {}
    for logical, broker in brokers.items():
        snapshot = market.snapshot(broker, 1)
        if snapshot is not None:
            opens[logical] = snapshot.forming.time
    return opens, clock.now_utc().timestamp()


def judge_current_minute(
    market: MarketDataClient,
    observation: Observation,
    clock: Clock,
    *,
    sleep: Callable[[float], None],
    tick_limit_s: float = 20.0,
    attempts: int = 3,
    wait_s: float = 3.0,
) -> dict[str, CheckResult]:
    """ "Forming candle = current server minute" per pair, and cross-pair synchronisation.

    A minute change in the middle of the observation shows up as a WARN; the checks are repeated a few
    seconds later and only the last attempt counts, so a boundary crossing cannot cause a false alarm
    while a persistent problem is still reported.
    """
    assert observation.server_clock is not None
    results: dict[str, CheckResult] = {}
    for attempt in range(attempts):
        opens, taken = fresh_forming_opens(market, observation.brokers, clock)
        diag = observation.server_clock.diagnostics()
        moment = datetime.fromtimestamp(taken, tz=UTC)
        results = {
            f"minute:{logical}": check_forming_candle_is_current_minute(
                opens[logical],
                moment,
                diag.server_offset_seconds,
                tick_age_s=observation.tick_ages_s.get(logical),
                tick_limit_s=tick_limit_s,
            )
            for logical in opens
        }
        results["sync"] = check_candle_synchronisation(opens)
        if (
            not any(r.status is CheckStatus.WARN for r in results.values())
            or attempt == attempts - 1
        ):
            break
        sleep(wait_s)
    return results


def judge_observation(
    observation: Observation,
    *,
    expected: Sequence[str],
    terminal: TerminalStatus | None,
    weekly_closure: bool,
    tick_limit_s: float = 20.0,
    history_min: int = 400,
    needed_bars: int = 2000,
    min_bars: int = 600,
) -> dict[str, CheckResult]:
    """Everything that can be judged from one observation (no timing-critical parts)."""
    assert observation.server_clock is not None
    results: dict[str, CheckResult] = {}
    if terminal is not None:
        results["terminal"] = check_terminal_connected(
            connected=terminal.connected,
            build=terminal.build,
            max_bars=terminal.max_bars,
            ping_ms=terminal.ping_ms,
            needed_bars=needed_bars,
            min_bars=min_bars,
        )
    results["symbols"] = check_symbol_mapping(observation.resolutions, expected)
    for logical, snapshot in observation.snapshots.items():
        results[f"history:{logical}"] = check_history(
            snapshot.closed, snapshot.forming.time, min_bars=history_min
        )
    results["offset"] = check_server_offset(observation.server_clock.diagnostics())
    results["ticks"] = check_tick_freshness(
        observation.tick_ages_s, limit_s=tick_limit_s, weekly_closure=weekly_closure
    )
    return results
