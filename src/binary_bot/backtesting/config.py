"""Backtest configuration (validated, JSON-serialisable, independent of the live app settings)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, frozen=True)


class SplitConfig(_Model):
    """Chronological train / validation / out-of-sample split (never shuffled)."""

    train_fraction: float = Field(default=0.50, gt=0.0, lt=1.0)
    validation_fraction: float = Field(default=0.25, gt=0.0, lt=1.0)
    #: bars dropped at each partition boundary so no decision straddles two partitions
    embargo_bars: int = Field(default=60, ge=0, le=5000)

    @model_validator(mode="after")
    def _fractions(self) -> SplitConfig:
        if self.train_fraction + self.validation_fraction >= 0.95:
            raise ValueError("train + validation must leave at least 5% for the out-of-sample test")
        return self


class WalkForwardConfig(_Model):
    enabled: bool = True
    train_bars: int = Field(default=40_000, ge=500)
    test_bars: int = Field(default=10_000, ge=100)
    step_bars: int | None = Field(
        default=None, ge=100
    )  # default: test_bars (non-overlapping tests)
    anchored: bool = False  # True: the training window always starts at the first bar
    embargo_bars: int = Field(default=60, ge=0, le=5000)


class BacktestConfig(_Model):
    symbol: str = "EURUSD"
    label: str = ""
    point: float | None = Field(default=None, gt=0.0)  # price step; inferred from the data if None
    max_bars: int | None = Field(default=None, ge=1000)  # evaluate only the most recent N bars
    simulated_latency_ms: int = Field(default=300, ge=0, le=60_000)
    #: publication thresholds tried by the selection procedure (quality score >= threshold)
    threshold_grid: tuple[float, ...] = (0.55, 0.60, 0.65, 0.70, 0.75, 0.80)
    min_trades_conclusive: int = Field(default=300, ge=10)
    min_trades_selection: int = Field(default=40, ge=5)
    min_segment_trades: int = Field(default=30, ge=5)
    confidence: float = Field(default=0.95, gt=0.5, lt=1.0)
    split: SplitConfig = Field(default_factory=SplitConfig)
    walk_forward: WalkForwardConfig = Field(default_factory=WalkForwardConfig)
    surrogates: int = Field(default=0, ge=0, le=500)
    surrogate_block: int = Field(default=30, ge=1, le=500)
    causality_checks: int = Field(default=25, ge=0, le=500)
    seed: int = 12345
    #: Spread (points) assumed on every bar that has no recorded spread. None = no assumption: the live
    #: spread filter then cannot be applied to those bars and the report says so (audit finding F5).
    assumed_spread_points: float | None = Field(default=None, gt=0.0, le=500.0)
    #: How many hypotheses are being tested in total (instruments, settings variants tried, ...). A
    #: CANDIDATE verdict then needs p < 0.05 / family_size instead of p < 0.05 (Bonferroni).
    family_size: int = Field(default=1, ge=1, le=100)
    #: Bars compared per group (bars with a signal, other bars) between the whole-history features of
    #: the backtest and the live window of the application (audit finding F10). 0 switches it off.
    parity_checks: int = Field(default=50, ge=0, le=1000)

    @model_validator(mode="after")
    def _grid(self) -> BacktestConfig:
        if not self.threshold_grid or any(not 0.0 <= t <= 1.0 for t in self.threshold_grid):
            raise ValueError("threshold_grid must contain values in [0, 1]")
        return self
