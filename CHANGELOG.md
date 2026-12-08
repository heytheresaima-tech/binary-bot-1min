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

### Fixed (found by the 2026-12-08 audit, see docs/AUDIT_2026-12-08.md)
- An instrument whose first history download failed stayed dead until a reconnect; every instrument that is
  not ready is now retried (5 s, 10 s, 20 s, 40 s, then every 60 s) without touching the working ones.
- A running terminal whose installation path Windows would not reveal (typically started as administrator)
  was invisible, so a second terminal could be launched; the application now reports the problem and launches
  nothing.
- The documentation claimed `--latency-ms` models entry latency; it only drives the lateness gate (now
  documented and pinned by a test).
- `python -m binary_bot` works; a silent weekend no longer writes one INFO log line per symbol per minute.
- The server-clock estimator no longer treats the first tick it reads as fresh evidence, so stale ticks at
  start-up can no longer "verify" a wrong server offset.

- A CSV row whose volume or spread cell is empty or unreadable no longer makes the whole file fail with an
  unrelated error: the row keeps its prices, the cell becomes 0 and the number of such rows is reported. A
  damaged or binary file gives a clear message instead of a traceback; blank lines before a tab-separated
  header no longer defeat the delimiter guess; report files of a symbol label containing a dot keep their
  whole name, and labels cannot leave the output folder; with `--max-bars` the report describes the bars
  actually evaluated, not the whole file.

- When the terminal path set in Settings does not exist and another terminal is used instead (a deliberate
  fallback), the Diagnostics page now says so in an amber notice, the diagnostics report records it
  (`connection.notice` and a WARN check) and it goes away once the path works or is cleared.
- The generated style icons no longer stay behind in the Windows temp folder: they live in a folder of the
  running process that is removed when it exits.

### Changed (validation tooling)
- The Windows build verifies the real build before zipping it: required parts (Qt platform plugins, the
  MetaTrader5 extension, NumPy, SciPy, licenses), a native self-check that demands the real `windows` Qt
  platform, both self-checks from an empty working folder, and proof that the program wrote nothing into its
  own installation folder. `--self-check-platform native` and a richer, user-name-free self-check report.
- `tests/mt5_live` was rewritten: attach-only (never launches a terminal), all five pairs, the time
  convention, tick freshness, synchronisation, boundary timing, terminal reuse and a two-boundary engine run.
  Its rules are unit-tested pure functions and the suite was rehearsed against a simulated terminal with
  seven injected faults. A guard limits the application to read-only MetaTrader5 functions.
- **Operational diagnostics:** `BinaryBot1Min.exe --diagnose` (no window, attach-only, 150 s by default) and
  Diagnostics, *Export diagnostics report...* write a JSON and a text report: connection and terminal build, the
  measured server clock, per pair the broker symbol, candle times (raw server epoch and UTC), freshness, spread
  and forming-candle lag, the delay distributions (new candle noticed, analysis time, signal release), the
  slowest call of every MetaTrader 5 function, the longest time all Python threads were frozen since the
  engine started (when it began and the call that was running then), the slowest new-candle detection of every
  pair, recent events and a verdict. No login, password or account data; the Windows user and
  computer names are replaced. The Windows build runs it on the built executable (no terminal: it must fail
  clearly). `main.py --diagnose` exit codes: 0 no check failed, 1 a check failed, 2 usage or write error.
- **`docs/WINDOWS_VALIDATION.md`:** the owner's step-by-step checklist for a real Windows PC and terminal
  (download and checksum, native self-check, discovery, terminal reuse, five symbols, freshness and time
  convention, candle synchronisation, no-terminal message, reconnection, responsiveness, shutdown, a full day).

### Changed (backtest tooling; audit findings F4, F5, F6, F10)
- **Five instruments, one command:** `binary-bot-backtest --pair EURUSD=eurusd.csv --pair GBPUSD=gbpusd.csv ...`
  runs one data set per instrument in isolation (one failing does not stop the others), writes a report per
  instrument and one summary table with the raw and the corrected p-value, the failures, a pooled
  out-of-sample line (indicative only) and a batch fingerprint.
- **Multiple comparisons:** `--family-size N` (set automatically to the number of instruments) makes a CANDIDATE
  EDGE need p < 0.05 / N. A candidate is also withdrawn, with the reasons listed, when walk-forward does not
  confirm it or when the data had no usable spread.
- **Spread-less data no longer loosens a backtest silently:** the report counts the bars with a recorded spread,
  warns, labels the spread-sensitivity row *not measurable*, and `--assumed-spread-points X` supplies an
  explicit, reported assumption that behaves exactly like data that recorded X. The settlement model is
  unchanged.
- **Provenance and reproducibility:** every report records the software, Python, NumPy and SciPy versions, the
  data file's name, size and SHA-256, the evaluated window and a hash of its candles, the settings that matter
  and their hash, the configuration hash and a result fingerprint (report schema 2). The same inputs and seed
  give the same fingerprint in separate processes (tested, and measured on a five-instrument batch).
- **Live-window parity check:** `--parity-checks` decides sampled bars from the whole history (as the backtest
  does) and from the last 2,000 candles only (as the application does) and reports the differences that would
  have changed a published signal.
- **`--check-data`:** reads and describes the files (period as written, gaps, price step, spread coverage, file
  hash) without running anything.
- **The CSV loader streams** into typed arrays: about 50 to 100 bytes per row instead of 800 to 1,000 (four
  years of M1 are read with about 70 MB), reads UTF-16 files with a byte-order mark and one date parse per row.
- **`docs/REAL_DATA_BACKTEST.md`:** the owner's step-by-step guide for a backtest on real data (installation,
  getting M1 exports, checking them, deciding the assumptions beforehand, running, reading the reports,
  what each verdict does and does not allow, a record sheet). `--symbol` of `--csv` now defaults to EURUSD when
  omitted (unchanged behaviour); it is refused together with `--pair`.

### Changed (supply-chain hygiene)
- The Windows build publishes the text of the built executable's diagnostics report as an annotation, so what the
  executable really prints can be read without the log archive.
- `pip` is pinned (one version in every workflow, enforced by a test); a weekly `pip-audit` of both lock files runs
  even when nobody pushes (`.github/workflows/dependency-audit.yml`, read-only); Dependabot proposes updates of the
  commit-pinned GitHub Actions (Python dependencies stay with `scripts/lock_dependencies.py`); `SECURITY.md` states
  the scope of the software and how to report a vulnerability.

### Known limitations
- **Never run against a real MetaTrader 5 terminal.** All MT5 behaviour was developed against test doubles;
  `tests/mt5_live` holds read-only checks for you to run on Windows (see docs/MT5_INTEGRATION.md).
- **No real-market backtest has been run**, because no market data was available during development. The
  strategies' rules have not been shown to have any edge. Results, when you produce them, are a proxy for
  MT5 candle prices and not any trading platform's settlement.
- **The MetaTrader5 package very probably holds the Python GIL during its calls** (its compiled core imports
  no GIL-release function), so a long call (terminal start, reconnect, first history download) can stall the
  window. Not yet measured on a real machine (`--diagnose` and the Diagnostics export now measure it); see
  docs/AUDIT_2026-12-08.md, finding F1.
- The Signal Quality Score is a ranking aid, not a probability of winning.
- The executable is not code-signed, so Windows SmartScreen may warn.
- Developed and tested locally on Python 3.11; CI verifies Python 3.12 on Ubuntu and Windows. Python 3.13
  is untested.
