"""Run blocking work (database queries, file reads) off the GUI thread.

``BackgroundRunner.submit`` executes a function on a small bounded thread pool and delivers its result
back on the GUI thread. Submissions that share a *key* are "latest wins": when the user keeps typing in
a search box only the newest query's result is applied, older results are dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

_log = logging.getLogger("binary_bot.gui.background")


class _Delivery(QObject):
    """Carries a finished job's result from a pool thread to the GUI thread (a queued signal)."""

    finished = Signal(str, int, object, object)  # key, token, result, error


class _Job(QRunnable):
    def __init__(self, key: str, token: int, fn: Callable[[], Any], delivery: _Delivery) -> None:
        super().__init__()
        self._key, self._token, self._fn, self._delivery = key, token, fn, delivery
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            result, error = self._fn(), None
        except Exception as exc:  # reported to the GUI thread, never raised in the pool thread
            _log.warning("background job %r failed", self._key, exc_info=True)
            result, error = None, exc
        self._delivery.finished.emit(self._key, self._token, result, error)


class BackgroundRunner(QObject):
    def __init__(self, parent: QObject | None = None, max_threads: int = 2) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max_threads)
        self._delivery = _Delivery(self)  # owned by Qt, so it is destroyed with the runner
        self._delivery.finished.connect(self._on_finished)
        self._latest: dict[str, int] = {}
        self._pending: dict[
            tuple[str, int], tuple[Callable[[Any], None], Callable[[Exception], None] | None]
        ] = {}
        self._counter = 0
        self._closed = False

    @property
    def in_flight(self) -> int:
        return len(self._pending)

    def submit(
        self,
        key: str,
        fn: Callable[[], Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        if self._closed:
            return
        self._counter += 1
        token = self._counter
        self._latest[key] = token
        self._pending[(key, token)] = (on_done, on_error)
        self._pool.start(_Job(key, token, fn, self._delivery))

    def _on_finished(self, key: str, token: int, result: object, error: object) -> None:
        callbacks = self._pending.pop((key, token), None)
        if callbacks is None or self._closed or self._latest.get(key) != token:
            return  # superseded by a newer submission, or shutting down
        on_done, on_error = callbacks
        try:
            if error is not None:
                if on_error is not None and isinstance(error, Exception):
                    on_error(error)
            else:
                on_done(result)
        except Exception:
            _log.exception("callback for background job %r failed", key)

    def close(self, timeout_ms: int = 5000) -> None:
        """Stop delivering results and wait for running jobs (call before the database closes)."""
        self._closed = True
        self._pool.clear()
        self._pool.waitForDone(timeout_ms)
        self._pending.clear()
