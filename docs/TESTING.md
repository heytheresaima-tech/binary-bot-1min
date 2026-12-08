# Testing

```
pip install --require-hashes -r requirements/lock-windows-py312.txt     # or lock-linux-py312.txt
pip install --no-deps -e .
python -m pytest -q --cov                      # everything except the opt-in live-terminal checks
python -m coverage report --fail-under=80      # the gate CI applies
ruff check . && ruff format --check . && mypy  # lint, format, strict types (src/binary_bot)
python scripts/check_no_secrets.py             # tracked files must not contain credentials
```

The GUI tests run headless (`QT_QPA_PLATFORM=offscreen`, set by `tests/conftest.py`); on Linux the Qt
runtime libraries `libegl1 libgl1 libxkbcommon0 libdbus-1-3 libfontconfig1 libglib2.0-0` must be installed.
`pytest -m "not slow"` skips the eleven long-running tests (a real-clock end-to-end run takes about 45 s).

## What is tested

On 2026-12-08 there were 1400 tests (1382 run by default, 18 opt-in; `pytest --collect-only -q` gives the current
numbers):

| Area | Tests | What they cover |
|---|---|---|
| `tests/unit` | 520 | settings and validation, event bus, clocks and the server-offset estimator, candles, indicators and features (including causality), symbols, data quality, MT5 gateway, connection state machine, discovery logic, logging and redaction, the secret scanner, the package dependency rule, the license inventory, the documentation links, the GitHub Actions workflows (structure, SHA pinning, least privilege, the release gate and the shell logic of its steps), the release packaging script, the license files, the MT5-binary inspection tool, `python -m binary_bot`, redaction of personal data, the checks that judge real-terminal data (and a rehearsal of the live suite against a simulated terminal with injected faults), the diagnostics report (every derived figure, redaction, strict JSON, the text and JSON files) and the stall monitor, the bundle verifier, and the read-only / opt-in guards |
| `tests/strategies` | 66 | each strategy on constructed scenarios in which the setup does and does not occur, the regime classifier, and properties that must hold for every strategy (determinism, causality, no exceptions on bad input) |
| `tests/signal_engine` | 58 | every validation layer, scoring, conflict resolution, deduplication, late-signal rejection |
| `tests/backtesting` | 310 | proxy settlement, simulator, metrics and intervals, partitions, walk-forward, surrogates; the streaming CSV loader (every layout, UTF-8 and UTF-16, memory, unreadable cells); spread handling and the withdrawal of a candidate; the live-window parity check (sampling, classification, windowing arithmetic); provenance and result fingerprints; the batch summary and the multiple-comparison correction; the command line for one instrument, a batch (isolation, exit codes, file names) and `--check-data` |
| `tests/integration` | 18 | SQLite: migrations, uniqueness, retention, repositories, concurrent access |
| `tests/services` | 137 | the per-instrument monitor, scheduler, worker pool, runtime (reconnects, isolation, health, shutdown, thread bounds, the diagnostics inputs) against a scripted MetaTrader 5 double, `--diagnose` runs (healthy, missing terminal, interruption, attach-only, user data untouched, no personal data in the files), plus one real-clock end-to-end test |
| `tests/gui` | 273 | every page and widget driven the way a user does (clicks, typing, keyboard shortcuts, resizing), the event bridge, start-up and shutdown through `main.bootstrap`, the headless self-check, the diagnostics export (dialog, cancel, write errors, a worker thread), theme contrast |
| `tests/mt5_live` | 18 | read-only checks for a real terminal (attach only; five pairs, history, time convention, tick freshness, synchronisation, boundary timing, terminal reuse, the whole engine for two boundaries); skipped unless `--run-mt5-live`, never run in CI; see [MT5_INTEGRATION.md](MT5_INTEGRATION.md) |

## How the tests are built

* **No fake data in the product.** Test doubles (`tests/fixtures`) never reach the production pipeline.
  `FakeMt5Api`, `ScriptedFeed` and the synthetic series exist only there and are named as doubles. The
  engine is never fed random signals: with no valid setup it returns NO SIGNAL, and tests assert that.
