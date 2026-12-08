"""Domain enumerations shared by every layer. Pure Python, no third-party imports."""

from __future__ import annotations

from enum import IntEnum, StrEnum


class Direction(StrEnum):
    """Signal direction for a one-minute binary-style expiry."""

    CALL = "CALL"
    PUT = "PUT"

    @property
    def opposite(self) -> Direction:
        return Direction.PUT if self is Direction.CALL else Direction.CALL

    @property
    def sign(self) -> int:
        return 1 if self is Direction.CALL else -1


class Timeframe(IntEnum):
    """Supported analysis timeframes; the value is the bar length in seconds."""

    M1 = 60
    M5 = 300
    M15 = 900

    @property
    def label(self) -> str:
        return self.name


class ConnectionState(StrEnum):
    DISCONNECTED = "DISCONNECTED"
    DISCOVERING = "DISCOVERING"
    STARTING_TERMINAL = "STARTING_TERMINAL"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    RECONNECTING = "RECONNECTING"
    ERROR = "ERROR"


class EngineState(StrEnum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    WAITING_FOR_MT5 = "WAITING_FOR_MT5"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    STOPPING = "STOPPING"
    ERROR = "ERROR"


class HealthStatus(StrEnum):
    OK = "OK"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class InstrumentPhase(StrEnum):
    """What one instrument's monitor is doing right now (shown on the instrument card)."""

    INACTIVE = "INACTIVE"  # not bound: no MT5 connection or symbol unresolved
    LOADING_HISTORY = "LOADING_HISTORY"
    WAITING_FOR_CANDLE = "WAITING_FOR_CANDLE"
    ANALYZING = "ANALYZING"
    NO_SIGNAL = "NO_SIGNAL"
    SIGNAL = "SIGNAL"
    DATA_BLOCKED = "DATA_BLOCKED"  # layer 1 refused the data; strategies were not consulted


class ClockStatus(StrEnum):
    """Result of comparing the Windows clock against MT5 tick timestamps."""

    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    DRIFT_WARNING = "DRIFT_WARNING"
    DRIFT_EXCESSIVE = "DRIFT_EXCESSIVE"


class DataQualityStatus(StrEnum):
    PENDING = "PENDING"  # nothing assessed yet (e.g. waiting for the first candle boundary)
    OK = "OK"
    INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
    GAP_DETECTED = "GAP_DETECTED"
    STALE = "STALE"
    INVALID = "INVALID"
    FEED_INTERRUPTED = "FEED_INTERRUPTED"
    MARKET_CLOSED = "MARKET_CLOSED"


class TrendRegime(StrEnum):
    STRONG_UPTREND = "STRONG_UPTREND"
    STRONG_DOWNTREND = "STRONG_DOWNTREND"
    WEAK_TREND = "WEAK_TREND"
    SIDEWAYS = "SIDEWAYS"
    INDETERMINATE = "INDETERMINATE"


class VolatilityLevel(StrEnum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    EXTREME = "EXTREME"
    UNKNOWN = "UNKNOWN"


class VolatilityTrend(StrEnum):
    EXPANDING = "EXPANDING"
    CONTRACTING = "CONTRACTING"
    STABLE = "STABLE"
    UNKNOWN = "UNKNOWN"


class StrategyId(StrEnum):
    STRUCTURE_LIQUIDITY = "structure_liquidity"
    TREND_CONTINUATION = "trend_continuation"
    VOLATILITY_MOMENTUM = "volatility_momentum"
    ADVANCED_PRICE_ACTION = "advanced_price_action"
    STATISTICAL_REVERSION = "statistical_reversion"


class SetupStyle(StrEnum):
    """Nature of a setup: trades *with* the prevailing move or fades it."""

    CONTINUATION = "CONTINUATION"
    REVERSAL = "REVERSAL"


class StrategyStatus(StrEnum):
    TRIGGERED = "TRIGGERED"
    NO_SETUP = "NO_SETUP"
    VETOED = "VETOED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    DISABLED = "DISABLED"
    ERROR = "ERROR"


class FilterLayer(StrEnum):
    """The ten validation layers, in evaluation order."""

    DATA_INTEGRITY = "L1_data_integrity"
    MARKET_REGIME = "L2_market_regime"
    STRUCTURAL_CONFIRMATION = "L3_structural_confirmation"
    MOMENTUM_CONFIRMATION = "L4_momentum_confirmation"
    VOLATILITY_VALIDATION = "L5_volatility_validation"
    CANDLE_QUALITY = "L6_candle_quality"
    STRATEGY_AGREEMENT = "L7_strategy_agreement"
    CONFLICT_RESOLUTION = "L8_conflict_resolution"
    DUPLICATE_PREVENTION = "L9_duplicate_prevention"
    PUBLICATION_GATE = "L10_publication_gate"


class OutcomeResult(StrEnum):
    WIN = "WIN"
    LOSS = "LOSS"
    TIE = "TIE"
    UNRESOLVED = "UNRESOLVED"


class SignalStatus(StrEnum):
    PUBLISHED = "PUBLISHED"
    RESOLVED = "RESOLVED"
    EXPIRED = "EXPIRED"


class ScoreType(StrEnum):
    """Quality scores are explicitly NOT calibrated win probabilities."""

    SIGNAL_QUALITY_NOT_WIN_PROBABILITY = "SIGNAL_QUALITY_NOT_WIN_PROBABILITY"


SCORE_LABEL = "Signal Quality Score \u2014 Not Win Probability"
