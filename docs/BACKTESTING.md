# Backtesting

`binary-bot-backtest` replays the **same signal engine** that runs live over historical M1 candles and
scores each signal with an explicit proxy settlement rule. It answers "what would these rules have done on
this data under these assumptions?" - never "will this make money?".

> No real-market backtest has been run for this repository, because no market data was available in the
> authoring environment. Every number produced so far comes from synthetic series used to test the
> machinery. Run your own data before drawing any conclusion. The step-by-step guide for doing that on your
> own PC, with your own M1 exports, is [REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md).

## Running one

```
binary-bot-backtest --csv EURUSD_M1.csv --symbol EURUSD --label "2025 export" \
                    --payout 0.8 --spread-mode bar_spread --slippage-points 0.5 \
                    --surrogates 20 --out reports/ --store
```

* `--csv`: an M1 candle file of **one** instrument. Auto-detected layouts: a header with `time|datetime|date`,
  `open`, `high`, `low`, `close` and optionally `tick_volume|volume` and `spread` (comma, semicolon or tab
  separated, MetaTrader export headers such as `<DATE> <TIME> <OPEN>` included), or header-less HistData
  style `20240102 000000;o;h;l;c;volume`. UTF-8 files (with or without a byte-order mark) and UTF-16 files
  with a byte-order mark are read. Timestamps are taken as given; no zone conversion is applied because
  candle identity only needs consistency. Several instruments at once: see the next section.
* `--max-bars N` evaluates only the most recent N bars; `--surrogates N` adds N structure-destroyed control
  runs (slow); `--seed` makes the controls reproducible; `--config` reads `BacktestConfig` fields from JSON.
