"""SQLite access with one connection per thread, WAL journaling and explicit transactions.

Concurrency model (validated by tests/integration/test_database_concurrency.py): analysis workers
write signals while the GUI reads history. WAL lets readers proceed during a write; writers are
serialised by SQLite with `BEGIN IMMEDIATE` and a busy timeout. Connections are never shared
between threads except for closing at shutdown.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from binary_bot.core.exceptions import DatabaseError


class Database:
    def __init__(self, path: str | Path, *, busy_timeout_ms: int = 5000) -> None:
        self._path = str(path)
        self._busy_timeout_ms = busy_timeout_ms
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._registry_lock = threading.Lock()
        self._closed = False
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> str:
        return self._path

    def connection(self) -> sqlite3.Connection:
        if self._closed:
            raise DatabaseError("database is closed")
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            try:
                conn = sqlite3.connect(
                    self._path,
                    timeout=self._busy_timeout_ms / 1000.0,
                    isolation_level=None,  # autocommit; transactions are explicit
                    check_same_thread=False,
                )
                conn.row_factory = sqlite3.Row
                conn.execute(f"PRAGMA busy_timeout={int(self._busy_timeout_ms)}")
                conn.execute("PRAGMA foreign_keys=ON")
                if self._path != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error as exc:
                raise DatabaseError(f"cannot open database {self._path}: {exc}") from exc
            self._local.conn = conn
            self._local.depth = 0
            with self._registry_lock:
                self._connections.append(conn)
        return conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Atomic write scope. Nested use becomes a SAVEPOINT."""
        conn = self.connection()
        depth: int = getattr(self._local, "depth", 0)
        try:
            if depth == 0:
                conn.execute("BEGIN IMMEDIATE")
            else:
                conn.execute(f"SAVEPOINT sp_{depth}")
            self._local.depth = depth + 1
            try:
                yield conn
            except BaseException:
                if depth == 0:
                    conn.execute("ROLLBACK")
                else:
                    conn.execute(f"ROLLBACK TO sp_{depth}")
                    conn.execute(f"RELEASE sp_{depth}")
                raise
            else:
                if depth == 0:
                    conn.execute("COMMIT")
                else:
                    conn.execute(f"RELEASE sp_{depth}")
            finally:
                self._local.depth = depth
        except sqlite3.Error as exc:
            raise DatabaseError(f"database transaction failed: {exc}") from exc

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Cursor:
        try:
            return self.connection().execute(sql, params)
        except sqlite3.Error as exc:
            raise DatabaseError(f"query failed: {exc}") from exc

    def query_all(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        return self.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple[object, ...] = ()) -> sqlite3.Row | None:
        row: sqlite3.Row | None = self.execute(sql, params).fetchone()
        return row

    def close(self) -> None:
        with self._registry_lock:
            self._closed = True
            conns, self._connections = self._connections, []
        for conn in conns:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
