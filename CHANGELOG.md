# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - unreleased (release candidate)

First functional version. It is a **manual signal-analysis aid**: it reads MetaTrader 5 market data and
shows CALL, PUT or NO SIGNAL for the next one-minute candle of EURUSD, GBPUSD, USDJPY, USDCHF and AUDUSD.
It never places orders and never talks to a broker or trading platform.

### Added
- **MetaTrader 5 layer:** terminal discovery (manual path, running terminal, registry, MetaQuotes data
  folders, common folders) with no duplicate launches; a connection state machine with bounded exponential
  backoff; broker symbol mapping (`EURUSD.a`, `EURUSDm`, ...); closed M1 candles, ticks, digits and point
  size; a measured (never assumed) server-time offset.
- **Data quality (layer 1):** closed market, stale or missing ticks, short history, gaps, duplicates,
  out-of-order and invalid candles, price jumps, restated candles. Failure disables publishing for that
  instrument only.
- **Features and strategies:** causal M1/M5/M15 features (only completed higher-timeframe bars), an
  explainable regime classifier, and five independent strategy modules: structure and liquidity, trend
  continuation, volatility and momentum, advanced price action, statistical mean reversion with a trend veto.
- **Signal engine:** ten validation layers, objective conflict resolution (unresolved means rejected),
  late-signal rejection, a deterministic signal id, a database-enforced one-signal-per-candle rule, rejected
  candidates kept for diagnostics, and the score labelled "Signal Quality Score - Not Win Probability".
- **Backtesting:** a causal proxy backtester (`binary-bot-backtest`) with explicit settlement assumptions,
  train/validation/out-of-sample partitions, walk-forward evaluation, regime and strategy segmentation,
  confidence intervals, multiple-testing correction and surrogate (structure-destroyed) controls.
- **Live runtime:** one isolated monitor per instrument, a candle-boundary scheduler that records measured
  delays, a bounded worker pool, health reporting, SQLite storage with migrations and retention, structured
  rotating logs with credential redaction.
- **Desktop application (PySide6):** dashboard with five instrument cards and a signal feed, live analysis,
  searchable history with CSV export, analytics (live results and stored backtests kept apart), diagnostics
  and settings; dark and high-contrast themes; resizable, high-DPI aware; single-instance lock.
- **Packaging:** a one-folder PyInstaller build, a headless `--self-check`, GitHub Actions for CI, the
  Windows build and releases, hash-locked dependencies, a license inventory and third-party notices.
- **License:** Apache License 2.0 (`LICENSE`, `NOTICE`), declared in the package metadata and shipped in the
  Windows archive.
- **Release safety:** the release workflow can be rehearsed ("Run workflow") without publishing anything;
  packaging is done by a tested script that writes a standard `sha256sum` checksum file and refuses an
  archive without the executable and the license files.

### Known limitations
- **Never run against a real MetaTrader 5 terminal.** All MT5 behaviour was developed against test doubles;
  `tests/mt5_live` holds read-only checks for you to run on Windows (see docs/MT5_INTEGRATION.md).
- **No real-market backtest has been run**, because no market data was available during development. The
  strategies' rules have not been shown to have any edge. Results, when you produce them, are a proxy for
  MT5 candle prices and not any trading platform's settlement.
- The Signal Quality Score is a ranking aid, not a probability of winning.
- The executable is not code-signed, so Windows SmartScreen may warn.
- Developed and tested locally on Python 3.11; CI verifies Python 3.12 on Ubuntu and Windows. Python 3.13
  is untested.