* `--assumed-spread-points`, `--family-size` and `--parity-checks` are explained below
  ([spread](#spread-and-the-live-filter), [multiple comparisons](#looking-at-several-things-multiple-comparisons),
  [parity](#does-the-live-application-decide-like-the-backtest)).
* `--store` also writes the report into the application database, where Analytics -> *Stored backtests*
  shows it. `--out` writes a JSON and a Markdown report. The report is printed (only the verdict line with
  `--quiet`).

## Five instruments in one command

```
binary-bot-backtest --pair EURUSD=eurusd_m1.csv --pair GBPUSD=gbpusd_m1.csv --pair USDJPY=usdjpy_m1.csv \
                    --pair USDCHF=usdchf_m1.csv --pair AUDUSD=audusd_m1.csv --out reports
```

Each `--pair SYMBOL=FILE` is one instrument with **its own** data set (one file per instrument; nothing is
mixed). The symbols are the five supported instruments and each may appear once. The instruments run one
after the other, each in isolation: a file that cannot be read or has too few bars is reported and the others
still run (exit code 2 at the end; 0 when all ran). The command writes, into `--out` (default: the
`reports` folder of the data directory):

* `backtest_<SYMBOL>_<stamp>.json` and `.md` for every instrument that ran: the full evidence;
* `backtest_batch_<stamp>.json` and `.md`: one table with every instrument next to the others (bars, signals,
  out-of-sample decisions, win rate, interval, raw p-value, corrected p-value, walk-forward, parity,
  verdict), the instruments that failed with the reason, a pooled out-of-sample line (indicative only, no
  verdict: the instruments share the US dollar, so their signals are correlated), the data file hashes
  and a **batch fingerprint**. All files of one run share one time stamp.

`--check-data` reads and describes the files without running anything (see below), `--quiet` prints one line per
instrument and the headline. The options of the single-instrument command apply to every instrument alike.

## Checking the data first

```
binary-bot-backtest --pair EURUSD=eurusd_m1.csv --pair GBPUSD=gbpusd_m1.csv --check-data
```

prints, per file: how many bars were kept and what was removed (invalid rows, duplicates, rows re-sorted into
time order), the first and last timestamp *as written in the file* (read as UTC, so you can compare them with
what you exported), the span and the gaps over three minutes (a weekend closure shows up as one gap of roughly 2,800 to 2,900 minutes), the
price step, **on how many bars a spread is recorded**, any warning, and the SHA-256 and size of the file. It
runs in seconds and writes nothing; use it on every file before a long run. Exit code 2 if a file cannot be read.

## Data: what is read, and what is assumed

* **Streaming.** The file is read row by row into typed arrays: about 60 bytes per row (a five-year M1 file
  of 1.9 million rows needs about 120 MB to be read), not the roughly 800 bytes per row the previous
  list-based reader needed (audit finding F6; measured 810 to 1,020 bytes per row before, 50 to 100 after).
  The *backtest itself* needs far more per bar (features for three timeframes: about 2 to 3 KB per bar;
  measured peaks, 2-vCPU Linux, Python 3.11: 100,000 bars 336 MB and 54 s, 200,000 bars 489 MB and 115 s,
  500,000 bars about 1 GB). A year of M1 data (about 370,000 bars) therefore needs roughly 0.8 GB and about
  3.5 minutes per instrument on a machine like that. Use `--max-bars` to evaluate only the most recent N bars of
  a longer file.
* **Unreadable cells.** A row whose time or price cannot be read is skipped and counted. A row whose
  *volume or spread* cell is empty or unreadable keeps its prices; that cell becomes 0 and the number of such
  rows is reported (audit finding F19: such a row used to make the whole file fail with an unrelated error).
* **Time.** Timestamps are not converted. Candle identity only needs the axis to be consistent. Hour-of-day
  segments are in *the file's* clock, which for an MT5 export is the broker's server time (see
  [MT5_INTEGRATION.md](MT5_INTEGRATION.md)). The last bar of a file exported while the market was open can be
  a candle that was still forming; the settlement of the very last signal would then use an incomplete bar.
  Export when the market is closed, or drop the last row.
* **Gaps.** Layer 1 treats gaps and jumps in the data exactly as it does live, so signals around a weekend
  reopening are suppressed in the backtest too. A signal whose target candle is missing is *unresolved*
  (counted, excluded from the win rate).

## Spread and the live filter

The live engine rejects a candidate when the spread is large against the recent range (the volatility layer,
`max_spread_to_atr`). A spread of 0 means *unknown* to that layer, which then lets the candidate pass. A data
file **without a spread** (a column of zeros, or no column) therefore describes a **looser filter than the
application applies live**: on the same 60,000 synthetic candles, the filter rejected 5,014 of 6,475 candidates
when the spread column held 5 to 30 points and 560 when it was zeroed (audit finding F5). Nothing about the
settlement model changes silently. Instead:

* the report states it: a `SPREAD:` warning, a line "spread recorded on N of M bars" in the data section, and the
  sensitivity row "bar spread charged against the trader" is labelled *not measurable* instead of repeating
  the first row;
* **a CANDIDATE EDGE verdict is withdrawn** (it becomes NO DETECTABLE EDGE with the reason) when the
  spread filter could not be applied, because the result would not describe the application;
* `--assumed-spread-points X` is the explicit alternative: bars without a recorded spread are given X points
  (a typical spread of your broker for the pair), for the spread filter and for any spread charged at
  settlement. The assumption is written into the assumptions, the warnings and the configuration; recorded
  spreads are never overwritten. With X given, the result is exactly what data that recorded X would give.

More than 5 % of bars without a spread counts as "no usable spread" (`SPREAD_COVERAGE_OK`).

## Looking at several things: multiple comparisons

Five instruments are five looks. With no edge anywhere, the chance that at least one of five instruments
reaches p < 0.05 by luck is 1 - 0.95^5 = **22.6 %**. `--family-size N` declares how many hypotheses you test in
all; a CANDIDATE EDGE then needs **p < 0.05 / N** (Bonferroni, deliberately the simple conservative rule).
`--pair` sets it to the number of instruments automatically (it can be raised but not lowered). If you run
each instrument in a separate command, or try several settings (a payout, a tie rule, a spread assumption,
thresholds), count them yourself and pass the total: **the family is everything you looked at, not what one
command contained.** The raw and the corrected p-value are both in the table (p and p x N); the corrected
threshold and the reason are in the verdict text and the assumptions. The walk-forward veto and the spread rule
apply as well, and the verdict lists every reason it was withdrawn.

## Provenance and reproducibility

Every report records what it was computed from (audit finding F4): software, Python, NumPy and SciPy versions;
the data file's name, size and SHA-256 (what `certutil -hashfile <file> SHA256` prints on Windows); the number
and period of the bars actually evaluated and a SHA-256 over those candles; the settings that matter (features,
regime, strategies, filters, settlement, and the live window) with their hash; the configuration hash; and a
**result fingerprint**, the SHA-256 of every number in the report except the time of generation. Only hashes
and the file *name* are recorded: no folder, user name or machine name. The same data, settings, configuration
and seed give the same fingerprint (numbers are compared to nine significant digits), also in a separate
process with a different `PYTHONHASHSEED`: this is tested, and was checked by running one five-instrument batch
twice (the batch fingerprint and the five result fingerprints were identical). A different fingerprint means
something differs; the provenance block shows what. A different fingerprint on another PC with the same inputs
can come from different library versions (they are recorded) and is worth a look, not an alarm. The label does
not count: renaming a run does not change its fingerprint.

## Does the live application decide like the backtest?

The backtest computes every feature once over the whole history; the application recomputes them at every
minute on the last `market.history_bars` (2,000) candles. Smoothed indicators converge only after a warm-up,
percentile windows are cut at the window start, and the data-quality layer sees a shorter history. The
**parity check** (audit finding F10) takes `--parity-checks` bars with a signal (default 50, spread evenly
through the data) and as many other bars (random, seeded), decides each twice (from the whole history and
from the last 2,000 candles only) and counts the differences. A difference counts as **material** only if the
signal that exists in one path would have been published at the configured thresholds; a material difference
puts a `LIVE-WINDOW PARITY` warning in the report. On synthetic series it found no difference (3,600 sampled
bars in the audit, and the tests); **whether real data behaves the same is exactly what this check is for.** It
needs more than 2,000 bars and says "not measured" otherwise; `--parity-checks 0` switches it off.

## No look-ahead

For every decision bar *i* the simulator gives the engine exactly what the live application would know when
candle *i* has just closed: closed M1 bars and **completed** M5/M15 bars (`MarketFeatures.view_at(i)`). Only
afterwards does it look at candle *i + 1* to settle the outcome. Layer 1 (gaps, jumps) is evaluated from the
same causal information, so bad data suppresses signals in the backtest as it does live.

**Causality spot-check:** at `causality_checks` (default 25) sampled bars the decision is recomputed from
data truncated at that bar and must be identical to the one made with the full history. A difference puts
"CAUSALITY SPOT-CHECK FAILED ... Do not trust this run" into the report. It is a spot check, not a proof;
the strategy tests also compare features on truncated history exhaustively.

## Settlement assumptions (a proxy)

Model `proxy-mt5-bid-v1`: entry = open of the target candle (optionally adversely adjusted by slippage and
spread), expiry = its close, CALL wins on expiry > entry, PUT on expiry < entry, a net move inside
`tie_tolerance_points` is a tie that is refunded or lost (`tie_rule`). The payout (`payout_ratio`, default
0.80) is an assumption used only for break-even (55.6 %) and expectancy. MT5 candles are broker bid prices;
a trading platform has its own feed, latency and tie rules, so the result is a proxy and says nothing about
any platform's real settlement ([ADR 0004](adr/0004-proxy-settlement.md)).

Assumptions that cannot be reproduced offline are reported with the result: the server clock is treated as
verified with zero offset (the timing gate is a live-only protection), the decision latency is a configured
constant, and the next minute is assumed to open on time.

**What `--latency-ms` does and does not do.** It is the simulated delay between the target candle opening and
the engine's decision, and it only decides whether the publication gate (`max_publication_latency_ms`, default
3000 ms) would have rejected the signal as late: with 0 ms and with 2500 ms the signals, entries and outcomes are
identical, and above 3000 ms no signal survives. It does **not** move the entry price (M1 candles contain no
intra-minute path, so the price a person gets some seconds after the open cannot be reconstructed). To model a
worse entry, use `--slippage-points`. This is pinned by a test
(`test_simulated_latency_only_feeds_the_lateness_gate_and_never_moves_the_entry_price`).

## Splits, selection and diagnostics

* **Partitions:** train, validation and out-of-sample (default 50 % / 25 % / the rest) with an embargo of 60
  bars between them.
* **Selection discipline:** the engine has no fitted parameters; the only tunable knob is the publication
  threshold on the quality score, chosen by a maximin rule from train and validation trades only. The
  out-of-sample partition is evaluated once, and the threshold sweep table deliberately has no
  out-of-sample column.
* **Walk-forward:** rolling 40 000-bar training windows with 10 000-bar test windows.
* **Segmentation:** by regime and by strategy; hypotheses are generated on development data, corrected for
  multiple testing (Holm) and only then compared with out-of-sample data.
* **Uncertainty:** every rate has a Wilson interval, a block-bootstrap interval (adjacent minutes are not
  independent) and an exact one-sided binomial test against the break-even rate.
* **Overfitting diagnostics:** the surrogate control reruns the pipeline on block-resampled price paths that
  keep bar shapes and volatility clustering but scramble longer structure. If the real series does no better
  than the surrogates there is no evidence of an edge from multi-bar structure. (Average drift is preserved
  by the resampling, so a signal that only rides a drift will not look special.)

## Verdicts

| Verdict | Meaning |
|---|---|
| NO SIGNALS | the engine produced no signal on this data |
| INSUFFICIENT SAMPLE | fewer than 300 decided signals; nothing can be concluded |
| BELOW BREAK-EVEN | the win rate is below the break-even rate implied by the payout |
| NO DETECTABLE EDGE | above break-even in the sample, but not distinguishable from chance |
| CANDIDATE EDGE | clears the interval, the test and the sample-size checks - a hypothesis for independent forward testing, not a profit claim. It is withdrawn (NO DETECTABLE EDGE, with every reason listed) when the pooled walk-forward result does not confirm it, when it fails the correction for the number of hypotheses (`--family-size`), or when the data had no usable spread |

Small samples are never presented as conclusive.

## Live results are separate

Signals published by the running application are settled by the same model as they happen and shown under
Analytics -> *Live results (forward, proxy)*. They are never mixed with stored backtests.

## Quotex (or any platform) compatibility

No compatibility claim is made. A comparison would need an independently collected data set of platform
results next to the matching MT5 candles; none exists here. If you collect one, the `settlement` settings are
the place to express what you observe (spread handling via `--spread-mode` / `--fixed-spread-points`, a worse
entry price via `--slippage-points`, the tie rule via `--tie-rule`).
