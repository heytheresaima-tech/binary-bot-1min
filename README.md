# Binary Bot 1 Min

AI-assisted **quantitative analysis of one-minute (M1) forex candles** for **manual** trading assistance.
For each of EURUSD, GBPUSD, USDJPY, USDCHF and AUDUSD it reads MetaTrader 5 market data once per closed
candle and shows **CALL**, **PUT** or **NO SIGNAL** for a **1-minute expiry**, together with the evidence
behind the decision.

> **Not a trading robot, and not a promise of profit.** Binary Bot 1 Min never places an order, never
> connects to a broker's trading interface, never logs in to or automates any trading platform, and has no
> stake or martingale automation. You decide, manually. NO SIGNAL is a normal, frequent result. The
> "Signal Quality Score" is **not** a win probability. Trading carries a high risk of loss; nothing here is
> financial advice.

**Status: release candidate (0.1.0), not yet verified in the field.**
It has **never been run against a real MetaTrader 5 terminal** and **no real-market backtest has been run**.
What is verified, and what is not, is stated plainly in [docs/PROJECT_STATUS.md](docs/PROJECT_STATUS.md).

## What you get

* **Market data from MetaTrader 5:** automatic terminal discovery (no duplicate launches), a connection
  state machine with bounded backoff, broker symbol mapping (`EURUSD.a`, `EURUSDm`, ...), closed M1 candles,
  bid/ask, and a *measured* server-time offset. MT5 candle timestamps are authoritative.
* **Five independent strategy modules** (structure and liquidity, trend continuation, volatility and
  momentum, advanced price action, statistical mean reversion with a trend veto), an explainable regime
  classifier and **ten validation layers** with objective conflict resolution. See
  [docs/STRATEGIES.md](docs/STRATEGIES.md) and [docs/SIGNAL_ENGINE.md](docs/SIGNAL_ENGINE.md).
* **No look-ahead anywhere:** only closed candles, confirmed swings and completed M5/M15 bars are used, and
  tests check that features never change when later data is removed.
* **A premium dark desktop application** (PySide6): dashboard with five instrument cards and a signal feed,
  live analysis, searchable history with CSV export, analytics, diagnostics, settings; high-DPI aware and
  resizable.
* **A backtester** with explicit proxy-settlement assumptions, out-of-sample partitions, walk-forward
  evaluation, confidence intervals and overfitting controls ([docs/BACKTESTING.md](docs/BACKTESTING.md)).
* **Isolation and honesty:** each instrument is monitored independently; a failing instrument or strategy
  never stops the others; a data-integrity failure disables publishing; late signals are rejected; outcomes
  are always labelled *proxy*.

## Install and first start (Windows 10/11, 64-bit)

> **No release has been published yet.** The owner is holding the first pre-release (`v0.1.0-rc.1`) until the
> live-terminal checks and a real-data backtest have been run. Steps 2 and 3 below describe the download
> that will exist then; until it does, build the application yourself
> (see [docs/BUILD_AND_RELEASE.md](docs/BUILD_AND_RELEASE.md)) or run it from source (see *Development*). Each Windows build is also uploaded as a CI artifact (a zip
> with its checksum and the self-check report), but only a published release is a download for users.

1. Install the **MetaTrader 5** terminal from your broker (or MetaQuotes) and log in to a demo or live
   account once. The application does not bundle MT5 and never asks for your password: it uses the
   terminal's own saved login.
