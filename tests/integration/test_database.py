from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from binary_bot.configuration.settings import DataSettings
from binary_bot.core.enums import Direction, FilterLayer, OutcomeResult, SetupStyle, StrategyId
from binary_bot.core.exceptions import DatabaseError
from binary_bot.core.models import (
    CandidateRecord,
    DataRequirements,
    FilterDecision,
    SignalOutcome,
    StrategyCandidate,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import (
    LATEST_VERSION,
    apply_migrations,
    current_version,
)
from binary_bot.infrastructure.database.repositories import (
    CandidateRepository,
    ConnectionEventRepository,
    OperationalEventRepository,
    ReportRepository,
    SignalQuery,
    SignalRepository,
    UiStateRepository,
    persist_analysis,
    purge_expired,
)
from fixtures.factories import make_signal

T0 = datetime(2026, 12, 7, 10, 0, 0, tzinfo=UTC)


def make_record(
    strategy: StrategyId = StrategyId.TREND_CONTINUATION,
    direction: Direction = Direction.CALL,
    target: int = 1_800_000_060,
    accepted: bool = True,
    symbol: str = "EURUSD",
) -> CandidateRecord:
    cand = StrategyCandidate(
        strategy_id=strategy,
        symbol=symbol,
        direction=direction,
        evaluated_at_utc=T0,
        target_candle_open_server=target,
        target_candle_open_utc=T0,
        setup="pullback",
        style=SetupStyle.CONTINUATION,
        trigger_conditions=("a",),
        supporting_features={"adx": 25.0},
        invalidating_conditions=("b",),
        raw_score=0.7,
        data_requirements=DataRequirements(100),
        explanation="why",
    )
    decisions = (
        FilterDecision(
            FilterLayer.MARKET_REGIME, accepted, 0.8, "ok" if accepted else "bad regime"
        ),
    )
    return CandidateRecord(
        cand, decisions, accepted, () if accepted else ("bad regime",), {"regime": 0.8}
    )


def test_migrations_apply_once_and_are_recorded(tmp_path: Path) -> None:
    database = Database(tmp_path / "m.sqlite3")
    assert current_version(database) == 0
    assert apply_migrations(database) == [1]
    assert apply_migrations(database) == []
    assert current_version(database) == LATEST_VERSION
    tables = {
        r["name"] for r in database.query_all("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {
        "signals",
        "signal_outcomes",
        "candidates",
        "connection_events",
        "operational_events",
        "performance_reports",
        "ui_state",
        "schema_migrations",
    } <= tables
    journal = database.query_one("PRAGMA journal_mode")
    assert journal is not None and journal[0].lower() == "wal"
    database.close()


def test_database_from_newer_version_is_refused(tmp_path: Path) -> None:
    database = Database(tmp_path / "newer.sqlite3")
    apply_migrations(database)
    database.execute(
        "INSERT INTO schema_migrations VALUES (?,?,?)", (LATEST_VERSION + 5, "future", "x")
    )
    with pytest.raises(DatabaseError, match="newer"):
        apply_migrations(database)
    database.close()


def test_failed_migration_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from binary_bot.infrastructure.database import migrations as mig

    bad = mig.Migration(99, "bad", ("CREATE TABLE ok_table (x INTEGER)", "THIS IS NOT SQL"))
    monkeypatch.setattr(mig, "MIGRATIONS", (*mig.MIGRATIONS, bad))
    monkeypatch.setattr(mig, "LATEST_VERSION", 99)
    database = Database(tmp_path / "rb.sqlite3")
    with pytest.raises(DatabaseError):
        mig.apply_migrations(database)
    assert database.query_one("SELECT name FROM sqlite_master WHERE name='ok_table'") is None
    assert mig.current_version(database) == 0 or mig.current_version(database) == 1
    database.close()


def test_signal_insert_roundtrip_preserves_every_field(db: Database) -> None:
    repo = SignalRepository(db)
    sig = make_signal()
    assert repo.insert(sig) is True
    loaded = repo.get(sig.signal_id)
    assert loaded == sig
    assert loaded is not None and loaded.generated_at_utc.tzinfo is not None
    assert loaded.quality_components["historical_reliability"] is None


def test_duplicate_signal_event_is_rejected_by_database_constraint(db: Database) -> None:
    repo = SignalRepository(db)
    first = make_signal(direction=Direction.CALL)
    assert repo.insert(first)
    assert not repo.insert(first)  # same id
    # Same symbol + target candle but different direction/id: still the same signal event.
    other = make_signal(direction=Direction.PUT, signal_id="BB1-other-id-xyz")
    assert not repo.insert(other)
    assert repo.count() == 1
    assert repo.exists_for_target("EURUSD", first.target_candle_open_server)
    assert not repo.exists_for_target("GBPUSD", first.target_candle_open_server)
    assert repo.insert(make_signal(symbol="GBPUSD"))  # different symbol is a different event


def test_check_constraints_block_invalid_rows(db: Database) -> None:
    with pytest.raises(DatabaseError), db.transaction() as conn:
        conn.execute("UPDATE signals SET direction='SIDEWAYS'")
        conn.execute(
            "INSERT INTO signals (signal_id, symbol, broker_symbol, direction, timeframe, expiry_seconds, "
            "target_candle_open_server, analysis_candle_open_server, generated_at_utc, generated_at_local, "
            "signal_quality_score, score_type, contributing_strategies, passed_filters, rejected_filters, "
            "market_regime, explanation, status) VALUES ('x','E','E','BUY','M1',60,1,0,'a','b',0.5,'s','[]','[]','[]','r','e','PUBLISHED')"
        )


def test_query_filters_sorting_search_and_paging(db: Database) -> None:
    repo = SignalRepository(db)
    rows = [
        make_signal(
            symbol="EURUSD",
            direction=Direction.CALL,
            target_server=1_800_000_060,
            generated_at=T0,
            quality=0.9,
            regime="STRONG_UPTREND",
        ),
        make_signal(
            symbol="GBPUSD",
            direction=Direction.PUT,
            target_server=1_800_000_120,
            generated_at=T0 + timedelta(minutes=1),
            quality=0.6,
            regime="SIDEWAYS",
            strategies=(StrategyId.STATISTICAL_REVERSION,),
        ),
        make_signal(
            symbol="USDJPY",
            direction=Direction.PUT,
            target_server=1_800_000_180,
            generated_at=T0 + timedelta(minutes=2),
            quality=0.75,
            explanation="liquidity sweep reversal",
        ),
    ]
    for r in rows:
        assert repo.insert(r)
    assert [s.symbol for s in repo.query()] == ["USDJPY", "GBPUSD", "EURUSD"]  # newest first
    assert [s.symbol for s in repo.query(SignalQuery(descending=False))] == [
        "EURUSD",
        "GBPUSD",
        "USDJPY",
    ]
    assert [
        s.symbol
        for s in repo.query(SignalQuery(direction=Direction.PUT, sort_by="signal_quality_score"))
    ] == ["USDJPY", "GBPUSD"]
    assert [s.symbol for s in repo.query(SignalQuery(symbol="gbpusd"))] == ["GBPUSD"]
    assert [s.symbol for s in repo.query(SignalQuery(text="LIQUIDITY"))] == ["USDJPY"]
    assert [s.symbol for s in repo.query(SignalQuery(text="statistical_reversion"))] == ["GBPUSD"]
    assert [
        s.symbol
        for s in repo.query(
            SignalQuery(since=T0 + timedelta(seconds=30), until=T0 + timedelta(minutes=2))
        )
    ] == ["GBPUSD"]
    assert len(repo.query(SignalQuery(limit=1, offset=1))) == 1
    assert repo.count(SignalQuery(direction=Direction.PUT)) == 2
    assert repo.counts_by_symbol() == {"EURUSD": 1, "GBPUSD": 1, "USDJPY": 1}
    # An unknown sort column can never reach SQL.
    assert len(repo.query(SignalQuery(sort_by="signal_id; DROP TABLE signals"))) == 3  # type: ignore[arg-type]
    assert repo.count() == 3


def test_outcome_lifecycle(db: Database) -> None:
    repo = SignalRepository(db)
    sig = make_signal()
    repo.insert(sig)
    assert [s.signal_id for s in repo.pending_outcomes()] == [sig.signal_id]
    repo.save_outcome(SignalOutcome(sig.signal_id, OutcomeResult.WIN, 1.1, 1.1002, T0, "proxy-v1"))
    assert repo.pending_outcomes() == []
    assert repo.get(sig.signal_id).status.value == "RESOLVED"  # type: ignore[union-attr]
    rows = repo.outcome_rows()
    assert len(rows) == 1 and rows[0].result is OutcomeResult.WIN and rows[0].model == "proxy-v1"
    repo.save_outcome(
        SignalOutcome(sig.signal_id, OutcomeResult.UNRESOLVED, None, None, T0, "proxy-v1", "gap")
    )
    assert repo.get(sig.signal_id).status.value == "EXPIRED"  # type: ignore[union-attr]
    assert repo.outcome_rows(since=T0 + timedelta(days=1)) == []


def test_candidates_keep_rejections_and_ignore_duplicates(db: Database) -> None:
    repo = CandidateRepository(db)
    recs = [
        make_record(accepted=True),
        make_record(
            strategy=StrategyId.STRUCTURE_LIQUIDITY, direction=Direction.PUT, accepted=False
        ),
    ]
    assert repo.insert_many(recs) == 2
    assert repo.insert_many(recs) == 0  # re-evaluating the same candle adds nothing
    assert repo.counts() == {"accepted": 1, "rejected": 1}
    rejected = repo.recent(rejected_only=True)
    assert len(rejected) == 1 and "bad regime" in rejected[0]["rejection_reasons"]
    assert repo.insert_many([]) == 0


def test_signals_can_be_filtered_by_outcome(db: Database) -> None:
    repo = SignalRepository(db)
    won = make_signal(target_server=1_800_000_060)
    lost = make_signal(target_server=1_800_000_120, direction=Direction.PUT)
    pending = make_signal(target_server=1_800_000_180)
    for sig in (won, lost, pending):
        repo.insert(sig)
    repo.save_outcome(SignalOutcome(won.signal_id, OutcomeResult.WIN, 1.0, 1.1, T0, "proxy-v1"))
    repo.save_outcome(SignalOutcome(lost.signal_id, OutcomeResult.LOSS, 1.0, 0.9, T0, "proxy-v1"))

    def ids(outcome: str) -> set[str]:
        return {s.signal_id for s in repo.query(SignalQuery(outcome=outcome))}

    assert ids("WIN") == {won.signal_id}
    assert ids("loss") == {lost.signal_id}
    assert ids("PENDING") == {pending.signal_id}
    assert ids("TIE") == set()
    assert repo.count(SignalQuery(outcome="PENDING")) == 1
    assert repo.count(SignalQuery(outcome="WIN", direction=Direction.PUT)) == 0  # filters combine
    assert repo.count(SignalQuery()) == 3


def test_candidate_queries_filter_by_symbol_and_summarise_rejections(db: Database) -> None:
    repo = CandidateRepository(db)
    repo.insert_many(
        [
            make_record(symbol="EURUSD", accepted=False, target=1_800_000_060),
            make_record(symbol="EURUSD", accepted=False, target=1_800_000_120),
            make_record(symbol="GBPUSD", accepted=True, target=1_800_000_060),
        ]
    )
    assert {r["symbol"] for r in repo.recent()} == {"EURUSD", "GBPUSD"}
    assert {r["symbol"] for r in repo.recent(symbol="gbpusd")} == {"GBPUSD"}
    assert [r["symbol"] for r in repo.recent(symbol="EURUSD", rejected_only=True)] == ["EURUSD"] * 2
    assert repo.recent(symbol="USDJPY") == []
    assert repo.rejection_reason_counts() == [("bad regime", 2)]


def test_outcomes_for_returns_only_signals_that_have_one(db: Database) -> None:
    repo = SignalRepository(db)
    a = make_signal(target_server=1_800_000_060)
    b = make_signal(target_server=1_800_000_120, direction=Direction.PUT)
    repo.insert(a)
    repo.insert(b)
    repo.save_outcome(
        SignalOutcome(a.signal_id, OutcomeResult.LOSS, 1.1, 1.0999, T0, "proxy-v1", "n")
    )
    found = repo.outcomes_for([a.signal_id, b.signal_id, "missing"])
    assert set(found) == {a.signal_id}
    assert found[a.signal_id].result is OutcomeResult.LOSS and found[a.signal_id].note == "n"
    assert found[a.signal_id].resolved_at_utc == T0 and repo.outcomes_for([]) == {}
    many = [f"id-{i}" for i in range(1200)] + [a.signal_id]  # chunked lookups
    assert set(repo.outcomes_for(many)) == {a.signal_id}


def test_persist_analysis_is_atomic_and_idempotent(db: Database) -> None:
    sig = make_signal()
    recs = [
        make_record(accepted=True),
        make_record(
            strategy=StrategyId.STATISTICAL_REVERSION, direction=Direction.PUT, accepted=False
        ),
    ]
    assert persist_analysis(db, sig, recs) is True
    assert persist_analysis(db, sig, recs) is False  # duplicate event: nothing published twice
    assert SignalRepository(db).count() == 1
    linked = db.query_all("SELECT signal_id FROM candidates WHERE accepted=1")
    assert [r["signal_id"] for r in linked] == [sig.signal_id]
    assert persist_analysis(db, None, [make_record(target=1_800_000_120, accepted=False)]) is True
    assert CandidateRepository(db).counts()["rejected"] == 2


def test_persist_analysis_rolls_back_on_failure(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: CandidateRepository, records: object, ids: object = None) -> int:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(CandidateRepository, "insert_many", boom)
    with pytest.raises(DatabaseError, match="disk I/O"):
        persist_analysis(db, make_signal(), [make_record()])
    assert SignalRepository(db).count() == 0  # signal insert was rolled back with the candidates


def test_events_reports_and_ui_state(db: Database) -> None:
    ConnectionEventRepository(db).add("DISCONNECTED", "CONNECTING", "start", "detail")
    assert ConnectionEventRepository(db).recent()[0]["new_state"] == "CONNECTING"
    OperationalEventRepository(db).add(
        "WARNING", "monitor", "stale feed", symbol="EURUSD", context={"age": 31}
    )
    assert OperationalEventRepository(db).recent()[0]["symbol"] == "EURUSD"
    reports = ReportRepository(db)
    rid = reports.save("backtest", "unit", ["EURUSD"], {"a": 1}, {"payout": 0.8}, {"win_rate": 0.5})
    latest = reports.latest("backtest")
    assert latest[0]["id"] == rid and latest[0]["assumptions"]["payout"] == 0.8
    assert reports.latest("walk_forward") == []
    ui = UiStateRepository(db)
    assert ui.get("k") is None and ui.get("k", "d") == "d"
    ui.set("k", "v1")
    ui.set("k", "v2")
    assert ui.get("k") == "v2"


def test_retention_purges_only_expired_rows(db: Database) -> None:
    now = datetime(2026, 12, 7, tzinfo=UTC)
    repo = SignalRepository(db)
    repo.insert(make_signal(target_server=1_800_000_060, generated_at=now - timedelta(days=400)))
    repo.insert(make_signal(target_server=1_800_000_120, generated_at=now - timedelta(days=1)))
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO operational_events (occurred_at_utc, severity, source, message) VALUES (?,?,?,?)",
            ((now - timedelta(days=60)).isoformat(), "INFO", "x", "old"),
        )
        conn.execute(
            "INSERT INTO operational_events (occurred_at_utc, severity, source, message) VALUES (?,?,?,?)",
            ((now - timedelta(days=1)).isoformat(), "INFO", "x", "new"),
        )
    deleted = purge_expired(db, DataSettings(), now)
    assert deleted["signals"] == 1 and deleted["operational_events"] == 1
    assert repo.count() == 1


def test_nested_transactions_use_savepoints(db: Database) -> None:
    with db.transaction() as conn:
        conn.execute("INSERT INTO ui_state VALUES ('a','1','t')")
        with pytest.raises(RuntimeError), db.transaction() as inner:
            inner.execute("INSERT INTO ui_state VALUES ('b','2','t')")
            raise RuntimeError("inner failure")
    keys = {r["key"] for r in db.query_all("SELECT key FROM ui_state")}
    assert keys == {"a"}


def test_concurrent_writers_and_readers_do_not_lose_or_duplicate_rows(tmp_path: Path) -> None:
    database = Database(tmp_path / "c.sqlite3")
    apply_migrations(database)
    repo = SignalRepository(database)
    errors: list[BaseException] = []
    stop = threading.Event()

    def writer(sym: str) -> None:
        try:
            for i in range(40):
                repo.insert(make_signal(symbol=sym, target_server=1_800_000_000 + 60 * i))
                repo.insert(
                    make_signal(symbol=sym, target_server=1_800_000_000 + 60 * i)
                )  # duplicate attempt
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop.is_set():
                repo.query(SignalQuery(limit=50))
                repo.count()
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    writers = [
        threading.Thread(target=writer, args=(s,))
        for s in ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")
    ]
    readers = [threading.Thread(target=reader) for _ in range(2)]
    for t in (*writers, *readers):
        t.start()
    for t in writers:
        t.join()
    stop.set()
    for t in readers:
        t.join()
    assert not errors
    assert repo.count() == 5 * 40
    database.close()
    with pytest.raises(DatabaseError):
        database.connection()
