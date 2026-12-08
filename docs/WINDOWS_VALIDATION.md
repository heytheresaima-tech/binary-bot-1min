# Windows and MetaTrader 5 validation: the owner's checklist

**Status: not yet performed.** Everything that could be proven without a Windows PC that runs MetaTrader 5 has
been proven (see [PROJECT_STATUS.md](PROJECT_STATUS.md)). What is left needs a person at such a PC. This page is
that list: for each check the exact steps, what you should see, what to keep as evidence and what it means if
you see something else. The release stays on hold until you have worked through it; **you** decide, and **you**
tag ([BUILD_AND_RELEASE.md](BUILD_AND_RELEASE.md)). Nothing here tags or publishes anything.

Plan about 90 minutes for parts A to C (the market must be open), plus a full trading day for part D.

## Rules

* The application **only reads** market data. It never places an order, never asks for a password and never
  stores one; the terminal's own saved login is used. A **demo account is enough** and the safest choice.
* A report contains no login, password, balance or other account data, and your Windows user name appears as
  `<user>`. It does name your broker's company and the terminal's folders, exactly as MetaTrader 5 reports
  them. Read a report once before you send it anywhere.
* If a check fails, **stop and keep the evidence** listed for it. Do not change thresholds or settings to make
  it pass: a failure is the information this exercise exists to produce.
* A `SKIP` in a report means nothing could be concluded (for example the market was closed). It is **never** a
  pass. Repeat that check on a weekday during the London or New York session.

## What you need

* Windows 10 or 11 (64-bit) and a MetaTrader 5 terminal from your broker, logged in once so it has a saved
  login and shows prices. In the terminal: Tools, Options, Charts, *Max bars in chart* of at least 2000
  (the default is far higher). The broker must offer the five pairs EURUSD, GBPUSD, USDJPY, USDCHF and AUDUSD,
  possibly with a suffix such as `EURUSDm`; the application adds them to Market Watch itself.
* The program, from the **Windows build of the newest commit of `main`** (the commit must contain this file):
  GitHub, *Actions*, *Windows build*, newest green run on `main`, *Artifacts*, `windows-build` (kept for 30 days).
* For check V13 only: Python 3.12 from python.org and `git`.

Open **PowerShell** (not as administrator, and start the terminal the same way) for all commands below.

## Part A: get the program and prove the build starts

### V01 - the download is the file CI built

```powershell
cd $HOME\Downloads\windows-build                   # the unzipped artifact
$expected = (Get-Content .\BinaryBot1Min-0.1.0-win64.zip.sha256 -Raw).Trim().Split(' ')[0].ToLower()
$actual   = (Get-FileHash .\BinaryBot1Min-0.1.0-win64.zip -Algorithm SHA256).Hash.ToLower()
$expected -eq $actual                              # must print True
Expand-Archive .\BinaryBot1Min-0.1.0-win64.zip -DestinationPath C:\Tools
```

* **Expect:** `True`; the program is `C:\Tools\BinaryBot1Min\BinaryBot1Min.exe`.
* **If `False`:** do not run it; download again.
* The executable is not code-signed, so Windows SmartScreen may say "unknown publisher" the first time. Only
  after `True`: *More info*, *Run anyway*.

### V02 - the build starts and stops cleanly on your PC (real Windows Qt platform)

```powershell
$exe = 'C:\Tools\BinaryBot1Min\BinaryBot1Min.exe'
$p = Start-Process $exe -ArgumentList '--self-check','--self-check-platform','native','--self-check-output',"$HOME\Desktop\self-check.json" -Wait -PassThru
$p.ExitCode                                         # must be 0
$r = Get-Content "$HOME\Desktop\self-check.json" -Raw | ConvertFrom-Json
$r.ok                                               # must be True
$r.checks | Format-List
```

* **Expect:** exit code 0; `ok` is `True`; under `checks`: `qt_platform` is `windows`, `frozen` is `True`,
  `window_created` and `clean_shutdown` are `True`, `data_dir_outside_install_dir` is `True`, `mt5_package`
  says the package is importable, and `startup_seconds` and `shutdown_seconds` are a few seconds at most (the CI
  runner measured 4.8 s and 0.08 s). The window flashes up for a moment. With your terminal running,
  `connection_state` may be `CONNECTED`; on a PC without a terminal it is `ERROR`, which is not a failure here.
