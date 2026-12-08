# Roadmap

Honest list of what is not done and what would come next. Nothing here is promised for a date.

## Before this can be called a verified product

1. **Run the live-terminal checks on a real MetaTrader 5 terminal** (`pytest tests/mt5_live
   --run-mt5-live`) and fix whatever they show: bar and tick time semantics, the measured server offset
   (including across a daylight-saving change), symbol mapping, history depth, terminal restart behaviour.
2. **Run real-data backtests** (`binary-bot-backtest --pair EURUSD=... --pair GBPUSD=...`, the procedure is
   [REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md)) over a year or more of M1 data for the five pairs, and read
   the verdicts honestly - including NO DETECTABLE EDGE and BELOW BREAK-EVEN, which are plausible outcomes. The
   first real data will also show whether the application's live window decides like the backtest (the parity
   check in every report).
3. **Forward-test live** for a meaningful number of decided signals (hundreds, not dozens) and compare the
   live proxy results with the backtest.

(The license question is settled: Apache-2.0, see [ADR 0010](adr/0010-apache-license.md).)

## Product work

* Code-sign the executable and the installer (removes the SmartScreen warning); an installer (MSIX or
  Inno Setup) next to the zip.
* A price chart with the signal marked (the dependency was removed because nothing used it).
* A "collect platform results" import that lets a user record real settlement results next to the matching
  candles; only with independently collected data could a compatibility statement ever be evaluated.
* Sound or tray notification for a new signal (off by default).
* Calibration of the Signal Quality Score against independent outcomes, only if it ever shows to be
  reliable, in which case a new ADR would supersede [ADR 0005](adr/0005-score-is-not-a-probability.md).
* Optional additional instruments beyond the five.

## Engineering work

* Python 3.13 support check and a nightly CI job against the newest dependency versions.
* Run the mutation-style checks automatically (a small mutation job on the engine and strategies).
* Issue and pull-request templates and a contribution guide.

## Out of scope (by decision)

Automatic trading, order placement, broker or platform integration, logging in to or scraping a trading
platform, browser automation, martingale or stake automation ([ADR 0009](adr/0009-manual-assistance-only.md)).
