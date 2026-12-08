# 0003 - MT5 times are broker server time; the offset is measured, never assumed

## Context
The documentation of the MetaTrader 5 Python package says times are UTC, but reports from users of the
package say that bar and tick times are the broker's server clock written as epoch seconds (typically
GMT+2/+3 with US daylight saving). The behaviour could not be checked here because no terminal is
available.

## Decision
* A candle is identified by its raw MT5 bar-open timestamp ("server epoch"). That value is never
  converted before being used as an identity or a deduplication key.
* `ServerClock` estimates the server-to-UTC offset from freshly arrived ticks, rounds it to the 15-minute
  grid of real time zones and reports the residual as a skew. States: UNVERIFIED, VERIFIED, DRIFT_WARNING,
  DRIFT_EXCESSIVE. Nothing is hard-coded.
* Publication requires VERIFIED or DRIFT_WARNING. While UNVERIFIED the application analyses and shows
  diagnostics but publishes nothing, and it does not convert candle times to UTC.
* Delays are measured against the PC clock and reported as measured; no exact-millisecond claim is made.

## Consequences
* The very first signals after a start wait until enough fresh ticks have arrived.
* Behaviour on a real terminal (tick `time_msc`, offset during a DST change) is UNVERIFIED until it is
  observed; see MT5_INTEGRATION.md.