2. Download `BinaryBot1Min-<version>-win64.zip` and its `.sha256` file from the
   [Releases](https://github.com/heytheresaima-tech/binary-bot-1min/releases) page and check the checksum (`certutil -hashfile <zip> SHA256`).
3. Unzip anywhere (for example `C:\Apps\BinaryBot1Min`) and run `BinaryBot1Min.exe`. The executable is not
   code-signed yet, so Windows SmartScreen may warn.
4. The application finds and reuses a running terminal, or starts one if none is running. If the terminal is
   installed in an unusual place, set its path under **Settings -> MetaTrader 5**.
5. Wait for the header to show **MT5 connected** and **Clock verified**. Nothing is published before the
   server clock is verified.

Your data lives in `%LOCALAPPDATA%\BinaryBot1Min` (`config.json`, `binary_bot.sqlite3`, `logs`, `reports`). More
in [docs/MT5_INTEGRATION.md](docs/MT5_INTEGRATION.md) and [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

**If something does not work, or before you rely on it:** open *Diagnostics* and press *Export diagnostics
report...* (or run `BinaryBot1Min.exe --diagnose`). The report states what the terminal, the clock and the
candles looked like, how fast the program reacted and whether the window ever froze, and it is safe to share:
it holds no login, password or account data. The step-by-step checklist for trying the program on your own
Windows PC and terminal is [docs/WINDOWS_VALIDATION.md](docs/WINDOWS_VALIDATION.md); nobody has run it on a
real terminal yet.

## Reading the screen

Each card shows the pair, the broker symbol, bid/ask and spread, the **regime**, the **data state** and the
latest verdict: **CALL** or **PUT** with its quality score and a countdown to the end of the one-minute
candle, or **NO SIGNAL** with the reason. Double-click a feed row to open its full evidence (which
strategies agreed, which layers passed, the timestamps and measured delays). A settled signal shows
**WIN / LOSS / TIE (proxy)**: the result of an explicit model on MT5 candle prices, **not** a broker result.

## Backtesting on your own data

```
binary-bot-backtest --csv EURUSD_M1.csv --symbol EURUSD --surrogates 20 --out reports --store     # one instrument
binary-bot-backtest --pair EURUSD=eurusd.csv --pair GBPUSD=gbpusd.csv ... --out reports            # up to five
binary-bot-backtest --pair EURUSD=eurusd.csv --check-data                                          # only describe the file
```

The command prints a verdict (INSUFFICIENT SAMPLE, BELOW BREAK-EVEN, NO DETECTABLE EDGE or CANDIDATE EDGE)
with its confidence intervals and warnings; a batch also writes one table of all instruments, **corrected for
having looked at several**. Every report records the software, settings and a hash of the data it came from.
Read [docs/BACKTESTING.md](docs/BACKTESTING.md) first: the settlement model is a proxy and a good-looking
number is a hypothesis, not a result. The step-by-step guide for running it on your own market data is
[docs/REAL_DATA_BACKTEST.md](docs/REAL_DATA_BACKTEST.md); no real-data run has been done yet.

## Development

Python 3.12+ is the target (see [ADR 0001](docs/adr/0001-python-version-and-verification.md)).

```
python -m pip install --require-hashes -r requirements/lock-windows-py312.txt   # or lock-linux-py312.txt
python -m pip install --no-deps -e .
python -m pytest -q --cov            # tests (the GUI tests run headless)
ruff check . && ruff format --check . && mypy
python -m binary_bot.main            # run the application
python -m binary_bot.main --self-check
python -m binary_bot.main --diagnose     # attach-only report (needs a running terminal)
```

| Path | Content |
|---|---|
| `src/binary_bot/` | the application: `core`, `configuration`, `market`, `strategies`, `signal_engine`, `backtesting`, `infrastructure`, `diagnostics`, `services`, `gui`, `application`, `main.py` |
| `tests/` | unit, strategy, signal-engine, backtesting, integration, service, GUI and opt-in live-terminal tests; `fixtures/` holds test-only doubles |
| `packaging/`, `scripts/` | the PyInstaller spec, helper scripts (dependency locking, secret scan, icon, license inventory, release packaging) |
| `docs/` | architecture, strategies, signal engine, MT5 integration, backtesting, testing, build and release, troubleshooting, the Windows validation checklist, the audit, ADRs, roadmap, project status |
| `.github/workflows/` | CI, Windows build, release |

Documentation: [Architecture](docs/ARCHITECTURE.md) · [Strategies](docs/STRATEGIES.md) ·
[Signal engine](docs/SIGNAL_ENGINE.md) · [MT5 integration](docs/MT5_INTEGRATION.md) ·
[Backtesting](docs/BACKTESTING.md) · [Real-data backtest guide](docs/REAL_DATA_BACKTEST.md) · [Testing](docs/TESTING.md) ·
[Build and release](docs/BUILD_AND_RELEASE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) ·
[Windows validation checklist](docs/WINDOWS_VALIDATION.md) · [Audit](docs/AUDIT_2026-12-08.md) · [Decisions](docs/adr/README.md) · [Roadmap](docs/ROADMAP.md) · [Project status](docs/PROJECT_STATUS.md) ·
[Changelog](CHANGELOG.md) · [Security policy](SECURITY.md) · [License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)

## License

Binary Bot 1 Min is licensed under the [Apache License 2.0](LICENSE); the attribution is in
[NOTICE](NOTICE). The software is provided "as is", without warranty of any kind, and it is a
decision-support tool, not financial advice. Third-party components keep their own licenses
([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)).
MetaTrader is a trademark of MetaQuotes Ltd.; this project is independent of it, of any broker and of any
trading platform.
