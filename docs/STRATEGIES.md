# Strategies and the regime classifier

Five independent modules look at the **last closed M1 candle** (plus completed M5 and M15 bars) and each
returns either a candidate (direction, setup name, raw score, triggers, invalidation) or a reason why not.
They share one interface (`strategies/base.py`), know nothing of each other and are all consulted every
minute; a strategy that raises is reported as ERROR and never stops the others.

No strategy rule here has been shown to have an edge on real market data. Nothing in this project has been
backtested on real data yet (see [BACKTESTING.md](BACKTESTING.md)); the rules are explicit, parameterised
and tested for correct behaviour, causality and determinism, not for profitability.

## Causality

* Swings are *confirmed* pivots: a pivot is used only `swing_right` bars after it formed.
* Higher-timeframe (M5, M15) features use **completed** bars only, never the bar still forming.
* Percentile ranks, z-scores and regimes are computed from past bars only.
* `tests/strategies` contains a parity test that recomputes every feature on a truncated history and fails
  if the value at time *t* changes when later bars are removed (it caught a deliberately injected
  non-causal z-score during development).

## The five modules

| # | Module | Idea | Needs |
|---|---|---|---|
| 1 | Structure and liquidity | Liquidity sweep (a bar takes out the latest swing and closes back inside with a long rejection wick, so it is faded), break of structure (displacement bar closes beyond the latest swing with the prevailing structure), change of character (the same break against it) | M1 |
| 2 | Trend continuation | Trend read on M5 and not opposed by M15; entry is a pullback-and-resume on M1: retracement of the impulse leg between `min_retrace` and `max_retrace`, price near the 21-EMA, close back in the trend direction beyond the previous bar's extreme | M1, M5, M15 |
| 3 | Volatility and momentum | Fires only in a volatility window (neither dead nor extreme) when short-term volatility is expanding and the last bar is a strong, well-closed impulse with accelerating rate of change. Exhaustion, climax and abnormal bars veto it, as does an opposing M5 trend | M1, M5 |
| 4 | Advanced price action | Four explicit patterns on the last bar: pin bar at a level, engulfing at a level, failed breakout (all reversals) and compression breakout (continuation) | M1 |
| 5 | Statistical mean reversion | A close stretched by at least `z_entry` standard deviations that has started to retreat toward the mean. A hard trend veto (ADX, efficiency ratio, slope, a strong higher-timeframe trend, or a deviation that persists) turns the setup into VETOED, never a signal | M1, M5 |

Every module has an `enabled` switch and its thresholds in `config.json` (`strategies.<module>`); the
defaults are in `configuration/settings.py`. A candidate carries its trigger list and an invalidation
statement, which the signal detail view shows.

## Regime classifier

`strategies/regime.py` assigns, from closed bars only, a trend label (`STRONG_UPTREND`,
`STRONG_DOWNTREND`, `WEAK_TREND`, `SIDEWAYS`, `INDETERMINATE`), a volatility level (`LOW`, `NORMAL`, `HIGH`,
`EXTREME`, `UNKNOWN`) and trend (expanding, contracting, stable), plus an *instability* flag for abnormal
ranges, jumps and dead markets. Every label comes with a score, the numbers it was based on and a list of
human-readable reasons, which the Live analysis page prints. Thresholds are the `regime.*` settings
(for example `strong_adx = 25`, `vol_high_pct = 80`); nothing is learned or fitted.

The regime feeds layer 2 of the engine (a setup style that the regime does not suit is rejected) and the
`regime_compatibility` component of the score.

## Adding or changing a module

Implement `BaseStrategy.evaluate(context) -> Decision`, declare the data it needs (`DataRequirements`),
register it in `strategies/registry.py` and add scenario tests that build a series in which the setup does
and does not occur (`tests/fixtures/scenarios.py`). Keep it causal: the parity test runs over every
registered module.
