# 0006 - SQLite in WAL mode with uniqueness enforced by the database

## Context
Signals, rejected candidates, connection events, operational events, performance reports and UI state
must survive restarts, be searchable and never contain the same signal twice, even if two code paths race.

## Decision
* One SQLite file in the per-user data folder, WAL journal, one connection per thread, schema migrations
  with a version table applied at start-up.
* `signals` has `UNIQUE(symbol, target_candle_open_server)` and a unique `signal_id`; a duplicate is
  refused by the database, not only by application code.
* Rejected candidates are stored (with the decisions that rejected them) and purged by retention settings;
  signals and reports have their own retention.
* A signal is stored before it is published. If storage fails, publishing is disabled until storage works
  again (`PublishGuard`).

## Consequences
* `:memory:` databases are per thread, so concurrency tests use files.
* The database is a local convenience store, not an audit log: a user can delete it.
