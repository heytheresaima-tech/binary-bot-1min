# Backtesting

`binary-bot-backtest` replays the **same signal engine** that runs live over historical M1 candles and
scores each signal with an explicit proxy settlement rule. It answers "what would these rules have done on
this data under these assumptions?" - never "will this make money?".

> No real-market backtest has been run for this repository, because no market data was available in the
> authoring environment. Every number produced so far comes from synthetic series used to test the
> machinery. Run your own data before drawing any conclusion.

## Running one

```
binary-bot-backtest --csv EURUSD_M1.csv --symbol EURUSD --label "2025 export" \
                    --payout 0.8 --spread-mode bar_spread --slippage-points 0.5 \
                    --surrogates 20 --out reports/ --store
```

* `--csv`: an M1 candle file. Auto-detected layouts: a header with `time|datetime|date`, `open`, `high`,
  `low`, `close` and optionally `tick_volume|volume` and `spread` (comma, semicolon or tab separated,
  MetaTrader export headers such as `<DATE> <TIME> <OPEN>` included), or header-less HistData style
  `20240102 000000;o;h;l;c;volume`. Timestamps are taken as given; no zone conversion is applied because
  candle identity only needs consistency.
* `--max-bars N` evaluates only the most recent N bars; `--surrogates N` adds N structure-destroyed control
  runs (slow); `--seed` makes the controls reproducible; `--config` reads `BacktestConfig` fields from JSON.
* `--store` also writes the report into the application database, where Analytics -> *Stored backtests*
  shows it. `--out` writes a JSON and a Markdown report. The report is printed (only the verdict line with
  `--quiet`).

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
| CANDIDATE EDGE | clears the interval, the test and the sample-size checks - a hypothesis for independent forward testing, not a profit claim; the walk-forward result can veto it |

Small samples are never presented as conclusive.

## Live results are separate

Signals published by the running application are settled by the same model as they happen and shown under
Analytics -> *Live results (forward, proxy)*. They are never mixed with stored backtests.

## Quotex (or any platform) compatibility

No compatibility claim is made. A comparison would need an independently collected data set of platform
results next to the matching MT5 candles; none exists here. If you collect one, the `settlement` settings are
the place to express what you observe (spread handling via `--spread-mode` / `--fixed-spread-points`, a worse
entry price via `--slippage-points`, the tie rule via `--tie-rule`).
