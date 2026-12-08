"""Validated configuration models (pydantic) and an atomic JSON settings store.

Settings are grouped: terminal, market, features, regime, strategies, filters, UI, logging, data.
Unknown keys are rejected so typos never silently change behaviour.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from binary_bot.configuration.defaults import (
    APP_DIR_NAME,
    DATA_DIR_ENV,
    SUPPORTED_INSTRUMENTS,
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# --------------------------------------------------------------------------- terminal / market


class TerminalSettings(_Model):
    terminal_path: str | None = None
    auto_launch: bool = True
    connect_timeout_seconds: int = Field(default=60, ge=5, le=300)
    reconnect_initial_seconds: float = Field(default=1.0, gt=0.0, le=60.0)
    reconnect_max_seconds: float = Field(default=60.0, ge=1.0, le=600.0)
    health_check_interval_seconds: float = Field(default=5.0, ge=1.0, le=60.0)
    #: Only ever applies to a terminal this application launched itself.
    close_terminal_on_exit: bool = False

    @field_validator("terminal_path")
    @classmethod
    def _normalise_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().strip('"')
        return value or None

    @model_validator(mode="after")
    def _backoff_order(self) -> TerminalSettings:
        if self.reconnect_max_seconds < self.reconnect_initial_seconds:
            raise ValueError("reconnect_max_seconds must be >= reconnect_initial_seconds")
        return self


class MarketSettings(_Model):
    instruments: list[str] = Field(default_factory=lambda: list(SUPPORTED_INSTRUMENTS))
    symbol_overrides: dict[str, str] = Field(default_factory=dict)
    history_bars: int = Field(default=2000, ge=600, le=20000)
    poll_interval_seconds: float = Field(default=1.0, ge=0.25, le=10.0)
    boundary_poll_interval_ms: int = Field(default=200, ge=50, le=1000)
    max_analysis_queue: int = Field(default=32, ge=5, le=500)
    worker_threads: int = Field(default=3, ge=1, le=8)

    @field_validator("instruments")
    @classmethod
    def _validate_instruments(cls, value: list[str]) -> list[str]:
        cleaned = [v.strip().upper() for v in value]
        if not cleaned:
            raise ValueError("at least one instrument must be enabled")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("instruments must be unique")
        unknown = [v for v in cleaned if v not in SUPPORTED_INSTRUMENTS]
        if unknown:
            raise ValueError(
                f"unsupported instruments: {unknown}; supported: {SUPPORTED_INSTRUMENTS}"
            )
        return cleaned

    @field_validator("symbol_overrides")
    @classmethod
    def _validate_overrides(cls, value: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for key, broker in value.items():
            logical = key.strip().upper()
            if logical not in SUPPORTED_INSTRUMENTS:
                raise ValueError(f"override for unsupported instrument {key!r}")
            broker = broker.strip()
            if (
                not broker
                or len(broker) > 32
                or not all(c.isalnum() or c in "._-#" for c in broker)
            ):
                raise ValueError(f"invalid broker symbol for {logical}: {broker!r}")
            out[logical] = broker
        return out


# --------------------------------------------------------------------------- features / regime


class FeatureSettings(_Model):
    ema_fast: int = Field(default=8, ge=2, le=50)
    ema_mid: int = Field(default=21, ge=3, le=100)
    ema_slow: int = Field(default=55, ge=5, le=300)
    atr_period: int = Field(default=14, ge=2, le=100)
    atr_short: int = Field(default=5, ge=2, le=50)
    atr_long: int = Field(default=50, ge=10, le=300)
    adx_period: int = Field(default=14, ge=2, le=100)
    atr_pct_window: int = Field(default=1000, ge=200, le=5000)
    atr_pct_min_periods: int = Field(default=200, ge=50, le=1000)
    rv_window: int = Field(default=30, ge=5, le=300)
    er_window: int = Field(default=30, ge=5, le=300)
    slope_window: int = Field(default=30, ge=5, le=300)
    z_window: int = Field(default=60, ge=10, le=500)
    roc_fast: int = Field(default=3, ge=1, le=20)
    roc_slow: int = Field(default=10, ge=3, le=60)
    persistence_window: int = Field(default=10, ge=4, le=60)
    breakout_lookback: int = Field(default=20, ge=5, le=100)
    volume_window: int = Field(default=20, ge=5, le=200)
    swing_left: int = Field(default=3, ge=1, le=10)
    swing_right: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def _ordering(self) -> FeatureSettings:
        if not (self.ema_fast < self.ema_mid < self.ema_slow):
            raise ValueError("EMA periods must satisfy fast < mid < slow")
        if self.atr_short >= self.atr_long:
            raise ValueError("atr_short must be < atr_long")
        if self.roc_fast >= self.roc_slow:
            raise ValueError("roc_fast must be < roc_slow")
        return self

    @property
    def warmup_bars(self) -> int:
        """Bars needed before every M1 feature is defined."""
        return max(
            self.ema_slow * 3,
            self.atr_long,
            self.z_window,
            self.atr_pct_min_periods
            + self.atr_period,  # percentile rank starts after ATR is defined
            self.slope_window,
            self.adx_period * 3,
        )


class RegimeSettings(_Model):
    strong_adx: float = Field(default=25.0, ge=10, le=60)
    weak_adx: float = Field(default=18.0, ge=5, le=50)
    strong_er: float = Field(default=0.35, ge=0.05, le=0.9)
    weak_er: float = Field(default=0.20, ge=0.02, le=0.8)
    strong_slope: float = Field(default=0.10, ge=0.01, le=1.0)
    weak_slope: float = Field(default=0.04, ge=0.0, le=0.5)
    vol_low_pct: float = Field(default=20.0, ge=1, le=49)
    vol_high_pct: float = Field(default=80.0, ge=51, le=99)
    vol_extreme_pct: float = Field(default=95.0, ge=60, le=100)
    expansion_ratio: float = Field(default=1.15, ge=1.0, le=3.0)
    contraction_ratio: float = Field(default=0.85, ge=0.1, le=1.0)
    abnormal_range_atr: float = Field(default=6.0, ge=2.0, le=30.0)
    abnormal_jump_atr: float = Field(default=5.0, ge=2.0, le=30.0)

    @model_validator(mode="after")
    def _ordering(self) -> RegimeSettings:
        if self.weak_adx >= self.strong_adx:
            raise ValueError("weak_adx must be < strong_adx")
        if self.weak_er >= self.strong_er:
            raise ValueError("weak_er must be < strong_er")
        if self.vol_low_pct >= self.vol_high_pct:
            raise ValueError("vol_low_pct must be < vol_high_pct")
        return self


# --------------------------------------------------------------------------- strategies


class StructureLiquiditySettings(_Model):
    enabled: bool = True
    max_level_age_bars: int = Field(default=150, ge=10, le=1000)
    min_range_atr: float = Field(default=0.8, ge=0.1, le=5.0)
    min_wick_ratio: float = Field(default=0.45, ge=0.1, le=0.95)
    sweep_buffer_atr: float = Field(default=0.03, ge=0.0, le=1.0)
    displacement_atr: float = Field(default=0.9, ge=0.2, le=5.0)
    displacement_body_ratio: float = Field(default=0.6, ge=0.2, le=0.98)
    max_extension_atr: float = Field(default=1.5, ge=0.3, le=6.0)
    reversal_close_position: float = Field(default=0.4, ge=0.05, le=0.5)


class TrendContinuationSettings(_Model):
    enabled: bool = True
    min_adx_m5: float = Field(default=18.0, ge=5, le=60)
    min_er_m5: float = Field(default=0.2, ge=0.0, le=0.9)
    pullback_lookback: int = Field(default=10, ge=3, le=60)
    pullback_touch_atr: float = Field(default=0.3, ge=0.0, le=2.0)
    min_retrace: float = Field(default=0.2, ge=0.05, le=0.9)
    max_retrace: float = Field(default=0.7, ge=0.2, le=0.98)
    min_body_ratio: float = Field(default=0.5, ge=0.1, le=0.98)
    min_htf_bars: int = Field(default=60, ge=20, le=500)


class VolatilityMomentumSettings(_Model):
    enabled: bool = True
    atr_pct_min: float = Field(default=20.0, ge=0, le=90)
    atr_pct_max: float = Field(default=90.0, ge=20, le=100)
    min_vol_ratio: float = Field(default=1.05, ge=0.5, le=3.0)
    min_roc_fast_atr: float = Field(default=0.8, ge=0.1, le=5.0)
    min_body_atr: float = Field(default=0.5, ge=0.1, le=3.0)
    min_body_ratio: float = Field(default=0.55, ge=0.2, le=0.98)
    min_close_position: float = Field(default=0.7, ge=0.5, le=0.99)
    exhaustion_atr: float = Field(default=4.0, ge=1.0, le=15.0)
    climax_range_atr: float = Field(default=2.5, ge=1.0, le=10.0)
    climax_volume_mult: float = Field(default=2.0, ge=1.0, le=10.0)
    abnormal_range_atr: float = Field(default=3.5, ge=1.5, le=20.0)


class AdvancedPriceActionSettings(_Model):
    enabled: bool = True
    min_range_atr: float = Field(default=0.8, ge=0.1, le=5.0)
    pin_wick_ratio: float = Field(default=0.6, ge=0.3, le=0.95)
    pin_max_body_ratio: float = Field(default=0.35, ge=0.05, le=0.6)
    level_proximity_atr: float = Field(default=0.5, ge=0.0, le=3.0)
    min_prior_move_atr: float = Field(default=1.0, ge=0.0, le=10.0)
    breakout_buffer_atr: float = Field(default=0.1, ge=0.0, le=2.0)
    failed_breakout_body_ratio: float = Field(default=0.5, ge=0.2, le=0.98)
    compression_bars: int = Field(default=8, ge=3, le=40)
    compression_ratio: float = Field(default=0.65, ge=0.1, le=1.0)
    breakout_body_ratio: float = Field(default=0.6, ge=0.2, le=0.98)
    breakout_range_mult: float = Field(default=1.2, ge=1.0, le=5.0)
    atr_pct_min: float = Field(default=15.0, ge=0, le=90)
    atr_pct_max: float = Field(default=92.0, ge=20, le=100)


class StatisticalReversionSettings(_Model):
    enabled: bool = True
    z_entry: float = Field(default=2.0, ge=1.0, le=5.0)
    z_max: float = Field(default=3.5, ge=2.0, le=10.0)
    z_persist_level: float = Field(default=1.5, ge=0.5, le=4.0)
    max_persistence_bars: int = Field(default=6, ge=1, le=60)
    max_adx: float = Field(default=22.0, ge=5, le=60)
    max_er: float = Field(default=0.35, ge=0.05, le=0.9)
    max_abs_slope: float = Field(default=0.08, ge=0.0, le=1.0)
    max_adx_m5: float = Field(default=25.0, ge=5, le=60)
    min_dist_atr: float = Field(default=1.0, ge=0.1, le=10.0)
    max_dist_atr: float = Field(default=4.0, ge=1.0, le=20.0)
    min_z_retreat: float = Field(default=0.2, ge=0.0, le=2.0)
    lookback_extreme_bars: int = Field(default=3, ge=1, le=10)


class StrategiesSettings(_Model):
    structure_liquidity: StructureLiquiditySettings = Field(
        default_factory=StructureLiquiditySettings
    )
    trend_continuation: TrendContinuationSettings = Field(default_factory=TrendContinuationSettings)
    volatility_momentum: VolatilityMomentumSettings = Field(
        default_factory=VolatilityMomentumSettings
    )
    advanced_price_action: AdvancedPriceActionSettings = Field(
        default_factory=AdvancedPriceActionSettings
    )
    statistical_reversion: StatisticalReversionSettings = Field(
        default_factory=StatisticalReversionSettings
    )


# --------------------------------------------------------------------------- filters


class QualityWeights(_Model):
    """Weights of the transparent signal-quality model (relative; normalised over available parts)."""

    strategy_validation: float = Field(default=0.25, ge=0, le=1)
    structural_alignment: float = Field(default=0.15, ge=0, le=1)
    momentum_strength: float = Field(default=0.12, ge=0, le=1)
    regime_compatibility: float = Field(default=0.12, ge=0, le=1)
    volatility_suitability: float = Field(default=0.10, ge=0, le=1)
    candle_quality: float = Field(default=0.10, ge=0, le=1)
    independent_confirmation: float = Field(default=0.10, ge=0, le=1)
    historical_reliability: float = Field(default=0.06, ge=0, le=1)


class FilterSettings(_Model):
    # Layer 1
    min_history_bars: int = Field(default=600, ge=100, le=20000)
    min_contiguous_bars: int = Field(default=120, ge=30, le=1000)
    max_tick_age_seconds: float = Field(default=20.0, ge=3.0, le=300.0)
    #: A single run of missing M1 bars longer than this inside the window is a data gap.
    max_gap_minutes: int = Field(default=3, ge=1, le=30)
    #: Share of minutes without a bar tolerated in the window (MT5 omits minutes without ticks).
    max_missing_fraction: float = Field(default=0.03, ge=0.0, le=0.5)
    recent_jump_bars: int = Field(default=3, ge=1, le=20)
    max_abnormal_jump_atr: float = Field(default=12.0, ge=3.0, le=100.0)
    # Layer 2
    allow_unstable_regime: bool = False
    min_regime_compatibility: float = Field(default=0.30, ge=0.0, le=1.0)
    # Layer 3
    min_structural_alignment: float = Field(default=0.35, ge=0.0, le=1.0)
    # Layer 4
    min_momentum_strength: float = Field(default=0.25, ge=0.0, le=1.0)
    # Layer 5
    atr_pct_min: float = Field(default=10.0, ge=0, le=90)
    atr_pct_max: float = Field(default=95.0, ge=20, le=100)
    max_spread_to_atr: float = Field(default=0.30, ge=0.0, le=5.0)
    # Layer 6
    min_range_atr: float = Field(default=0.3, ge=0.0, le=5.0)
    max_range_atr: float = Field(default=3.5, ge=1.0, le=20.0)
    max_opposing_wick_ratio: float = Field(default=0.55, ge=0.0, le=1.0)
    min_body_ratio: float = Field(default=0.2, ge=0.0, le=1.0)
    # Layer 7
    min_independent_strategies: int = Field(default=1, ge=1, le=5)
    # Layer 8
    min_conflict_margin: float = Field(default=0.15, ge=0.0, le=1.0)
    # Layer 10
    max_publication_latency_ms: int = Field(default=3000, ge=500, le=30000)
    require_verified_clock: bool = True
    min_quality_single: float = Field(default=0.62, ge=0.0, le=1.0)
    min_quality_multi: float = Field(default=0.55, ge=0.0, le=1.0)
    weights: QualityWeights = Field(default_factory=QualityWeights)


class SettlementSettings(_Model):
    """Explicit PROXY settlement assumptions used to score a signal against MT5 candles.

    The real broker/platform rule (price feed, entry latency, spread handling, tie handling, payout)
    is unknown and may differ, so every result computed from this model is a proxy, never a claim
    about any broker's actual outcome. Entry is the open of the target candle and expiry its close
    (one minute later); only the costs and tie handling below are adjustable.
    """

    spread_mode: Literal["ignore", "bar_spread", "fixed_points"] = "ignore"
    fixed_spread_points: float = Field(default=0.0, ge=0.0, le=500.0)
    entry_slippage_points: float = Field(default=0.0, ge=0.0, le=500.0)
    #: |net move| at or below this many points is a tie (0 = only an exactly equal price)
    tie_tolerance_points: float = Field(default=0.0, ge=0.0, le=100.0)
    tie_rule: Literal["refund", "loss"] = "refund"
    #: Net profit per unit stake on a win. An ASSUMPTION used only for break-even and expectancy.
    payout_ratio: float = Field(default=0.80, gt=0.0, le=1.0)


# --------------------------------------------------------------------------- UI / logging / data


class UiSettings(_Model):
    theme: Literal["dark", "high_contrast"] = "dark"
    ui_scale_percent: int = Field(default=100, ge=80, le=200)
    feed_max_rows: int = Field(default=200, ge=20, le=5000)


class LoggingSettings(_Model):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    retention_days: int = Field(default=14, ge=1, le=365)
    console: bool = False


class DataSettings(_Model):
    signal_retention_days: int = Field(default=365, ge=1, le=3650)
    candidate_retention_days: int = Field(default=30, ge=1, le=3650)
    diagnostics_retention_days: int = Field(default=14, ge=1, le=3650)


class AppSettings(_Model):
    schema_version: int = 1
    terminal: TerminalSettings = Field(default_factory=TerminalSettings)
    market: MarketSettings = Field(default_factory=MarketSettings)
    features: FeatureSettings = Field(default_factory=FeatureSettings)
    regime: RegimeSettings = Field(default_factory=RegimeSettings)
    strategies: StrategiesSettings = Field(default_factory=StrategiesSettings)
    filters: FilterSettings = Field(default_factory=FilterSettings)
    settlement: SettlementSettings = Field(default_factory=SettlementSettings)
    ui: UiSettings = Field(default_factory=UiSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    data: DataSettings = Field(default_factory=DataSettings)

    @model_validator(mode="after")
    def _cross_checks(self) -> AppSettings:
        if self.market.history_bars < self.filters.min_history_bars:
            raise ValueError("market.history_bars must be >= filters.min_history_bars")
        if self.filters.min_contiguous_bars > self.market.history_bars:
            raise ValueError("filters.min_contiguous_bars must be <= market.history_bars")
        return self


# --------------------------------------------------------------------------- paths & store


class AppPaths:
    """Per-user locations (never relative to the current working directory)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.config_file = data_dir / "config.json"
        self.database_file = data_dir / "binary_bot.sqlite3"
        self.log_dir = data_dir / "logs"
        self.reports_dir = data_dir / "reports"

    def ensure(self) -> None:
        for directory in (self.data_dir, self.log_dir, self.reports_dir):
            directory.mkdir(parents=True, exist_ok=True)


