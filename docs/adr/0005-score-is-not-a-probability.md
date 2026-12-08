# 0005 - The Signal Quality Score is not a win probability

## Context
The signal engine combines named components (strategy validation, structure, momentum, regime,
volatility, candle quality, independent confirmation, historical reliability) into a number in [0, 1].
Nothing in the project calibrates that number against outcomes independently, so reading it as "70 %
chance to win" would be wrong.

## Decision
* The value is a transparent weighted mean, labelled "Signal Quality Score - Not Win Probability" wherever
  it is shown and stored (`ScoreType.SIGNAL_QUALITY_NOT_WIN_PROBABILITY`).
* The `historical_reliability` component is left out (None) until out-of-sample evidence exists; the other
  weights are renormalised so a missing input neither inflates nor deflates the score.
* Thresholds (0.62 for one strategy, 0.55 when several independent strategies agree) are settings, not
  fitted values.

## Consequences
* Users see a ranking aid with its components, not a forecast.
* If calibration is ever validated on independent data, a new record must supersede this one before the
  label changes.
