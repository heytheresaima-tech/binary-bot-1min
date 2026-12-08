"""Pure presentation helpers (no Qt): text formats and the colour *tone* of each state.

A *tone* is a semantic colour name (ok / warn / bad / info / neutral / call / put); the theme maps
tones to concrete colours, so state-to-colour decisions stay testable without any widget.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from binary_bot.core.enums import (
    SCORE_LABEL,
    ClockStatus,
    ConnectionState,
    DataQualityStatus,
    Direction,
    EngineState,
    HealthStatus,
    InstrumentPhase,
    OutcomeResult,
    StrategyId,
    StrategyStatus,
)

DASH = "\u2014"
PROXY_NOTE = "proxy settlement on MT5 candles - not a broker result"
SCORE_TOOLTIP = SCORE_LABEL

STRATEGY_NAMES: dict[str, str] = {
    StrategyId.STRUCTURE_LIQUIDITY.value: "Structure & Liquidity",
    StrategyId.TREND_CONTINUATION.value: "Trend Continuation",
    StrategyId.VOLATILITY_MOMENTUM.value: "Volatility & Momentum",
    StrategyId.ADVANCED_PRICE_ACTION.value: "Advanced Price Action",
    StrategyId.STATISTICAL_REVERSION.value: "Statistical Mean Reversion",
}


def strategy_name(strategy_id: str | StrategyId) -> str:
    key = strategy_id.value if isinstance(strategy_id, StrategyId) else str(strategy_id)
    return STRATEGY_NAMES.get(key, key.replace("_", " ").title())


def humanize(value: str) -> str:
    """STRONG_UPTREND -> Strong uptrend."""
    return value.replace("_", " ").capitalize()


NO_SIGNAL_PREFIX = "NO SIGNAL:"


def reason_text(headline: str) -> str:
    """The engine's one-line verdict without its leading ``NO SIGNAL:``.

    A card already says NO SIGNAL in its chip; the narrow line below it should start with the reason.
    """
    text = headline.strip()
    if text.upper().startswith(NO_SIGNAL_PREFIX):
        text = text[len(NO_SIGNAL_PREFIX) :].strip() or text.rstrip(":")  # never an empty line
    return text[:1].upper() + text[1:]


# ----------------------------------------------------------------------------- numbers and time


def fmt_price(value: float | None, digits: int = 5) -> str:
    return DASH if value is None else f"{value:.{max(0, digits)}f}"


def fmt_spread_points(bid: float | None, ask: float | None, digits: int) -> str:
    """Spread in *pips* (5-digit and 3-digit symbols: a pip is ten points)."""
    if bid is None or ask is None or ask < bid:
        return DASH
    points = (ask - bid) * 10**digits
    pip_factor = 10.0 if digits in (3, 5) else 1.0
    return f"{points / pip_factor:.1f} pip"


def fmt_score(value: float | None) -> str:
    return DASH if value is None else f"{value:.2f}"


def fmt_pct(value: float | None, places: int = 1) -> str:
    return DASH if value is None else f"{value * 100:.{places}f}%"


def fmt_ms(value: float | None) -> str:
    if value is None:
        return DASH
    return f"{value:.0f} ms" if value < 1000 else f"{value / 1000:.2f} s"


def fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return DASH
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 60:.0f} min"


def fmt_countdown(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 60:02d}:{total % 60:02d}"


def fmt_utc(moment: datetime | None, *, date: bool = False) -> str:
    if moment is None:
        return DASH
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S" if date else "%H:%M:%S")


def fmt_local(moment: datetime | None, *, date: bool = False) -> str:
    if moment is None:
        return DASH
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S" if date else "%H:%M:%S")


def fmt_offset(seconds: int | None) -> str:
    """Server offset as ``UTC+02:00``; ``unverified`` when it has not been measured."""
    if seconds is None:
        return "unverified"
    sign = "+" if seconds >= 0 else "-"
    minutes = abs(seconds) // 60
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def seconds_until(moment: datetime, now: datetime) -> float:
    return (moment - now).total_seconds()


def expiry_moment(target_open_utc: datetime | None, expiry_seconds: int) -> datetime | None:
    return None if target_open_utc is None else target_open_utc + timedelta(seconds=expiry_seconds)


def direction_text(direction: Direction | str) -> str:
    value = direction.value if isinstance(direction, Direction) else str(direction)
    return {"CALL": "\u25b2 CALL", "PUT": "\u25bc PUT"}.get(value, value)


# ----------------------------------------------------------------------------- tones


def tone_for_direction(direction: Direction | str) -> str:
    value = direction.value if isinstance(direction, Direction) else str(direction)
    return {"CALL": "call", "PUT": "put"}.get(value, "neutral")


def tone_for_health(status: HealthStatus) -> str:
    return {
        HealthStatus.OK: "ok",
        HealthStatus.DEGRADED: "warn",
        HealthStatus.FAILED: "bad",
        HealthStatus.UNKNOWN: "neutral",
    }.get(status, "neutral")


def tone_for_connection(state: ConnectionState) -> str:
    if state is ConnectionState.CONNECTED:
        return "ok"
    if state in (ConnectionState.ERROR,):
        return "bad"
    if state in (ConnectionState.DEGRADED, ConnectionState.RECONNECTING):
        return "warn"
    if state is ConnectionState.DISCONNECTED:
        return "neutral"
    return "info"  # discovering / starting / connecting: in progress


def tone_for_engine(state: EngineState) -> str:
    return {
        EngineState.RUNNING: "ok",
        EngineState.DEGRADED: "warn",
        EngineState.ERROR: "bad",
        EngineState.STARTING: "info",
        EngineState.WAITING_FOR_MT5: "info",
        EngineState.STOPPING: "neutral",
        EngineState.STOPPED: "neutral",
    }.get(state, "neutral")


def tone_for_data(status: DataQualityStatus) -> str:
    if status is DataQualityStatus.OK:
        return "ok"
    if status in (DataQualityStatus.PENDING, DataQualityStatus.MARKET_CLOSED):
        return "neutral"
    if status in (DataQualityStatus.INVALID, DataQualityStatus.FEED_INTERRUPTED):
        return "bad"
    return "warn"


def tone_for_clock(status: ClockStatus) -> str:
    return {
        ClockStatus.VERIFIED: "ok",
        ClockStatus.DRIFT_WARNING: "warn",
        ClockStatus.DRIFT_EXCESSIVE: "bad",
        ClockStatus.UNVERIFIED: "neutral",
    }[status]


def tone_for_phase(phase: str) -> str:
    return {
        InstrumentPhase.SIGNAL.value: "info",
        InstrumentPhase.ANALYZING.value: "info",
        InstrumentPhase.LOADING_HISTORY.value: "info",
        InstrumentPhase.DATA_BLOCKED.value: "warn",
    }.get(phase, "neutral")


def tone_for_strategy(status: StrategyStatus) -> str:
    return {
        StrategyStatus.TRIGGERED: "ok",
        StrategyStatus.ERROR: "bad",
        StrategyStatus.VETOED: "warn",
        StrategyStatus.INSUFFICIENT_DATA: "warn",
    }.get(status, "neutral")


def tone_for_outcome(result: OutcomeResult | None) -> str:
    if result is None:
        return "info"
    return {
        OutcomeResult.WIN: "ok",
        OutcomeResult.LOSS: "bad",
        OutcomeResult.TIE: "neutral",
        OutcomeResult.UNRESOLVED: "warn",
    }[result]


def outcome_text(result: OutcomeResult | None) -> str:
    """Short label; always qualified as a proxy so it is never read as a broker result."""
    if result is None:
        return "PENDING"
    return f"{result.value} (proxy)" if result is not OutcomeResult.UNRESOLVED else "UNRESOLVED"