* **Causality is tested, not assumed.** Features and decisions are recomputed on history truncated at
  each bar and must not change. During development this caught a deliberately injected non-causal z-score.
* **Strategies and layers were mutation-checked by hand.** For the signal engine, the instrument monitor,
  several GUI modules, the diagnostics report, the stall monitor, the gateway statistics, the `--diagnose`
  run and the backtest tooling (loader, spread handling, parity, provenance, batch summary, command line), a
  series of small deliberate defects was introduced (flipped comparisons, removed guards, dropped rounding) and
  the suite had to fail each time; surviving mutants led to new tests (or, for a handful of equivalent
  mutants, to a recorded reason). This was done manually and is not repeated in CI. One lesson: run mutants
  with bytecode caching off. A mutant of the same size restored within the same second can otherwise be run from
  a stale `.pyc` compiled from the previous mutant, which makes a result untrustworthy in either direction.
* **The GUI is interaction-tested.** Widgets are exercised through their public behaviour and Qt's
  event system. These tests found and fixed real defects (a grid that never reflowed narrower, a card
  chip stuck on NO SIGNAL after a published signal, a history filter that crashed, a page that swallowed
  database errors, a banner colour that did not follow its state, text contrast below WCAG AA).
  Screenshots were looked at while building, but no test claims correctness from a screenshot.
* **Qt object lifetime.** GUI tests pause Python's cyclic garbage collector and delete the widgets they
  leave behind on the GUI thread. A parentless widget that is collected on a worker thread crashes Qt (this
  was reproduced with a minimal script; it may explain one timeout seen early on, which has not recurred).
* **Threads.** The services tests fail if any engine thread (`bb-mt5`, `bb-scheduler`, `bb-health`,
  `bb-analysis-N`, `bb-stall`) outlives its test.
* **The live-terminal suite is rehearsed, not just written.** Its judging rules are pure functions
  (`binary_bot.diagnostics.checks`) tested with good and bad data; the observation code runs instantly
  against a clock-driven double of the `MetaTrader5` module with injectable faults
  (`tests/unit/test_live_observations.py`), and the whole suite was run in real time against that double with a
  healthy and seven faulty markets. This found a real defect in the product (a stale first tick could
  "verify" a wrong server offset, audit finding F17).
* **Read-only is enforced mechanically.** `test_mt5_readonly_guard.py` allow-lists the MetaTrader5 functions
  the application may call and forbids every trading and account function in the code;
  `test_live_tests_stay_out_of_ci.py` proves no workflow can start the live tests.
* **GitHub Actions annotations.** When a test fails on CI, `tests/conftest.py` also writes an annotation
  naming it, so a red build can be diagnosed without the raw log.

## Coverage

CI requires at least 80 % line-and-branch coverage over `src/binary_bot` (GUI and `main.py` included) and
the full local run on 2026-12-08 measured 97.9 % (1381 passed and 19 skipped: the 18 opt-in live-terminal
tests and one Windows-only test). Coverage has limits worth knowing:

* Python code that runs on Qt's own pool threads (the GUI's database loaders) is executed by the tests but
  cannot be traced by the coverage tool, so those few lines show as uncovered.
* `gui/app.py:create_application` is tested in a fresh interpreter (the test session already owns a
  `QApplication`), which the in-process measurement does not see.
* Windows-only code (the registry reader, process discovery) is exercised by CI on Windows but only through
  what a CI machine has; the discovery module is the least covered (about 78 % on Linux).

## What is not tested

* Anything against a **real MetaTrader 5 terminal** (see [MT5_INTEGRATION.md](MT5_INTEGRATION.md)).
* The **frozen executable** on a user's PC. CI builds it and starts it once with `--self-check` on a clean
  Windows runner, which shows that it launches and stops; it says nothing about a terminal, a high-DPI
  laptop screen or antivirus software.
* **Python 3.13+**, and local runs were made on Python 3.11 (CI uses 3.12; see
  [ADR 0001](adr/0001-python-version-and-verification.md)).
* **Profitability.** No test, and no backtest on real data, says anything about whether the signals make
  money.
