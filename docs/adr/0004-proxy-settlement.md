# 0004 - Outcomes are a labelled proxy; no claims about any trading platform

## Context
The rule by which a trading platform settles a one-minute option (price feed, entry latency, spread
handling, ties, payout) is not public and may differ from MT5 candle prices. No independently collected
platform data exists in this project.

## Decision
* Live outcome tracking and every backtest use one explicit model, `proxy-mt5-bid-v1`: entry = open of the
  target candle, expiry = its close, CALL wins on expiry > entry, PUT on expiry < entry, a net move inside a
  configurable band is a tie (refunded or lost). Costs (spread, slippage), the tie rule and the payout are
  settings and are stored with every report.
* Every figure shows the word "proxy". Win rates are shown with a confidence interval and a verdict that
  names small samples explicitly (INSUFFICIENT SAMPLE below 300 decided signals).
* A "Quotex compatibility" or similar claim is not made. It would need an independently collected
  comparison data set, which does not exist.
* Live ("forward") and backtest ("historical") results are kept apart in storage and in the UI.

## Consequences
* A result can never be read as a statement about what a broker would have paid.
* The break-even rate printed next to results (55.6 % at payout 0.80) is an assumption, not a fact.
