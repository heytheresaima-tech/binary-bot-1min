# Architecture

Binary Bot 1 Min reads MetaTrader 5 market data, runs five independent strategy modules and a ten-layer
validation engine once per closed M1 candle, and shows the result - CALL, PUT or NO SIGNAL for a one-minute
expiry - in a desktop window. It never trades. See [ADR 0009](adr/0009-manual-assistance-only.md).

## Packages and the dependency rule

An inner package never imports an outer one. `tests/unit/test_architecture.py` parses every module and
fails when this table is violated.

| Package | Responsibility | May import |
|---|---|---|
| `core` | enums, exceptions, clocks and the MT5 server-clock estimator, typed models (`Signal`, ...), events | - |
| `configuration` | Pydantic settings, defaults, per-user data folder, settings file store | core |
| `application` | in-process event bus | core |
| `market` | candle containers and a bounded store of closed candles, M5/M15 resampling, indicators and features, symbol mapping, sessions, layer-1 data quality | configuration, core |
| `strategies` | the five strategy modules, the regime classifier, the registry | configuration, core, market |
| `signal_engine` | the ten validation layers, scoring, conflict resolution, proxy settlement | configuration, core, market, strategies |
| `infrastructure` | SQLite (database, migrations, repositories), MetaTrader 5 gateway (api, discovery, connection supervisor, market data), structured logging | configuration, core, market |
| `diagnostics` | the checks that judge real-terminal data (shared with the live tests), the stall monitor, redaction of personal data, and the exportable report (JSON and text); pure functions of plain data | configuration, core, infrastructure, market |
| `backtesting` | proxy simulator, metrics, splits, walk-forward, surrogate controls, live-window parity check, provenance and fingerprints, reports, the batch summary, command-line tool | configuration, core, infrastructure, market, signal_engine, strategies |
| `services` | the live engine: per-instrument monitor, candle scheduler, bounded worker pool, publish guard, runtime | everything except gui and backtesting |
| `gui` | PySide6 pages, widgets, view-models, theme, event bridge, background runner | application, backtesting (stored reports), configuration, core, diagnostics (building and writing the exported report), infrastructure (repositories), market, signal_engine |
| `main` | composition root: command line, start-up, self-check, the `--diagnose` run | everything |

Two consequences worth knowing:

* Strategies and the engine are the same code in the live application and in the backtester, so a
  backtest exercises what runs live.
* The GUI reaches the engine only through the `LiveEngine` protocol (`gui/app_context.py`), so it is tested
  against a stub engine and never imports `services`.

## The live pipeline, once per minute

```
 PC clock ──► CycleScheduler (bb-scheduler)             decides only WHEN to look
                │  lead window: poll ticks, prepare() every instrument
                │  from the boundary: probe until MT5 shows a NEW candle
                ▼
 MT5 ──► InstrumentMonitor.run_analysis (bb-analysis-N, one analysis per instrument at a time)
           1. closed candles (the forming candle is never used)         market.candles
           2. features M1 + completed M5/M15 bars                      market.features
           3. layer 1: data quality                                    market.data_quality
           4. regime, five strategies, layers 2-10                     strategies, signal_engine
           5. STORE the signal (and every rejected candidate)          infrastructure.database
           6. PUBLISH on the event bus                                 application.event_bus
                ▼
 EventBridge (queued Qt signal) ──► GUI thread: cards, feed, live analysis, history, diagnostics
```

* The candle that is analysed is always identified by MT5's own bar-open timestamp. The PC clock only
  decides when to look; an instrument that never shows a new candle is reported as a missed candle and is
  never analysed on stale data.
* Higher-timeframe features are warmed before the boundary, so after it only the M1 stack remains.
* Ordering guarantee for a signal: decide, then store, then publish. A signal that could not be stored is
  not released (`PublishGuard`).
* Isolation: each instrument owns its candle store, feature cache and engine instance. Every entry point
  converts exceptions into a recorded health state. One failing instrument, or a strategy bug, never stops
  the others and never crashes the application. A critical data-integrity failure (layer 1) disables
  publishing for that instrument.

## Threads

All engine threads are daemon threads and their number is bounded by configuration.

| Thread | Job |
|---|---|
| GUI (main) | Qt event loop only; it never calls MT5 and runs no database query |
| `bb-mt5` | connection supervisor (`Mt5ConnectionManager.step` loop); binds instruments once connected and unbinds them when the terminal is lost |
| `bb-scheduler` | candle-boundary scheduler |
| `bb-health` | periodic health report |
| `bb-stall` | heartbeat that sleeps for 50 ms and records how late it wakes: a late wake-up means that **all** Python threads were frozen (see [AUDIT](AUDIT_2026-12-08.md), F1) |
| `bb-analysis-N` | `market.worker_threads` workers (default 3) behind a queue bounded by `market.max_analysis_queue` (default 32) |
| Qt thread pool | `BackgroundRunner`: database reads for the GUI, "latest wins" per key, at most two threads |

Events travel from engine threads to the GUI through `EventBridge`, which re-emits every bus event over one
queued Qt signal. Handlers on the bus run on the publisher's thread, so they must be quick.

## Start-up and shutdown order

Start (eight reported steps): settings, logging, local database (all in `main.bootstrap`), then in the
runtime the analysis engine, the MT5 supervisor, symbol resolution, history load and the armed scheduler.
The window is shown after step 3 and fills in as the remaining steps report progress.

Shutdown: the window asks the engine to stop on a background thread and closes when it has stopped:
stop accepting boundaries, drain the workers, stop diagnostics, stop the supervisor, detach from MT5 (the
terminal is closed only if `terminal.close_terminal_on_exit` is set **and** this application started it),
then the owner closes the database, the bridge and the log files.

A second instance on the same data folder is refused (exit code 3) with a `QLockFile`; a lock left by a
crashed process is recognised as stale after 30 seconds.

## Persistence

SQLite (see [ADR 0006](adr/0006-sqlite-persistence.md)) in the per-user data folder
(`%LOCALAPPDATA%\BinaryBot1Min` on Windows, or `BINARY_BOT_DATA_DIR`):

| Table | Content |
|---|---|
| `signals`, `signal_outcomes` | published signals (unique per symbol and target candle) and their proxy outcomes |
| `candidates` | every candidate the engine considered, with the decisions that rejected it |
| `connection_events`, `operational_events` | MT5 state changes, errors, warnings |
| `performance_reports` | stored backtest reports |
| `ui_state` | window geometry and last page |

Settings live in `config.json` next to the database (validated by Pydantic; a corrupt file is renamed to
`config.json.corrupt-<time>` and defaults are loaded with a visible warning). Logs are JSON lines in
`logs\binary_bot.log` with rotation and credential redaction.

## The GUI

Pages: Dashboard (five instrument cards and the signal feed), Live analysis, History (search, filters,
paging, evidence, CSV export), Analytics (live results and stored backtests, kept apart), Diagnostics,
Settings. The theme (dark or high contrast) is measured against WCAG AA text contrast in the tests, and the
layout follows the window size and the UI scale setting.
