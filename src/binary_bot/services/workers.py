"""Bounded concurrency primitives: a worker pool with a hard queue limit and rolling statistics."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

import numpy as np

_log = logging.getLogger("binary_bot.workers")


class BoundedWorkerPool:
    """Thread pool that refuses work instead of queueing without limit.

    ``submit`` returns False when ``capacity`` jobs are already queued or running. Dropping a job
    (and saying so) is preferable to analysing minutes late: a late signal would be rejected anyway.
    """

    def __init__(self, workers: int, capacity: int, *, name_prefix: str = "bb-analysis") -> None:
        if workers < 1 or capacity < 1:
            raise ValueError("workers and capacity must be positive")
        self._workers = workers
        self._capacity = capacity
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name_prefix)
        self._idle = threading.Condition()
        self._outstanding = 0
        self._closed = False
        self.completed = 0
        self.failed = 0
        self.rejected = 0

    @property
    def workers(self) -> int:
        return self._workers

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def outstanding(self) -> int:
        """Jobs queued or running right now."""
        with self._idle:
            return self._outstanding

    def submit(self, job: Callable[[], object]) -> bool:
        with self._idle:
            if self._closed or self._outstanding >= self._capacity:
                self.rejected += 1
                return False
            self._outstanding += 1
        try:
            future = self._pool.submit(self._run, job)
        except RuntimeError:  # the pool was shut down between the check and the submit
            self._release()
            with self._idle:
                self.rejected += 1
            return False
        future.add_done_callback(self._done)
        return True

    def _run(self, job: Callable[[], object]) -> None:
        try:
            job()
            with self._idle:
                self.completed += 1
        except Exception:
            _log.exception("worker job raised")
            with self._idle:
                self.failed += 1

    def _done(self, _future: Future[None]) -> None:  # runs for finished AND cancelled jobs
        self._release()

    def _release(self) -> None:
        with self._idle:
            self._outstanding -= 1
            self._idle.notify_all()

    def shutdown(self, *, timeout_s: float = 5.0) -> bool:
        """Stop accepting work, drop queued jobs, wait for running ones. True if all finished in time."""
        with self._idle:
            self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + timeout_s
        with self._idle:
            while self._outstanding > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._idle.wait(remaining)
        return True


class RollingStats:
    """Percentiles over the most recent measurements (analysis durations)."""

    def __init__(self, window: int = 200) -> None:
        self._values: deque[float] = deque(maxlen=window)
        self._lock = threading.Lock()

    def add(self, value: float) -> None:
        with self._lock:
            self._values.append(float(value))

    def __len__(self) -> int:
        with self._lock:
            return len(self._values)

    def maximum(self) -> float | None:
        with self._lock:
            return max(self._values) if self._values else None

    def percentile(self, q: float) -> float | None:
        with self._lock:
            if not self._values:
                return None
            return float(np.percentile(np.fromiter(self._values, dtype=np.float64), q))
