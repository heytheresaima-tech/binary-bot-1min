# 0002 - Layered packages with a mechanically enforced dependency rule

## Context
The application mixes pure numerical logic (features, strategies, the signal engine), I/O (SQLite,
MetaTrader 5, logging), concurrency (scheduler, worker pool) and a Qt user interface. Mixing them makes the
core untestable and lets a UI import leak into the decision path.

## Decision
Packages form layers; an inner package never imports an outer one. The allowed imports are listed in
`tests/unit/test_architecture.py` and drawn in [ARCHITECTURE.md](../ARCHITECTURE.md). In particular
* `core`, `configuration`, `market`, `strategies`, `signal_engine` and `application` import neither Qt,
  `sqlite3` nor `MetaTrader5`;
* the GUI talks to the engine through the `LiveEngine` protocol and to storage through repositories, and
  never imports `services`;
* `main.py` is the only composition root.

The test parses every module's imports, so a violation fails the build instead of showing up later as a
circular import. The first run of that analysis found one inversion (`market.symbols` imported a data
class from `infrastructure.mt5`); the class now lives in `market.symbols`.

## Consequences
* Strategies and the engine run unchanged in the live application and in the backtester.
* A new package must be added to the rule explicitly.