def resolve_data_dir(override: str | os.PathLike[str] | None = None) -> Path:
    """Windows: %LOCALAPPDATA%\\BinaryBot1Min. Elsewhere (development): XDG data dir."""
    if override:
        return Path(override).expanduser()
    env = os.environ.get(DATA_DIR_ENV)
    if env:
        return Path(env).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_DIR_NAME
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else Path.home() / ".local" / "share") / APP_DIR_NAME


class SettingsLoadResult(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    settings: AppSettings
    warnings: list[str] = Field(default_factory=list)
    recovered_from_corruption: bool = False


def validate_settings_dict(data: object) -> tuple[AppSettings | None, list[str]]:
    """Validate raw data; return (settings, []) or (None, human-readable errors)."""
    try:
        return AppSettings.model_validate(data), []
    except ValidationError as exc:
        errors = [
            f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}"
            for err in exc.errors()
        ]
        return None, errors


class SettingsStore:
    """Loads and atomically saves the JSON settings file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> SettingsLoadResult:
        if not self.path.exists():
            return SettingsLoadResult(settings=AppSettings())
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return self._recover(f"settings file unreadable ({exc})")
        settings, errors = validate_settings_dict(raw)
        if settings is None:
            return self._recover("settings invalid: " + "; ".join(errors))
        return SettingsLoadResult(settings=settings)

    def load_readonly(self) -> SettingsLoadResult:
        """Like :meth:`load`, but a damaged file is left exactly as it is (diagnostics must not touch it)."""
        if not self.path.exists():
            return SettingsLoadResult(settings=AppSettings())
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return self._defaults_untouched(f"settings file unreadable ({exc})")
        settings, errors = validate_settings_dict(raw)
        if settings is None:
            return self._defaults_untouched("settings invalid: " + "; ".join(errors))
        return SettingsLoadResult(settings=settings)

    @staticmethod
    def _defaults_untouched(reason: str) -> SettingsLoadResult:
        return SettingsLoadResult(
            settings=AppSettings(),
            warnings=[f"{reason}; defaults used and the file left untouched."],
            recovered_from_corruption=True,
        )

    def _recover(self, reason: str) -> SettingsLoadResult:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
        warnings = [f"{reason}; defaults loaded."]
        try:
            self.path.replace(backup)
            warnings.append(f"Previous file preserved as {backup.name}.")
        except OSError as exc:
            warnings.append(f"Could not preserve the previous file: {exc}")
        return SettingsLoadResult(
            settings=AppSettings(), warnings=warnings, recovered_from_corruption=True
        )

    def save(self, settings: AppSettings) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = settings.model_dump_json(indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
