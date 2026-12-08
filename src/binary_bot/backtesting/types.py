"""Plain data types shared by the backtesting modules."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from binary_bot.core.enums import Direction, OutcomeResult, StrategyId


@dataclass(frozen=True, slots=True)
class SimulatedTrade:
    """One signal the engine would have published, with its proxy outcome."""

    index: int  # index of the last closed (analysed) candle in the series
    target_open_server: int
    direction: Direction
    quality: float
    n_strategies: int
    strategies: tuple[StrategyId, ...]
    setups: tuple[str, ...]
    trend: str
    volatility: str
    unstable: bool
    hour_server: int  # hour of day of the target candle in *server* time (not UTC)
    outcome: OutcomeResult
    entry: float | None
    expiry: float | None
    net_move_points: float | None
    signal_id: str
    components: Mapping[str, float | None] = field(default_factory=dict)

    @property
    def resolved(self) -> bool:
        return self.outcome in (OutcomeResult.WIN, OutcomeResult.LOSS, OutcomeResult.TIE)


@dataclass(frozen=True, slots=True)
class SimulationSummary:
    first_index: int
    last_index: int
    bars_evaluated: int
    bars_skipped_data_quality: int
    skip_reasons: Mapping[str, int]
    bars_with_candidates: int
    candidates: int
    candidates_by_strategy: Mapping[str, int]
    rejected_by_layer: Mapping[str, int]
    signals: int
    strategy_errors: int


@dataclass(frozen=True, slots=True)
class DataSummary:
    bars: int
    first_server_time: int | None
    last_server_time: int | None
    span_days: float
    rows_removed_invalid: int
    rows_removed_duplicate: int
    rows_reordered: int
    gaps_over_threshold: int
    longest_gap_minutes: int
    point: float
    source: str
    bars_with_spread: int = 0  # bars whose spread is recorded (finite and above 0)
    file_sha256: str = ""  # SHA-256 of the source file's bytes (empty when not read from a file)
    file_bytes: int = 0
