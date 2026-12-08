"""What a backtest report was computed from, and a fingerprint to compare two runs (audit finding F4).

A report that carries only its numbers cannot be checked later: which file, which settings, which
software? This module records them (hashes, not paths, so a report never exposes a user name or a
folder layout) and derives a *result fingerprint*: the SHA-256 of every number that matters. Two runs
over the same data with the same settings, configuration and seed give the same fingerprint; if they
do not, something differs and the provenance block says what.

Floats are rounded to nine significant digits before hashing, so harmless last-digit differences between
library builds do not change the fingerprint (differing library versions are recorded anyway).
"""

from __future__ import annotations

import hashlib
import json
import platform
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import scipy

from binary_bot import __version__
from binary_bot.backtesting.config import BacktestConfig
from binary_bot.backtesting.data import candles_digest
from binary_bot.backtesting.types import DataSummary
from binary_bot.configuration.settings import AppSettings
from binary_bot.market.candles import CandleArrays

#: Sections of the application settings that change what a backtest computes. Everything else
#: (window layout, logging, terminal path, ...) is deliberately left out of the report.
SETTINGS_SECTIONS = ("features", "regime", "strategies", "filters", "settlement")

#: Report entries that make up the result fingerprint (an allow-list: a new field never changes it silently).
FINGERPRINT_KEYS = (
    "symbol",
    "assumptions",
    "simulation",
    "overall",
    "partitions",
    "selection",
    "oos_selected",
    "walk_forward",
    "segments",
    "diagnostics",
    "sensitivity",
    "surrogates",
    "causality",
    "parity",
    "verdict",
    "verdict_detail",
    "warnings",
)

SIGNIFICANT_DIGITS = 9


@dataclass(frozen=True, slots=True)
class Provenance:
    software_version: str
    python_version: str
    numpy_version: str
    scipy_version: str
    source: str  # file name (no folder), "MT5:<symbol>" or "in-memory"
    source_sha256: (
        str  # SHA-256 of the file's bytes; empty when the candles did not come from a file
    )
    source_bytes: int
    evaluated_bars: int  # the bars the simulation ran on (after --max-bars)
    evaluated_first_server_time: int | None
    evaluated_last_server_time: int | None
    candles_sha256: str  # SHA-256 of the evaluated candles as read, before any assumed spread
    spread_filled_bars: int  # bars given an assumed spread (0 unless one was requested)
    settings_sha256: str
    config_sha256: str
    settings: Mapping[str, Any]  # the settings sections that matter, as they were
    result_sha256: str = ""  # filled in once the report is complete


def canonical(value: object) -> object:
    """Plain JSON values with floats rounded to ``SIGNIFICANT_DIGITS`` (NaN and infinity become null)."""
    if isinstance(value, bool) or value is None or isinstance(value, str | int):
        return value
    if isinstance(value, float):
        return float(f"{value:.{SIGNIFICANT_DIGITS}g}") if np.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): canonical(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [canonical(v) for v in value]
    raise TypeError(f"cannot fingerprint a {type(value).__name__}")


def digest_of(value: object) -> str:
    text = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def settings_snapshot(settings: AppSettings) -> dict[str, Any]:
    dump = settings.model_dump(mode="json")
    snapshot: dict[str, Any] = {name: dump[name] for name in SETTINGS_SECTIONS}
    snapshot["live_window_bars"] = settings.market.history_bars
    return snapshot


def config_snapshot(cfg: BacktestConfig) -> dict[str, Any]:
    """The configuration without its free-text label (renaming a run must not change its fingerprint)."""
    dump = cfg.model_dump(mode="json")
    dump.pop("label", None)
    return dump


def build_provenance(
    *,
    data: DataSummary,
    evaluated: CandleArrays,
    spread_filled_bars: int,
    settings: AppSettings,
    cfg: BacktestConfig,
) -> Provenance:
    snapshot = settings_snapshot(settings)
    n = len(evaluated)
    return Provenance(
        software_version=__version__,
        python_version=platform.python_version(),
        numpy_version=np.__version__,
        scipy_version=scipy.__version__,
        source=data.source or "in-memory",
        source_sha256=data.file_sha256,
        source_bytes=data.file_bytes,
        evaluated_bars=n,
        evaluated_first_server_time=int(evaluated.time[0]) if n else None,
        evaluated_last_server_time=int(evaluated.time[-1]) if n else None,
        candles_sha256=candles_digest(evaluated),
        spread_filled_bars=spread_filled_bars,
        settings_sha256=digest_of(snapshot),
        config_sha256=digest_of(config_snapshot(cfg)),
        settings=snapshot,
    )


def result_fingerprint(report: Mapping[str, Any], provenance: Provenance) -> str:
    """SHA-256 over the results in ``report`` (as plain JSON) and the identity of their inputs."""
    body: dict[str, Any] = {key: report[key] for key in FINGERPRINT_KEYS}
    body["candles_sha256"] = provenance.candles_sha256
    body["settings_sha256"] = provenance.settings_sha256
    body["config_sha256"] = provenance.config_sha256
    return digest_of(body)
