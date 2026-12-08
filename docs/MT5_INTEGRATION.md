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

1. the manual path from Settings (validated). If it does not exist, another terminal that was found is used
   instead, so that an invalid override never leaves you without data, **and you are told**: the Diagnostics
   page shows an amber notice under the connection state, the diagnostics report holds it in
   `connection.notice` and as a WARN check *Terminal path set in Settings* (audit finding F18). The notice is
   re-decided at every connection attempt and disappears once the path works or is cleared;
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

A tick counts as *fresh* evidence only when it **changed between two of the application's own polls**. The very
first tick read after a start may be hours old (closed or quiet market); counting it let five stale ticks, one
per pair, "verify" a wrong offset (audit finding F17). In a closed market the clock therefore stays
unverified, which is the truth.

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

## The diagnostics report

Two ways to get a shareable, redacted report of how the data path behaves on a machine:

* `BinaryBot1Min.exe --diagnose [--diagnose-duration SECONDS] [--diagnose-output FILE] [--diagnose-allow-launch]`
  runs the real engine for a while (default 150 s, enough for two candle boundaries; 5 to 3600 s) without a
  window and writes `<name>.json` and `<name>.txt` (by default into `reports` in the data folder). **Attach-only:**
  it never launches a terminal (unless `--diagnose-allow-launch`), never closes one, reads your settings
  without writing them, keeps its database in a scratch folder and stops early when the connection stays in
  ERROR for 20 s. Exit code 0: no check failed; 1: at least one check failed; 2: the report could not be written.
  The executable is a windowed program with no console, so read the files.
* **Diagnostics, Export diagnostics report...** in the running window builds the same report from the live engine
  (mode `interactive window`, observed for as long as the engine has been running) on a worker thread and writes
  the same two files where you choose.

The report holds: the connection state and the terminal build, ping and *Max bars in chart*; the measured server
clock; per pair the broker symbol, stored bars, the last closed candle (raw server epoch and UTC), its age, the
tick age, the spread in points and the lag of the forming candle; the delay distributions (a new candle noticed
after the PC-clock boundary and after its own open time, analysis time, signal release time); the slowest call
and the failure count of every MetaTrader 5 function the application used; the longest time all Python threads
were frozen since the engine started (a start-up or reconnect freeze stays in the report), when it began and the
MetaTrader 5 calls running then; recent connection and operational events; and a
verdict (`failed`, `warnings`, `skipped`, `passed`) made by the same pure checks as the live suite. **It never
contains** a login, password, server name, balance or other account data, and your Windows user name and
computer name are replaced by `<user>` and `<host>` in every path and text. It does contain your broker's
company name and the terminal's folders as MetaTrader 5 reports them. A report is evidence about **one run on
one machine**: a `SKIP` means nothing could be concluded and is never a pass, and a report from a test double
proves nothing about a real terminal. The step-by-step use is in [WINDOWS_VALIDATION.md](WINDOWS_VALIDATION.md).

## The live-terminal tests (`tests/mt5_live`)

Read-only checks for exactly the points above, to be run by you on the Windows PC that has the terminal:

```
pytest tests/mt5_live --run-mt5-live -s        # terminal started and logged in; about 5 minutes
```

**Safety.** They only *attach* to a terminal that is already running and never launch one (with none running
they skip and say so); they never close or restart it, they only detach at the end. They read data; the one
write is adding the five pairs to Market Watch, which the application does as well. Nothing can trade: a unit
test (`test_mt5_readonly_guard.py`) limits the application to an allow-list of read functions
(`initialize`, `shutdown`, `last_error`, `terminal_info`, `symbols_get`, `symbol_info`, `symbol_select`,
`symbol_info_tick`, `copy_rates_from_pos`), forbids every order, position, history-deal and account function
in the code, and checks that no login, password or server is ever passed. Another test
(`test_live_tests_stay_out_of_ci.py`) proves that no workflow can start them and that without the flag they
are all skipped. They create nothing outside pytest's temporary folder.

**What they check** (the rules are in `binary_bot.diagnostics.checks`, unit-tested with good and bad data):

| Test | Passes when |
|---|---|
| terminal connected | the terminal is connected to its trade server and keeps enough bars per chart ("Max bars in chart") |
| five pairs resolve | all five resolve to a broker symbol and none is ambiguous (otherwise: pin names in `market.symbol_overrides`) |
| history, per pair | at least 400 closed M1 candles, strictly increasing, on the minute grid, valid OHLC, forming candle newer than the last closed one |
| server offset | measured from fresh ticks, a multiple of 15 minutes, plausible, clock skew within the limits |
| forming candle = current server minute, per pair | the forming candle opens at the current minute of the broker's clock: **the proof of the time convention** |
| ticks fresh | every pair delivered a changing tick within the freshness limit (skipped at the weekend) |
| pairs agree | all five show the same forming candle (a one-minute difference is retried three times before it counts) |
| new candle at the boundary | every pair's new candle is seen within 3 s of the PC-clock minute boundary (the engine's own lateness limit) |
| terminal reuse | the application attaches to the running terminal (`auto_launch` off) and no new terminal process appears |
| whole engine, two boundaries | every thread of the application, against the terminal, for about two minutes: every ready instrument completes two analyses, none later than 3 s |

A SKIP means nothing could be concluded (market closed, no fresh ticks) and is **never** a pass.

**How the suite itself was checked.** The author had no terminal, so the suite was rehearsed in real time
against a clock-driven double of the `MetaTrader5` module (`tests/fixtures/realtime_mt5_module.py`; run it with
`PYTHONPATH=src:tests pytest tests/mt5_live --run-mt5-live -p fixtures.live_simulation_plugin -s`): all 18 tests
passed (2 min 43 s), and each of seven injected faults (bar times in UTC while ticks use the broker clock,
stale history, the forming bar leaking into the closed series, one pair a minute behind, a silent market,
a candle that appears 6 s late, a disconnected terminal) made exactly the intended tests fail. This proves
the suite's logic, **not** that a real terminal behaves like the double; the suite has not been run on one.
