"""Adapters between the signal engine's ports and the SQLite repositories."""

from __future__ import annotations

import threading

from binary_bot.infrastructure.database.repositories import SignalRepository


class DatabaseSignalLedger:
    """Layer 9 ledger: a (symbol, target candle) pair is taken once a signal row exists for it.

    The database enforces the same rule with a UNIQUE index, so even a race between two analyses
    cannot publish twice; this adapter only lets the engine reject early with a clear reason.
    """

    def __init__(self, repository: SignalRepository) -> None:
        self._repository = repository

    def has_signal(self, symbol: str, target_candle_open_server: int) -> bool:
        return self._repository.exists_for_target(symbol, target_candle_open_server)


class PublishGuard:
    """Switch that stops signal publication after a critical data-integrity failure.

    A signal is published only after it has been stored (so every published signal can be audited
    and de-duplicated). If storage fails the guard is closed: analysis continues so diagnostics keep
    updating, but no signal is released until a later write succeeds.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reason: str | None = None

    @property
    def allowed(self) -> bool:
        with self._lock:
            return self._reason is None

    @property
    def reason(self) -> str | None:
        with self._lock:
            return self._reason

    def disable(self, reason: str) -> None:
        with self._lock:
            self._reason = reason

    def enable(self) -> None:
        with self._lock:
            self._reason = None
