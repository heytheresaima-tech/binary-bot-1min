# 0009 - Manual trading assistance only: no execution, no platform automation

## Context
The product analyses MetaTrader 5 market data and tells the user "CALL", "PUT" or "NO SIGNAL" for the next
one-minute candle. Automating a trading or binary-options platform would add legal, security and financial
risk that this project does not take on.

## Decision
* The application never places, modifies or closes an order, never connects to a broker's trading
  interface, never logs in to a platform, scrapes it or drives a browser, and offers no stake or
  martingale automation.
* It reads market data only. It never reads, stores or passes credentials: the terminal's own saved login
  is used.
* "NO SIGNAL" is a normal result. A signal is never forced to fill a minute.

## Consequences
* The user decides and acts manually, with the outcome shown afterwards as a proxy.
* Features that would need execution are out of scope (see ROADMAP.md).
