"""Thread-safe bridge from the in-process event bus to Qt signals.

Bus handlers run on whatever thread published the event (MT5 supervisor, scheduler, analysis workers).
Qt widgets may only be touched from the GUI thread, so the bridge re-emits every event through one
queued signal: Qt marshals the call into the thread the bridge lives in. GUI code connects only to the
typed signals below and therefore always runs on the GUI thread.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal

from binary_bot.application.event_bus import EventBus
from binary_bot.core.events import (
    AnalysisCompleted,
    ClockDiagnosticsUpdated,
    ConnectionStateChanged,
    EngineStateChanged,
    ErrorOccurred,
    Event,
    HealthReportUpdated,
    InstrumentStatusUpdated,
    SignalOutcomeResolved,
    SignalPublished,
    StartupProgress,
)


class EventBridge(QObject):
    connection_changed = Signal(object)  # ConnectionStateChanged
    clock_updated = Signal(object)  # ClockDiagnosticsUpdated
    instrument_updated = Signal(object)  # InstrumentSnapshot
    analysis_completed = Signal(object)  # AnalysisCompleted
    signal_published = Signal(object)  # core.models.Signal
    outcome_resolved = Signal(object)  # SignalOutcomeResolved
    health_updated = Signal(object)  # HealthReport
    engine_state_changed = Signal(object)  # EngineStateChanged
    startup_progress = Signal(object)  # StartupProgress
    error_occurred = Signal(object)  # ErrorOccurred

    _incoming = Signal(object)

    def __init__(self, bus: EventBus, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._incoming.connect(self._route, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe: Callable[[], None] | None = bus.subscribe(Event, self._on_event)

    def _on_event(self, event: Event) -> None:
        """Runs on the publisher's thread: only hands the event to Qt's queue."""
        self._incoming.emit(event)

    def _route(self, event: object) -> None:
        """Runs on the GUI thread."""
        if isinstance(event, InstrumentStatusUpdated):
            self.instrument_updated.emit(event.snapshot)
        elif isinstance(event, AnalysisCompleted):
            self.analysis_completed.emit(event)
        elif isinstance(event, SignalPublished):
            self.signal_published.emit(event.signal)
        elif isinstance(event, SignalOutcomeResolved):
            self.outcome_resolved.emit(event)
        elif isinstance(event, ConnectionStateChanged):
            self.connection_changed.emit(event)
        elif isinstance(event, ClockDiagnosticsUpdated):
            self.clock_updated.emit(event)
        elif isinstance(event, HealthReportUpdated):
            self.health_updated.emit(event.report)
        elif isinstance(event, EngineStateChanged):
            self.engine_state_changed.emit(event)
        elif isinstance(event, StartupProgress):
            self.startup_progress.emit(event)
        elif isinstance(event, ErrorOccurred):
            self.error_occurred.emit(event)

    def close(self) -> None:
        """Stop listening (call before the window is destroyed)."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