* **Evidence:** `self-check.json`.
* **Proves:** the built program starts, shows its window with the real Windows plugin and stops. **Does not
  prove** anything about MetaTrader 5: this is not a terminal validation.

## Part B: with the terminal running and logged in (market open)

Start the terminal, wait until its bottom-right corner shows a connection speed, and make sure Binary Bot is
**not** running. Write down the number of terminal processes: `(Get-Process terminal64).Count` (normally 1).

### V04 to V08 - one diagnostics run answers five checks

```powershell
$p = Start-Process $exe -ArgumentList '--diagnose','--diagnose-output',"$HOME\Desktop\diag-1.json" -Wait -PassThru
$p.ExitCode
notepad "$HOME\Desktop\diag-1.txt"
(Get-Process terminal64).Count                      # must be the number you wrote down
```

It takes 150 seconds (two candle boundaries), shows no window, **only attaches** (it never launches a terminal
and never closes yours), keeps its database in a scratch folder and leaves your settings untouched. Exit code
0: no check failed; 1: at least one failed (the report says which); 2: the report could not be written.
The first lines of the text report give the verdict, e.g. `VERDICT: 0 failed, 0 warnings, 0 skipped, 18 passed`
and `observed for 2.5 min`. Each check below is a line of the report; "PASS" is what you want.

| ID | Item | Report check (name) | PASS means | If it is not PASS |
|---|---|---|---|---|
| V04 | Discovery and connection | *Terminal connected to its trade server* | the application found your running terminal and it is connected to its broker; `connection.terminal_path` is your `terminal64.exe` | FAIL "not connected": log in inside the terminal. FAIL "max bars": raise *Max bars in chart*. Another message: keep the report |
| V05 | Terminal reuse | the connection section: `reused_running_terminal: true`, `launched_by_this_application: false`; and the process count above | the running terminal was attached to, and no second one appeared | a second `terminal64.exe` is a **defect**: stop, close it by hand, keep the report and the process list |
| V06 | Five symbols | *Five-symbol discovery* | each pair maps to one broker symbol, none ambiguous | "ambiguous": the report lists the alternatives; pin one under `market.symbol_overrides` in `config.json`. "missing": the broker does not offer the pair |
| V07 | Freshness and time convention | *Tick freshness*, *Server-time offset*, *Forming candle = current server minute* (one per pair), *Closed candles* (one per pair) | every pair delivered changing ticks; the broker's server time was measured (e.g. UTC +2.00 h); **the forming candle opens at the current server minute, which proves the time convention the whole application rests on**; at least 400 ordered closed candles per pair | any FAIL here is the most valuable result: keep the report. A SKIP means the market was quiet or closed: repeat later |
| V08 | Candle synchronisation | *Candle synchronisation across pairs*, *New-candle detection after the boundary* | all five pairs show the same forming candle; the **slowest** new candle of each pair was noticed within 3 s of the PC-clock boundary (the slowest value per pair is shown) | a WARN with one pair a minute apart is retried; a persistent difference is a defect. A WARN "a whole minute passed without a new candle" is normal in a quiet market and a problem if it happens in busy hours. Late detection means signals would be refused as too late: keep the report |

Also read, in the same report:

* *MetaTrader 5 call latency*: the slowest call of each MetaTrader 5 function (`initialize` may take seconds
  when a terminal starts; the others should take milliseconds).
* *Responsiveness of the Python threads*: the longest time **all** Python threads were frozen, and which
  MetaTrader 5 call was running then. See V11.
* The `pairs` table: last closed candle (UTC), its age, tick age and the spread in points per pair. A spread of
  0 on every pair would be unusual: tell me.

**Evidence:** `diag-1.json` and `diag-1.txt`.

### V03 and V11 - the window: start-up and responsiveness

Start `BinaryBot1Min.exe` by double-clicking it, with the terminal running as above, and use it for at least
**15 minutes** while candles close: drag and resize the window, switch pages, scroll the history.

