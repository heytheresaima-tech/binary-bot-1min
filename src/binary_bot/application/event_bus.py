"""Thread-safe, in-process publish/subscribe bus.

Handlers run synchronously in the publisher's thread; a failing handler is logged and never
disturbs other handlers or the publisher. GUI code subscribes through a Qt bridge that re-emits
events as Qt signals, which Qt delivers on the GUI thread.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any, TypeVar

from binary_bot.core.events import Event

E = TypeVar("E", bound=Event)

_log = logging.getLogger("binary_bot.event_bus")


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._handlers: list[tuple[type[Event], Callable[[Any], None]]] = []

    def subscribe(self, event_type: type[E], handler: Callable[[E], None]) -> Callable[[], None]:
        """Register `handler` for `event_type` (and subclasses). Returns an unsubscribe function."""
        entry = (event_type, handler)
        with self._lock:
            self._handlers.append(entry)

        def unsubscribe() -> None:
            with self._lock:
                if entry in self._handlers:
                    self._handlers.remove(entry)

        return unsubscribe

    def publish(self, event: Event) -> int:
        """Deliver `event`; returns the number of handlers that ran without raising."""
        with self._lock:
            targets = [h for t, h in self._handlers if isinstance(event, t)]
        delivered = 0
        for handler in targets:
            try:
                handler(event)
                delivered += 1
            except Exception:
                _log.exception("event handler failed for %s", type(event).__name__)
        return delivered

    def handler_count(self) -> int:
        with self._lock:
            return len(self._handlers)
