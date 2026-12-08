"""The bridge must hand events from any thread to Qt signals that fire on the GUI thread, in order."""

from __future__ import annotations

import threading
from dataclasses import dataclass

import pytest
from pytestqt.qtbot import QtBot

from binary_bot.application.event_bus import EventBus
from binary_bot.core.enums import ConnectionState, EngineState
from binary_bot.core.events import (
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
from binary_bot.core.models import SignalOutcome
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.bridge import EventBridge
from fixtures.factories import make_signal
from fixtures.gui_support import (
    NOW,
    make_analysis,
    make_clock_diag,
    make_health,
    make_snapshot,
)

pytestmark = pytest.mark.gui


@dataclass(frozen=True, slots=True, kw_only=True)
class _Unknown(Event):
    """An event type the bridge does not know about."""


def test_every_event_type_reaches_its_own_signal(qtbot: QtBot) -> None:
    bus = EventBus()
    bridge = EventBridge(bus)
    seen: dict[str, object] = {}
    for name in (
        "connection_changed", "clock_updated", "instrument_updated", "analysis_completed",
        "signal_published", "outcome_resolved", "health_updated", "engine_state_changed",
        "startup_progress", "error_occurred",
    ):  # fmt: skip
        getattr(bridge, name).connect(lambda payload, key=name: seen.__setitem__(key, payload))
    signal = make_signal()
    outcome = SignalOutcome(
        signal.signal_id,
        __import__("binary_bot.core.enums", fromlist=["x"]).OutcomeResult.WIN,
        1.0,
        1.1,
        NOW,
        "m",
    )
    events: list[Event] = [
        ConnectionStateChanged(
            old=ConnectionState.CONNECTING, new=ConnectionState.CONNECTED, reason="ok"
        ),
        ClockDiagnosticsUpdated(diagnostics=make_clock_diag()),
        InstrumentStatusUpdated(snapshot=make_snapshot()),
        make_analysis(),
        SignalPublished(signal=signal),
        SignalOutcomeResolved(outcome=outcome, symbol="EURUSD"),
        HealthReportUpdated(report=make_health()),
        EngineStateChanged(old=EngineState.STARTING, new=EngineState.RUNNING),
        StartupProgress(step_index=1, step_total=8, step_name="Loading settings", status="OK"),
        ErrorOccurred(source="x", message="boom"),
        _Unknown(),  # must be ignored, not crash
    ]
    for event in events:
        bus.publish(event)
    qtbot.waitUntil(lambda: len(seen) == 10, timeout=20_000)
    assert seen["signal_published"] is signal  # the Signal itself, not the wrapper event
    assert seen["health_updated"].overall.value == "OK"  # type: ignore[attr-defined]
    assert seen["instrument_updated"].symbol == "EURUSD"  # type: ignore[attr-defined]
    assert seen["connection_changed"].new is ConnectionState.CONNECTED  # type: ignore[attr-defined]
    bridge.close()


def test_events_from_worker_threads_are_delivered_on_the_gui_thread_in_order(qtbot: QtBot) -> None:
    bus = EventBus()
    bridge = EventBridge(bus)
    delivered: list[tuple[int, int]] = []
    bridge.startup_progress.connect(
        lambda e: delivered.append((e.step_index, threading.get_ident()))
    )
    gui_thread = threading.get_ident()
    publisher_threads: set[int] = set()

    def publish_many() -> None:
        publisher_threads.add(threading.get_ident())
        for i in range(1, 51):
            bus.publish(StartupProgress(step_index=i, step_total=50, step_name="s", status="OK"))

    worker = threading.Thread(target=publish_many)
    worker.start()
    worker.join()
    qtbot.waitUntil(lambda: len(delivered) == 50, timeout=20_000)
    assert [i for i, _ in delivered] == list(range(1, 51))  # order preserved
    assert {t for _, t in delivered} == {gui_thread}  # slots run on the GUI thread
    assert gui_thread not in publisher_threads  # ... although the publisher was another thread
    bridge.close()


def test_a_closed_bridge_stops_listening(qtbot: QtBot) -> None:
    bus = EventBus()
    bridge = EventBridge(bus)
    seen: list[object] = []
    bridge.error_occurred.connect(seen.append)
    bus.publish(ErrorOccurred(source="a", message="first"))
    qtbot.waitUntil(lambda: len(seen) == 1, timeout=20_000)
    bridge.close()
    bridge.close()  # idempotent
    bus.publish(ErrorOccurred(source="b", message="after close"))
    qtbot.wait(100)
    assert len(seen) == 1


def test_background_results_arrive_on_the_gui_thread(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    results: list[tuple[str, int]] = []
    worker_threads: list[int] = []

    def job() -> str:
        worker_threads.append(threading.get_ident())
        return "done"

    runner.submit("k", job, lambda value: results.append((value, threading.get_ident())))
    qtbot.waitUntil(lambda: bool(results), timeout=20_000)
    assert results == [("done", threading.get_ident())]
    assert worker_threads and worker_threads[0] != threading.get_ident()
