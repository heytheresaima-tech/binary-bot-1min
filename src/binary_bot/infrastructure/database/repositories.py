"""Repositories over the SQLite schema. All SQL lives here; callers use typed models."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from binary_bot.configuration.settings import DataSettings
from binary_bot.core.enums import Direction, OutcomeResult, StrategyId
from binary_bot.core.models import CandidateRecord, FilterDecision, Signal, SignalOutcome
from binary_bot.infrastructure.database.database import Database

SortColumn = Literal["generated_at_utc", "symbol", "direction", "signal_quality_score"]
_SORT_COLUMNS: frozenset[str] = frozenset(
    {"generated_at_utc", "symbol", "direction", "signal_quality_score"}
)


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


# --------------------------------------------------------------------------- signals


@dataclass(frozen=True, slots=True)
class SignalQuery:
    symbol: str | None = None
    direction: Direction | None = None
    since: datetime | None = None
    until: datetime | None = None
    text: str | None = None
    #: "PENDING" (no settled outcome yet) or an OutcomeResult value (WIN, LOSS, TIE, UNRESOLVED)
    outcome: str | None = None
    sort_by: SortColumn = "generated_at_utc"
    descending: bool = True
    limit: int = 500
    offset: int = 0


@dataclass(frozen=True, slots=True)
class OutcomeRow:
    signal_id: str
    symbol: str
    direction: Direction
    strategies: tuple[str, ...]
    regime: str
    quality: float
    generated_at_utc: datetime
    result: OutcomeResult
    model: str


_SIGNAL_COLUMNS = (
    "signal_id, symbol, broker_symbol, direction, timeframe, expiry_seconds, "
    "target_candle_open_server, analysis_candle_open_server, target_candle_open_utc, "
    "generated_at_utc, generated_at_local, published_at_utc, data_timestamp, "
    "publication_latency_ms, signal_quality_score, score_type, contributing_strategies, "
    "passed_filters, rejected_filters, market_regime, explanation, status, quality_components, "
    "evidence_fingerprint, server_offset_seconds, clock_status, candidate_created_at_utc, "
    "validated_at_utc"
)


def _signal_params(s: Signal) -> tuple[Any, ...]:
    return (
        s.signal_id,
        s.symbol,
        s.broker_symbol,
        s.direction.value,
        s.timeframe,
        s.expiry_seconds,
        s.target_candle_open_server,
        s.analysis_candle_open_server,
        _iso(s.target_candle_open_utc),
        s.generated_at_utc.isoformat(),
        s.generated_at_local.isoformat(),
        _iso(s.published_at_utc),
        _iso(s.data_timestamp),
        s.publication_latency_ms,
        s.signal_quality_score,
        s.score_type.value,
        json.dumps([x.value for x in s.contributing_strategies]),
        json.dumps(list(s.passed_filters)),
        json.dumps(list(s.rejected_filters)),
        s.market_regime,
        s.explanation,
        s.status.value,
        json.dumps(dict(s.quality_components)),
        s.evidence_fingerprint,
        s.server_offset_seconds,
        s.clock_status,
        _iso(s.candidate_created_at_utc),
        _iso(s.validated_at_utc),
    )


def row_to_signal(row: sqlite3.Row) -> Signal:
    return Signal.model_validate(
        {
            "signal_id": row["signal_id"],
            "symbol": row["symbol"],
            "broker_symbol": row["broker_symbol"],
            "direction": row["direction"],
            "timeframe": row["timeframe"],
            "expiry_seconds": row["expiry_seconds"],
            "target_candle_open_server": row["target_candle_open_server"],
            "analysis_candle_open_server": row["analysis_candle_open_server"],
            "target_candle_open_utc": row["target_candle_open_utc"],
            "generated_at_utc": row["generated_at_utc"],
            "generated_at_local": row["generated_at_local"],
            "published_at_utc": row["published_at_utc"],
            "data_timestamp": row["data_timestamp"],
            "publication_latency_ms": row["publication_latency_ms"],
            "signal_quality_score": row["signal_quality_score"],
            "score_type": row["score_type"],
            "contributing_strategies": json.loads(row["contributing_strategies"]),
            "passed_filters": json.loads(row["passed_filters"]),
            "rejected_filters": json.loads(row["rejected_filters"]),
            "market_regime": row["market_regime"],
            "explanation": row["explanation"],
            "status": row["status"],
            "quality_components": json.loads(row["quality_components"] or "{}"),
            "evidence_fingerprint": row["evidence_fingerprint"],
            "server_offset_seconds": row["server_offset_seconds"],
            "clock_status": row["clock_status"],
            "candidate_created_at_utc": row["candidate_created_at_utc"],
            "validated_at_utc": row["validated_at_utc"],
        }
    )


class SignalRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def insert(self, signal: Signal) -> bool:
        """Insert unless the (symbol, target candle) or signal_id already exists. True if inserted."""
        placeholders = ",".join("?" * 28)
        with self._db.transaction() as conn:
            cur = conn.execute(
                f"INSERT INTO signals ({_SIGNAL_COLUMNS}) VALUES ({placeholders}) "
                "ON CONFLICT DO NOTHING",
                _signal_params(signal),
            )
            return cur.rowcount == 1

    def exists_for_target(self, symbol: str, target_candle_open_server: int) -> bool:
        row = self._db.query_one(
            "SELECT 1 FROM signals WHERE symbol=? AND target_candle_open_server=?",
            (symbol, target_candle_open_server),
        )
        return row is not None

    def get(self, signal_id: str) -> Signal | None:
        row = self._db.query_one(
            f"SELECT {_SIGNAL_COLUMNS} FROM signals WHERE signal_id=?", (signal_id,)
        )
        return None if row is None else row_to_signal(row)

    def query(self, q: SignalQuery | None = None) -> list[Signal]:
        q = q or SignalQuery()
        where, params = self._where(q)
        sort = q.sort_by if q.sort_by in _SORT_COLUMNS else "generated_at_utc"
        order = "DESC" if q.descending else "ASC"
        sql = (
            f"SELECT {_SIGNAL_COLUMNS} FROM signals {where} "
            f"ORDER BY {sort} {order}, signal_id ASC LIMIT ? OFFSET ?"
        )
        rows = self._db.query_all(sql, (*params, max(1, q.limit), max(0, q.offset)))
        return [row_to_signal(r) for r in rows]

    def count(self, q: SignalQuery | None = None) -> int:
        where, params = self._where(q or SignalQuery())
        row = self._db.query_one(f"SELECT COUNT(*) AS n FROM signals {where}", tuple(params))
        return int(row["n"]) if row else 0

    @staticmethod
    def _where(q: SignalQuery) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if q.symbol:
            clauses.append("symbol = ?")
            params.append(q.symbol.upper())
        if q.direction:
            clauses.append("direction = ?")
            params.append(q.direction.value)
        if q.since:
            clauses.append("generated_at_utc >= ?")
            params.append(q.since.astimezone(UTC).isoformat())
        if q.until:
            clauses.append("generated_at_utc < ?")
            params.append(q.until.astimezone(UTC).isoformat())
        if q.outcome:
            if q.outcome.upper() == "PENDING":
                clauses.append(
                    "NOT EXISTS (SELECT 1 FROM signal_outcomes o WHERE o.signal_id = signals.signal_id)"
                )
            else:
                clauses.append(
                    "EXISTS (SELECT 1 FROM signal_outcomes o "
                    "WHERE o.signal_id = signals.signal_id AND o.result = ?)"
                )
                params.append(q.outcome.upper())
        if q.text:
            like = f"%{q.text.strip().lower()}%"
            clauses.append(
                "(lower(signal_id) LIKE ? OR lower(symbol) LIKE ? OR lower(contributing_strategies) LIKE ? "
                "OR lower(market_regime) LIKE ? OR lower(explanation) LIKE ?)"
            )
            params.extend([like] * 5)
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    # ----- outcomes
    def pending_outcomes(self, symbol: str | None = None) -> list[Signal]:
        sql = (
            f"SELECT {_SIGNAL_COLUMNS} FROM signals s WHERE NOT EXISTS "
            "(SELECT 1 FROM signal_outcomes o WHERE o.signal_id = s.signal_id)"
        )
        params: tuple[Any, ...] = ()
        if symbol:
            sql += " AND symbol = ?"
            params = (symbol,)
        sql += " ORDER BY target_candle_open_server ASC"
        return [row_to_signal(r) for r in self._db.query_all(sql, params)]

    def save_outcome(self, outcome: SignalOutcome) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO signal_outcomes (signal_id, result, entry_price, expiry_price, "
                "resolved_at_utc, model, note) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(signal_id) DO UPDATE SET result=excluded.result, "
                "entry_price=excluded.entry_price, expiry_price=excluded.expiry_price, "
                "resolved_at_utc=excluded.resolved_at_utc, model=excluded.model, note=excluded.note",
                (
                    outcome.signal_id,
                    outcome.result.value,
                    outcome.entry_price,
                    outcome.expiry_price,
                    outcome.resolved_at_utc.isoformat(),
                    outcome.model,
                    outcome.note,
                ),
            )
            status = "EXPIRED" if outcome.result is OutcomeResult.UNRESOLVED else "RESOLVED"
            conn.execute(
                "UPDATE signals SET status=? WHERE signal_id=?", (status, outcome.signal_id)
            )

    def outcomes_for(self, signal_ids: Sequence[str]) -> dict[str, SignalOutcome]:
        """The stored (proxy) outcome of each given signal that has one."""
        found: dict[str, SignalOutcome] = {}
        ids = list(signal_ids)
        for start in range(0, len(ids), 500):  # stay far below SQLite's bound-variable limit
            chunk = ids[start : start + 500]
            marks = ",".join("?" * len(chunk))
            rows = self._db.query_all(
                "SELECT signal_id, result, entry_price, expiry_price, resolved_at_utc, model, note "
                f"FROM signal_outcomes WHERE signal_id IN ({marks})",
                tuple(chunk),
            )
            for r in rows:
                found[r["signal_id"]] = SignalOutcome(
                    signal_id=r["signal_id"],
                    result=OutcomeResult(r["result"]),
                    entry_price=r["entry_price"],
                    expiry_price=r["expiry_price"],
                    resolved_at_utc=datetime.fromisoformat(r["resolved_at_utc"]),
                    model=r["model"],
                    note=r["note"] or "",
                )
        return found

    def outcome_rows(self, since: datetime | None = None) -> list[OutcomeRow]:
        sql = (
            "SELECT s.signal_id, s.symbol, s.direction, s.contributing_strategies, s.market_regime, "
            "s.signal_quality_score, s.generated_at_utc, o.result, o.model "
            "FROM signals s JOIN signal_outcomes o ON o.signal_id = s.signal_id"
        )
        params: tuple[Any, ...] = ()
        if since:
            sql += " WHERE s.generated_at_utc >= ?"
            params = (since.astimezone(UTC).isoformat(),)
        sql += " ORDER BY s.generated_at_utc ASC"
        return [
            OutcomeRow(
                signal_id=r["signal_id"],
                symbol=r["symbol"],
                direction=Direction(r["direction"]),
                strategies=tuple(json.loads(r["contributing_strategies"])),
                regime=r["market_regime"],
                quality=float(r["signal_quality_score"]),
                generated_at_utc=datetime.fromisoformat(r["generated_at_utc"]),
                result=OutcomeResult(r["result"]),
                model=r["model"],
            )
            for r in self._db.query_all(sql, params)
        ]

    def counts_by_symbol(self, since: datetime | None = None) -> dict[str, int]:
        sql = "SELECT symbol, COUNT(*) AS n FROM signals"
        params: tuple[Any, ...] = ()
        if since:
            sql += " WHERE generated_at_utc >= ?"
            params = (since.astimezone(UTC).isoformat(),)
        sql += " GROUP BY symbol"
        return {r["symbol"]: int(r["n"]) for r in self._db.query_all(sql, params)}


# --------------------------------------------------------------------------- candidates


def _decision_json(d: FilterDecision) -> dict[str, Any]:
    return {
        "layer": d.layer.value,
        "passed": d.passed,
        "score": d.score,
        "reason": d.reason,
        "details": dict(d.details),
    }


class CandidateRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _params(rec: CandidateRecord, signal_id: str | None) -> tuple[Any, ...]:
        c = rec.candidate
        return (
            c.symbol,
            c.strategy_id.value,
            c.direction.value,
            c.setup,
            c.evaluated_at_utc.isoformat(),
            c.target_candle_open_server,
            c.raw_score,
            1 if rec.accepted else 0,
            json.dumps(list(rec.rejection_reasons)),
            json.dumps([_decision_json(d) for d in rec.decisions]),
            json.dumps(
                {
                    "style": c.style.value,
                    "trigger_conditions": list(c.trigger_conditions),
                    "supporting_features": dict(c.supporting_features),
                    "invalidating_conditions": list(c.invalidating_conditions),
                    "explanation": c.explanation,
                    "component_scores": dict(rec.component_scores),
                }
            ),
            signal_id,
        )

    def insert_many(
        self, records: Sequence[CandidateRecord], signal_ids: dict[int, str] | None = None
    ) -> int:
        """Insert candidate diagnostics (rejected ones are kept). Duplicates are ignored."""
        if not records:
            return 0
        inserted = 0
        with self._db.transaction() as conn:
            for idx, rec in enumerate(records):
                sid = (signal_ids or {}).get(idx)
                cur = conn.execute(
                    "INSERT INTO candidates (symbol, strategy_id, direction, setup, evaluated_at_utc, "
                    "target_candle_open_server, raw_score, accepted, rejection_reasons, decisions, "
                    "evidence, signal_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                    self._params(rec, sid),
                )
                inserted += cur.rowcount
        return inserted

    def recent(
        self, limit: int = 200, *, rejected_only: bool = False, symbol: str | None = None
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT symbol, strategy_id, direction, setup, evaluated_at_utc, "
            "target_candle_open_server, raw_score, accepted, rejection_reasons, signal_id "
            "FROM candidates"
        )
        clauses: list[str] = []
        params: list[Any] = []
        if rejected_only:
            clauses.append("accepted = 0")
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.upper())
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id DESC LIMIT ?"
        return [dict(r) for r in self._db.query_all(sql, (*params, limit))]

    def rejection_reason_counts(self, limit: int = 10) -> list[tuple[str, int]]:
        """Most frequent first-listed rejection reasons (layer prefix kept) among rejected candidates."""
        counts: dict[str, int] = {}
        for r in self._db.query_all(
            "SELECT rejection_reasons FROM candidates WHERE accepted = 0 ORDER BY id DESC LIMIT 5000"
        ):
            reasons = json.loads(r["rejection_reasons"] or "[]")
            if reasons:
                key = str(reasons[0]).split(":")[0].strip()[:80]
                counts[key] = counts.get(key, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]

    def counts(self) -> dict[str, int]:
        rows = self._db.query_all(
            "SELECT accepted, COUNT(*) AS n FROM candidates GROUP BY accepted"
        )
        out = {"accepted": 0, "rejected": 0}
        for r in rows:
            out["accepted" if r["accepted"] else "rejected"] = int(r["n"])
        return out


def persist_analysis(
    db: Database,
    signal: Signal | None,
    records: Sequence[CandidateRecord],
) -> bool:
    """Atomically persist a published signal (if any) with all candidate diagnostics.

    Returns False when the signal already existed (duplicate event) - nothing is published twice.
    """
    with db.transaction():
        inserted = True
        signal_ids: dict[int, str] = {}
        if signal is not None:
            inserted = SignalRepository(db).insert(signal)
            if inserted:
                contributing = set(signal.contributing_strategies)
                for idx, rec in enumerate(records):
                    if (
                        rec.accepted
                        and rec.candidate.strategy_id in contributing
                        and rec.candidate.direction is signal.direction
                    ):
                        signal_ids[idx] = signal.signal_id
        CandidateRepository(db).insert_many(records, signal_ids)
        return inserted


# --------------------------------------------------------------------------- events / reports / ui


class ConnectionEventRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, old: str, new: str, reason: str, detail: str = "") -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO connection_events (occurred_at_utc, old_state, new_state, reason, detail) "
                "VALUES (?,?,?,?,?)",
                (_now_iso(), old, new, reason, detail),
            )

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            "SELECT occurred_at_utc, old_state, new_state, reason, detail FROM connection_events "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]


class OperationalEventRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        severity: str,
        source: str,
        message: str,
        *,
        symbol: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO operational_events (occurred_at_utc, severity, source, symbol, message, "
                "context) VALUES (?,?,?,?,?,?)",
                (
                    _now_iso(),
                    severity,
                    source,
                    symbol,
                    message,
                    json.dumps(context or {}, default=str),
                ),
            )

    def recent(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._db.query_all(
            "SELECT occurred_at_utc, severity, source, symbol, message, context "
            "FROM operational_events ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]


class ReportRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def save(
        self,
        kind: Literal["backtest", "walk_forward"],
        label: str,
        symbols: Sequence[str],
        params: dict[str, Any],
        assumptions: dict[str, Any],
        report: dict[str, Any],
    ) -> int:
        with self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO performance_reports (created_at_utc, kind, label, symbols, params, "
                "assumptions, report) VALUES (?,?,?,?,?,?,?)",
                (
                    _now_iso(),
                    kind,
                    label,
                    json.dumps(list(symbols)),
                    json.dumps(params, default=str),
                    json.dumps(assumptions, default=str),
                    json.dumps(report, default=str),
                ),
            )
            return int(cur.lastrowid or 0)

    def latest(self, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql = "SELECT id, created_at_utc, kind, label, symbols, params, assumptions, report FROM performance_reports"
        params: tuple[Any, ...] = ()
        if kind:
            sql += " WHERE kind = ?"
            params = (kind,)
        sql += " ORDER BY id DESC LIMIT ?"
        out: list[dict[str, Any]] = []
        for r in self._db.query_all(sql, (*params, limit)):
            out.append(
                {
                    "id": r["id"],
                    "created_at_utc": r["created_at_utc"],
                    "kind": r["kind"],
                    "label": r["label"],
                    "symbols": json.loads(r["symbols"]),
                    "params": json.loads(r["params"]),
                    "assumptions": json.loads(r["assumptions"]),
                    "report": json.loads(r["report"]),
                }
            )
        return out


class UiStateRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self._db.query_one("SELECT value FROM ui_state WHERE key=?", (key,))
        return default if row is None else str(row["value"])

    def set(self, key: str, value: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO ui_state (key, value, updated_at_utc) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at_utc=excluded.updated_at_utc",
                (key, value, _now_iso()),
            )


def purge_expired(
    db: Database, settings: DataSettings, now: datetime | None = None
) -> dict[str, int]:
    """Apply the configured data-retention policy. Returns rows deleted per table."""
    now = now or datetime.now(UTC)
    cutoffs = {
        "signals": now - timedelta(days=settings.signal_retention_days),
        "candidates": now - timedelta(days=settings.candidate_retention_days),
        "operational_events": now - timedelta(days=settings.diagnostics_retention_days),
        "connection_events": now - timedelta(days=settings.diagnostics_retention_days),
    }
    columns = {
        "signals": "generated_at_utc",
        "candidates": "evaluated_at_utc",
        "operational_events": "occurred_at_utc",
        "connection_events": "occurred_at_utc",
    }
    deleted: dict[str, int] = {}
    with db.transaction() as conn:
        for table, cutoff in cutoffs.items():
            cur = conn.execute(
                f"DELETE FROM {table} WHERE {columns[table]} < ?", (cutoff.isoformat(),)
            )
            deleted[table] = cur.rowcount
    return deleted


__all__ = [
    "CandidateRepository",
    "ConnectionEventRepository",
    "OperationalEventRepository",
    "OutcomeRow",
    "ReportRepository",
    "SignalQuery",
    "SignalRepository",
    "StrategyId",
    "UiStateRepository",
    "persist_analysis",
    "purge_expired",
    "row_to_signal",
]
