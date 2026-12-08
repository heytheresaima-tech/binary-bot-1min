"""What the GUI needs from the rest of the application, as one explicit object.

The GUI depends on the :class:`LiveEngine` protocol instead of the concrete runtime, so it can be
tested with a stand-in and never reaches into MT5 or the analysis internals.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from binary_bot.application.event_bus import EventBus
from binary_bot.configuration.settings import AppPaths, AppSettings, SettingsStore
from binary_bot.core.clock import Clock, ClockDiagnostics
from binary_bot.core.enums import EngineState
from binary_bot.core.events import HealthReport, InstrumentSnapshot
from binary_bot.diagnostics.report import DiagnosticsInputs
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot
from binary_bot.market.candles import CandleArrays


class LiveEngine(Protocol):
    """The live analysis runtime as seen by the GUI (all calls are cheap and never touch MT5)."""

    @property
    def state(self) -> EngineState: ...

    def start(self) -> None: ...

    def stop(self, timeout_s: float = 10.0) -> None: ...

    def retry_connection(self) -> None: ...

    def connection(self) -> ConnectionSnapshot: ...

    def instrument_snapshots(self) -> Mapping[str, InstrumentSnapshot]: ...

    def health_report(self) -> HealthReport: ...

    def clock_diagnostics(self) -> ClockDiagnostics: ...

    def candles(self, symbol: str) -> CandleArrays: ...

    def diagnostics_inputs(
        self, *, mode: str, duration_s: float | None = None
    ) -> DiagnosticsInputs: ...


@dataclass(slots=True)
class AppContext:
    settings: AppSettings
    settings_store: SettingsStore
    paths: AppPaths
    db: Database
    bus: EventBus
    engine: LiveEngine
    clock: Clock
    version: str
    startup_warnings: list[str] = field(default_factory=list)
    #: version, Python, platform and install layout, as shown in an exported diagnostics report
    application_info: Mapping[str, object] = field(default_factory=dict)