* **V03, start-up. Expect:** the window appears within about 10 seconds with no error dialog; the title shows
  the version; the header shows MT5 connected and, within a minute or so, the clock *verified* (it
  needs five changing ticks); five instrument cards appear. A folder `%LOCALAPPDATA%\BinaryBot1Min` exists with
  `config.json`, `binary_bot.sqlite3`, `logs\binary_bot.log` and `reports\`; **nothing was written into
  `C:\Tools\BinaryBot1Min`** (compare the folder size before and after, or look for new files there). If you
  set a terminal path in Settings that does not exist, *Diagnostics* shows an amber notice that another
  terminal is used instead; that is expected then, and a surprise if you set no path.
* **V11, responsiveness. Expect:** the window follows the mouse all the time; Windows never adds "(Not
  responding)" to the title bar. Then open *Diagnostics*, press **Export diagnostics report...**, save as
  `diag-window.json` and read *Responsiveness of the Python threads*. It covers the **whole time since the
  engine started** (not just the last minute): PASS means that no freeze of all Python threads lasted 250 ms or
  more in that time. WARN (250 ms to 1 s) or FAIL (longer) says how many seconds after the start the worst
  freeze began and names the MetaTrader 5 call that was running then; that would confirm
  [audit finding F1](AUDIT_2026-12-08.md): the MetaTrader5 package holds Python's interpreter lock during its
  calls, and the fix is to run those calls in a separate process. **It is expected to matter only when the
  terminal is started or reconnects (V10), not in steady state.** "No MetaTrader 5 call explains it" would mean
  the freeze has another cause (for example the PC was busy or asleep): note what else was running.
* **Evidence:** `diag-window.json` and `.txt`, the last 200 lines of `logs\binary_bot.log` (no credentials are
  logged), and a note of any moment the window stuttered, with the time.

### V12 - closing the window

Close the window with the X (while connected), then:

```powershell
Get-Process BinaryBot1Min -ErrorAction SilentlyContinue      # must print nothing within about 15 s
(Get-Process terminal64).Count                                # unchanged: your terminal is still running
```

* **Expect:** the window closes within a few seconds, no program remains in Task Manager, the terminal is
  untouched (the application never closes your terminal unless you switched on *close terminal on exit* **and**
  the application started that very process), and starting Binary Bot again works at once.
* **If it hangs or leaves a process:** keep the log and tell me exactly what you did.

### V13 - the strict, independent live suite (from source)

This is a second, stricter opinion written separately from the application, with the same read-only rules.

```powershell
git clone https://github.com/heytheresaima-tech/binary-bot-1min.git
cd binary-bot-1min
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --require-hashes -r requirements\lock-windows-py312.txt
python -m pip install --no-deps -e .
python -m pytest tests\mt5_live --run-mt5-live -s -rA --junitxml="$HOME\Desktop\live-suite.xml"
```

* **Expect:** about 5 minutes; `18 passed` in the last line. `-rA` ends the output with one line per test; a
  skip is listed with its reason and is **not** a pass. The suite attaches to the running terminal (it
  launches nothing), reads, and detaches; it never trades ([MT5_INTEGRATION.md](MT5_INTEGRATION.md), "The
  live-terminal tests").
* **Evidence:** `live-suite.xml`, and the last 40 lines of the console output copied as text (the observations
  the tests print with `-s`). Both contain no credentials, but file paths in them contain your Windows user
  name; replace it if you do not want to share it.

## Part C: failure and recovery

### V09 - no terminal running (a clear message, nothing launched)

Close the terminal completely (File, Exit; `Get-Process terminal64` must print nothing). Then:

```powershell
$p = Start-Process $exe -ArgumentList '--diagnose','--diagnose-duration','30','--diagnose-output',"$HOME\Desktop\diag-noterminal.json" -Wait -PassThru
$p.ExitCode                                        # 1
Get-Process terminal64 -ErrorAction SilentlyContinue   # still nothing: it launched no terminal
```

* **Expect:** exit code 1 after about 20 s (it stops early instead of waiting for the full time); the report
  says "MetaTrader 5 is not running and auto-launch is disabled. Start the terminal or enable auto-launch in
  Settings." and the check *Terminal connected to its trade server* FAILS; no terminal was started.
* A machine on which MetaTrader 5 is **not installed at all** shows "No MetaTrader 5 terminal found. Install
  MetaTrader 5 or set its path in Settings." The CI run on a clean Windows runner checks exactly that message
  from the built executable. To see it yourself without uninstalling anything, use *Windows Sandbox* (Windows
  Pro or Enterprise): copy the unzipped folder in and run the same command.
* Note: a **wrong manual terminal path** does not give this error while another terminal can be found; the
  application falls back to the other one and only writes a warning to the log (audit finding F18, open).

### V10 - reconnection

1. Start the terminal, start Binary Bot (window), wait until all five cards have data.
2. **Terminal closed under it:** in Task Manager choose *End task* on MetaTrader 5 (the application must cope
   with a crash). Expect: the header changes to RECONNECTING; the cards say the data is blocked; **no signal is
   published**; no crash. With the default setting *Start MetaTrader 5 when needed* the application starts the
   terminal again by itself within about a minute (the window may stutter during that start: note it, this is
   the F1 moment); without it, start the terminal yourself. Expect CONNECTED again, the cards reload their
   history, and analysis resumes at the next candle boundary.
3. **Broker connection lost, terminal alive:** switch the network off for 30 seconds, then on. Expect the
   cards to report an interrupted or stale feed, no signals meanwhile, and recovery without a restart.
4. Open *Diagnostics*: *Recent events*, *Connection changes* should list the transitions with reasons. Export a
   report (`diag-reconnect.json`). It covers the whole run, so a freeze during the reconnection is in it, with
   its time after the start and the call that was running.

* **Evidence:** the exported report and the log lines around the times you did this.

## Part D: a full trading day

Leave the window running with the terminal for one whole session (8 hours or more), use the computer normally,
then export a report from *Diagnostics*. **Expect:** still CONNECTED; the report shows no failed check; memory
(the *Memory (this app)* tile on the Diagnostics page) has not grown steadily; the process count of the terminal is still the same.
Note any day-change, weekend or daylight-saving moment that occurred and whether the clock stayed *verified*.

## What to send back

One folder with: `self-check.json`, `diag-1.json`/`.txt`, `diag-window.json`/`.txt`, `live-suite.txt`,
`diag-noterminal.json`/`.txt`, `diag-reconnect.json`/`.txt`, the log excerpts, and this table filled in:

| ID | Item | Result (PASS / FAIL / SKIPPED / NOT DONE) | Notes (what you saw, times) |
|---|---|---|---|
| V01 | download and checksum | | |
| V02 | self-check, native Qt platform | | |
| V03 | start-up, data folder, nothing written next to the program | | |
| V04 | discovery and connection | | |
| V05 | terminal reuse (no second terminal) | | |
| V06 | five symbols | | |
| V07 | freshness, time convention, history | | |
| V08 | candle synchronisation and boundary timing | | |
| V09 | no terminal running: clear message, nothing launched | | |
| V10 | reconnection (terminal closed; broker connection lost) | | |
| V11 | window responsiveness (longest freeze, which call) | | |
| V12 | graceful shutdown | | |
| V13 | live suite: passed / skipped / failed | | |
| V14 | a full trading day | | |

## How to read the outcome

* **All PASS (and no SKIP you cannot explain):** the program starts, attaches to and reuses your terminal, maps
  the five pairs, reads fresh and correctly timed candles, notices a new candle within the engine's limit,
  survives losing the terminal and closes cleanly **on this PC, this broker and this terminal build**. That is
  the evidence that was missing for the data path.
* **What it still does not show:** that the strategies have any edge (that needs the real-data backtest, see
  [REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md) and [BACKTESTING.md](BACKTESTING.md)), that other brokers or terminal builds behave the same, how the program
  behaves over a daylight-saving change, or anything about code signing and antivirus products.
* **A failure** is a defect to fix, not a check to relax. Send the evidence; do not tag.
* **When you are satisfied** (all of the above, plus a real-data backtest you have read honestly), follow
  [BUILD_AND_RELEASE.md](BUILD_AND_RELEASE.md), "Making a release": rehearse, then tag `v0.1.0-rc.1`
  yourself. A final `v0.1.0` is not justified by these checks alone.
