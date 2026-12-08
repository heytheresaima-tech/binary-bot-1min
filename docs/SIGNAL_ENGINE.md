# Signal engine

The engine turns the candidates of the five strategies into at most **one** signal per instrument and
candle - or into NO SIGNAL. It never invents a candidate and never forces a signal to fill a minute.
Everything a layer decides is kept with the numbers it was based on, and rejected candidates are stored.

## The ten layers

| Layer | Question | Rejects when (defaults in brackets) |
|---|---|---|
| L1 data integrity | Is the data fit for a decision right now? (instrument level, runs first) | market closed, no or old ticks (`max_tick_age_seconds` 20), too little history (`min_history_bars` 600), invalid or restated candles, a jump (`max_abnormal_jump_atr` 12), a missing just-closed minute, gaps (`max_gap_minutes` 3, `max_missing_fraction` 3 %). A failure here means **no strategy is consulted** |
| L2 market regime | Does the regime suit this setup style? | unstable market (unless `allow_unstable_regime`), compatibility below `min_regime_compatibility` (0.30) |
| L3 structural confirmation | Does structure agree with the direction? | alignment below `min_structural_alignment` (0.35) |
| L4 momentum confirmation | Does momentum agree? | strength below `min_momentum_strength` (0.25) |
| L5 volatility validation | Is volatility suitable and the spread small against it? | ATR percentile outside 10-95, spread above `max_spread_to_atr` (0.30) of ATR |
| L6 candle quality | Is the last candle a clean one? | range outside 0.3-3.5 ATR, opposing wick above 55 % of the range, body below 20 % |
| L7 strategy agreement | How many independent modules agree per direction? | fewer than `min_independent_strategies` (1) |
| L8 conflict resolution | CALL and PUT both survive? | the better group does not lead by `min_conflict_margin` (0.15): **both are rejected** |
| L9 duplicate prevention | Already signalled for this candle? | a signal exists for the symbol and target candle |
| L10 publication gate | Good enough, timely, clock verified? | score below `min_quality_single` (0.62), or `min_quality_multi` (0.55) when several modules agree; excessive PC clock drift, or (with `require_verified_clock`) a server clock that is not VERIFIED or DRIFT_WARNING; more than `max_publication_latency_ms` (3000) between the target candle opening and the decision, or between detecting the new candle and the decision; a decision stamped before the target candle opened (a clock inconsistency) |

L2-L6 are evaluated for every candidate even after one fails, so the diagnostics are complete.
L8 is deliberately objective: no tie-break, no "preferred" strategy. An unresolved conflict is rejected.

## Signal Quality Score - Not Win Probability

`signal_quality_score` is a weighted mean of named components in [0, 1]:

| Component | Weight |
|---|---|
| strategy validation (best raw score of the agreeing modules) | 0.25 |
| structural alignment | 0.15 |
| momentum strength | 0.12 |
| regime compatibility | 0.12 |
| volatility suitability | 0.10 |
| candle quality | 0.10 |
| independent confirmation (agreeing modules against opposing ones) | 0.10 |
| historical reliability | 0.06 - **not available**, left out; the other weights are renormalised |

It is a ranking aid with visible components, not a forecast. It is labelled as such everywhere
([ADR 0005](adr/0005-score-is-not-a-probability.md)).

## The published signal

A `Signal` (`core/models.py`) carries: `signal_id`, `symbol` and `broker_symbol`, `direction`,
`timeframe` (M1) and `expiry_seconds` (60), the separate timestamps (`generated_at_utc`,
`generated_at_local`, `published_at_utc`, `target_candle_open_utc`, the raw MT5 `target_candle_open_server`
and `analysis_candle_open_server`, `data_timestamp`, candidate and validation times), `publication_latency_ms`,
the score with its `score_type` and `quality_components`, `contributing_strategies`, `passed_filters`,
`rejected_filters`, `market_regime`, a plain-language `explanation`, `status`, an `evidence_fingerprint`,
and the clock state it was produced under (`server_offset_seconds`, `clock_status`). All datetimes are
timezone-aware.

* **Identity:** `signal_id = "BB1M-" + sha256(symbol | target candle | direction | M1 | 60 | v1)[:20]` - the
  same decision on the same candle always has the same id.
* **Deduplication:** the database refuses a second signal for the same symbol and target candle
  (`UNIQUE(symbol, target_candle_open_server)`), independently of layer 9.
* **Late signals are rejected**, never published "as if on time". Delays are measured and shown, and no
  exact-millisecond claim is made.

## Outcomes (live, proxy)

When the target candle has closed, the live monitor settles the signal with the proxy model
(`signal_engine/settlement.py`, shared with the backtester): entry = open of the target candle, expiry = its
close, CALL wins on expiry > entry, PUT on expiry < entry, a net move inside the tie band is a tie. Results
are WIN, LOSS, TIE or UNRESOLVED (the candle is missing from history) and are always labelled proxy; see
[ADR 0004](adr/0004-proxy-settlement.md).
