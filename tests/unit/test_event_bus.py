from __future__ import annotations

import threading
from datetime import UTC, datetime

from binary_bot.application.event_bus import EventBus
from binary_bot.core.enums import EngineState
from binary_bot.core.events import EngineStateChanged, ErrorOccurred, Event


def test_publish_reaches_matching_subscribers_only() -> None:
    bus = EventBus()
    seen: list[str] = []
    bus.subscribe(EngineStateChanged, lambda e: seen.append(f"engine:{e.new.value}"))
    bus.subscribe(ErrorOccurred, lambda e: seen.append(f"error:{e.message}"))
    bus.subscribe(Event, lambda e: seen.append("any"))
    delivered = bus.publish(EngineStateChanged(old=EngineState.STOPPED, new=EngineState.STARTING))
    assert delivered == 2
    assert seen == ["engine:STARTING", "any"]


def test_failing_handler_does_not_break_others_or_publisher() -> None:
    bus = EventBus()
    seen: list[int] = []

    def bad(_: ErrorOccurred) -> None:
        raise RuntimeError("handler bug")

    bus.subscribe(ErrorOccurred, bad)
    bus.subscribe(ErrorOccurred, lambda e: seen.append(1))
    assert bus.publish(ErrorOccurred(source="t", message="m")) == 1
    assert seen == [1]


def test_unsubscribe() -> None:
    bus = EventBus()
    seen: list[int] = []
    unsubscribe = bus.subscribe(ErrorOccurred, lambda e: seen.append(1))
    bus.publish(ErrorOccurred(source="t", message="m"))
    unsubscribe()
    unsubscribe()  # idempotent
    bus.publish(ErrorOccurred(source="t", message="m"))
    assert seen == [1]
    assert bus.handler_count() == 0


def test_events_carry_aware_utc_timestamps() -> None:
    event = ErrorOccurred(source="x", message="y")
    assert event.timestamp_utc.tzinfo is UTC
    assert abs((datetime.now(UTC) - event.timestamp_utc).total_seconds()) < 5


def test_concurrent_publish_is_safe() -> None:
    bus = EventBus()
    count = 0
    lock = threading.Lock()

    def handler(_: ErrorOccurred) -> None:
        nonlocal count
        with lock:
            count += 1

    bus.subscribe(ErrorOccurred, handler)
    threads = [
        threading.Thread(
            target=lambda: [bus.publish(ErrorOccurred(source="t", message="m")) for _ in range(200)]
        )
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert count == 1600
