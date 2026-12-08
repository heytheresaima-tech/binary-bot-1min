# MetaTrader 5 integration

The application reads market data from a MetaTrader 5 terminal installed on the same Windows PC, through
the official `MetaTrader5` Python package. It reads **only** symbols, ticks and candles. It never places an
order, and it never reads, stores or passes a password: the terminal's own saved login is used.

## What the user has to do

1. Install the MetaTrader 5 terminal from your broker (or MetaQuotes) and log in to a demo or live account
   once, so the terminal has a saved login and shows prices. A demo account is enough for data.
2. Start Binary Bot 1 Min. By default it reuses a terminal that is already running and starts one only when
   none is running (`terminal.auto_launch`). If the terminal is installed in an unusual place, set its path
   under Settings -> MetaTrader 5 -> terminal path (the *Browse...* button selects `terminal64.exe`).
3. The five pairs are mapped to your broker's symbol names automatically (see below). If a name is
   ambiguous the Diagnostics page lists the alternatives; pin one under `market.symbol_overrides`.

MetaTrader 5 is **not** bundled with the application. The `MetaTrader5` package exists only for 64-bit
Windows; on any other system the application starts, shows the connection state ERROR with that reason and
analyses nothing.

## Finding the terminal

`infrastructure/mt5/discovery.py` looks, in this order, and never launches anything while looking:

1. the manual path from Settings (validated, never silently replaced by another);
2. a terminal that is already running (reused, which is what prevents a second copy). A `terminal64.exe`
   process whose path Windows will not reveal (typically a terminal started as administrator) is counted too:
   nothing is launched while one exists, and the connection shows the error `terminal_path_unreadable`
   unless a path is set in Settings;
3. the Windows registry (uninstall entries of MetaQuotes and broker-branded installers);
4. `%APPDATA%\MetaQuotes\Terminal\<hash>\origin.txt`, which records the install folder;
5. common installation folders.

## Connection state machine

```
DISCONNECTED -> DISCOVERING -> (STARTING_TERMINAL) -> CONNECTING -> CONNECTED
                                                          |            |
                                                     DEGRADED <--------+
                                                          |
                                                    RECONNECTING  (bounded exponential backoff)
                                                          |
                              ERROR  (needs the user: terminal missing, bad path, login required)
```

* One supervisor thread (`bb-mt5`) runs `Mt5ConnectionManager.step()` in a loop; each step returns how long
  to wait, so the machine is deterministic in tests.
* Backoff: `reconnect_initial_seconds` (1) doubled per attempt, capped at `reconnect_max_seconds` (60),
  with +-20 % jitter. The Retry button (header and Diagnostics) leaves ERROR immediately.
* The terminal is **never terminated** unless `terminal.close_terminal_on_exit` is on *and* this application
  started that very process.
* Losing the terminal suspends analysis for every instrument; reconnecting reloads history before
  analysis resumes.

## Symbols

`market/symbols.py` maps a logical pair to the broker's name (`EURUSD.a`, `EURUSDm`, `EURUSD.pro`, ...):
an explicit override always wins and must exist at the broker; otherwise an exact name beats any prefixed
or suffixed variant; a candidate whose own base/quote currency fields contradict the pair is rejected;
custom symbols are never chosen; remaining ties are broken deterministically, flagged *ambiguous* and all
alternatives are listed. The application selects the chosen symbols into Market Watch, and records digits
and point size per instrument.

## Data

* History: `history_bars` (default 2000, capped by the terminal's *Max bars in chart*) closed M1 candles
  per instrument at start-up and after a reconnect; later only the newest candles are fetched.
* The forming candle (index 0 of `copy_rates_from_pos`) is **never** stored or analysed. A candle counts
  as closed only once MT5 has opened the next one.
* Ticks (bid, ask) are polled every `poll_interval_seconds` (1) for the cards, the spread and the clock
  estimate.
* M5 and M15 are built from the M1 candles and only completed bars are used.

### Data quality (layer 1)

Checked before any strategy runs, in priority order: market closed (weekend window and a silent feed),
no or old ticks while the market should be open, too little history, a restated last candle, price jumps,
a missing just-closed minute (MT5 omits minutes without ticks), and missing minutes or long gaps in the
contiguity window. Rows with bad OHLC values, duplicate timestamps or out-of-order timestamps are dropped
or re-ordered on intake and counted. A failure disables publishing for that instrument only and is shown on
its card and in Diagnostics.

### Time

MT5 reports bar and tick times as **broker server time written as epoch seconds**, not UTC
([ADR 0003](adr/0003-mt5-server-clock.md)). The candle's raw timestamp is its identity. The server-to-UTC
offset is measured from fresh ticks, never hard-coded; until it is verified nothing is published. The header
shows the measured offset and the clock state, and Diagnostics shows the measured delays (scheduler delay,
processing time, MT5 response time).

## Not verified on a real terminal

All MT5 behaviour was developed against test doubles of the `MetaTrader5` API (clearly separated under
`tests/fixtures`), and the discovery code for the registry and running processes is only exercised on
Windows. These points have **not** been observed on a real terminal and are the first things to check:

* the exact epoch semantics of bar times and of tick `time_msc` on your broker;
* the measured server offset around a daylight-saving change;
* how many bars `copy_rates_from_pos` really returns for your account and terminal settings;
* symbol mapping for brokers with unusual naming;
* behaviour when the terminal is closed, restarted or loses its connection while the application runs;
* **how long a call blocks the window:** the compiled core of the `MetaTrader5` package imports no
  GIL-release function (`scripts/inspect_mt5_package.py`), so every call very probably freezes all Python
  threads, the window included, for as long as it blocks (about a millisecond for a tick, longer for a
  terminal start, a reconnect or a first history download). See [the audit](AUDIT_2026-12-08.md), finding F1;
* whether a normal process can attach to a terminal that runs as administrator (it very probably cannot);
* whether `copy_rates_from_pos` returns nothing right after `symbol_select` (the application now retries an
  instrument whose history is not ready, after 5 s, 10 s, 20 s, 40 s and then every 60 s).

`tests/mt5_live/` holds read-only checks for exactly these points. They run only on Windows with a terminal
and only when asked (`pytest tests/mt5_live --run-mt5-live`), never in CI, and they have **not** been run by
the author.
