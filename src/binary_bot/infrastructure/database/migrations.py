"""Forward-only schema migrations, applied transactionally and recorded in `schema_migrations`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from binary_bot.core.exceptions import DatabaseError
from binary_bot.infrastructure.database.database import Database


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


_V1: tuple[str, ...] = (
    """
    CREATE TABLE signals (
        signal_id TEXT PRIMARY KEY,
        symbol TEXT NOT NULL,
        broker_symbol TEXT NOT NULL,
        direction TEXT NOT NULL CHECK (direction IN ('CALL','PUT')),
        timeframe TEXT NOT NULL,
        expiry_seconds INTEGER NOT NULL,
        target_candle_open_server INTEGER NOT NULL,
        analysis_candle_open_server INTEGER NOT NULL,
        target_candle_open_utc TEXT,
        generated_at_utc TEXT NOT NULL,
        generated_at_local TEXT NOT NULL,
        published_at_utc TEXT,
        data_timestamp TEXT,
        publication_latency_ms REAL,
        signal_quality_score REAL NOT NULL CHECK (signal_quality_score BETWEEN 0 AND 1),
        score_type TEXT NOT NULL,
        contributing_strategies TEXT NOT NULL,
        passed_filters TEXT NOT NULL,
        rejected_filters TEXT NOT NULL,
        market_regime TEXT NOT NULL,
        explanation TEXT NOT NULL,
        status TEXT NOT NULL,
        quality_components TEXT NOT NULL DEFAULT '{}',
        evidence_fingerprint TEXT NOT NULL DEFAULT '',
        server_offset_seconds INTEGER,
        clock_status TEXT NOT NULL DEFAULT 'UNVERIFIED',
        candidate_created_at_utc TEXT,
        validated_at_utc TEXT,
        UNIQUE (symbol, target_candle_open_server)
    )
    """,
    "CREATE INDEX idx_signals_generated ON signals (generated_at_utc DESC)",
    "CREATE INDEX idx_signals_symbol_generated ON signals (symbol, generated_at_utc DESC)",
    """
    CREATE TABLE signal_outcomes (
        signal_id TEXT PRIMARY KEY REFERENCES signals (signal_id) ON DELETE CASCADE,
        result TEXT NOT NULL CHECK (result IN ('WIN','LOSS','TIE','UNRESOLVED')),
        entry_price REAL,
        expiry_price REAL,
        resolved_at_utc TEXT NOT NULL,
        model TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol TEXT NOT NULL,
        strategy_id TEXT NOT NULL,
        direction TEXT NOT NULL,
        setup TEXT NOT NULL,
        evaluated_at_utc TEXT NOT NULL,
        target_candle_open_server INTEGER NOT NULL,
        raw_score REAL NOT NULL,
        accepted INTEGER NOT NULL,
        rejection_reasons TEXT NOT NULL,
        decisions TEXT NOT NULL,
        evidence TEXT NOT NULL,
        signal_id TEXT,
        UNIQUE (symbol, strategy_id, direction, target_candle_open_server)
    )
    """,
    "CREATE INDEX idx_candidates_target ON candidates (symbol, target_candle_open_server)",
    "CREATE INDEX idx_candidates_eval ON candidates (evaluated_at_utc)",
    """
    CREATE TABLE connection_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        occurred_at_utc TEXT NOT NULL,
        old_state TEXT NOT NULL,
        new_state TEXT NOT NULL,
        reason TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX idx_connection_events_time ON connection_events (occurred_at_utc)",
    """
    CREATE TABLE operational_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        occurred_at_utc TEXT NOT NULL,
        severity TEXT NOT NULL,
        source TEXT NOT NULL,
        symbol TEXT,
        message TEXT NOT NULL,
        context TEXT NOT NULL DEFAULT '{}'
    )
    """,
    "CREATE INDEX idx_operational_events_time ON operational_events (occurred_at_utc)",
    """
    CREATE TABLE performance_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at_utc TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('backtest','walk_forward')),
        label TEXT NOT NULL,
        symbols TEXT NOT NULL,
        params TEXT NOT NULL,
        assumptions TEXT NOT NULL,
        report TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_reports_kind_time ON performance_reports (kind, created_at_utc DESC)",
    """
    CREATE TABLE ui_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    )
    """,
)

MIGRATIONS: tuple[Migration, ...] = (Migration(1, "initial schema", _V1),)

LATEST_VERSION = MIGRATIONS[-1].version


def current_version(db: Database) -> int:
    row = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    )
    if row is None:
        return 0
    version_row = db.query_one("SELECT COALESCE(MAX(version), 0) AS v FROM schema_migrations")
    return int(version_row["v"]) if version_row else 0


def apply_migrations(db: Database) -> list[int]:
    """Apply all pending migrations; returns the versions applied."""
    db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at_utc TEXT NOT NULL)"
    )
    installed = current_version(db)
    if installed > LATEST_VERSION:
        raise DatabaseError(
            f"database schema v{installed} is newer than this application (v{LATEST_VERSION}); "
            "refusing to open it."
        )
    applied: list[int] = []
    for migration in MIGRATIONS:
        if migration.version <= installed:
            continue
        with db.transaction() as conn:
            for statement in migration.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at_utc) VALUES (?,?,?)",
                (migration.version, migration.name, datetime.now(UTC).isoformat()),
            )
        applied.append(migration.version)
    return applied
