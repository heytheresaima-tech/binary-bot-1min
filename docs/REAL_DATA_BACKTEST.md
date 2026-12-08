# Running a backtest on your own market data

> **Status: not done yet.** No real-market backtest has been run for this project: the environment it was built
> in had no market data. This is the procedure for you to run on your own PC. Until you have done it and read the
> result honestly, nothing in this repository says anything about whether the signals have an edge.

## What the result can and cannot tell you

* It answers "what would these rules have done on **this data**, under **these settlement assumptions**?". It
  never answers "will this make money?".
* The settlement is a **proxy** ([ADR 0004](adr/0004-proxy-settlement.md)): entry at the open of the target
  candle, expiry at its close, MetaTrader 5 *bid* prices, an assumed payout (80 % by default, break-even
  55.6 %), no latency, requotes or payout changes. Your trading platform has its own price feed, its own entry
  time and its own tie rule. Nothing here is a claim about any platform.
* The best outcome is a **hypothesis worth a forward test**, never a result to trade on. The most likely
  honest outcome is "no detectable edge". That is an answer too.

## 0. What you need

* A Windows 10/11 PC with **Python 3.12** (python.org installer; tick "Add python.exe to PATH").
* This repository (`git clone https://github.com/heytheresaima-tech/binary-bot-1min`, or *Code, Download ZIP*).
* **One M1 candle file per pair**, ideally one year or more, for EURUSD, GBPUSD, USDJPY, USDCHF and AUDUSD.
  The files do not have to come from the machine that runs the backtest.
* The MetaTrader 5 terminal is **not** needed to run a backtest, only to export data.

## 1. Install the command (once)

In PowerShell, in the repository folder:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1          # if scripts are blocked: Set-ExecutionPolicy -Scope Process RemoteSigned
python -m pip install --require-hashes -r requirements/lock-windows-py312.txt
python -m pip install --no-deps -e .
binary-bot-backtest --help
```

The lock file pins every dependency with its hash. Without installing, `python -m binary_bot.backtesting.cli`
works too once `PYTHONPATH` points at `src`.

## 2. Get the data

**From your own MetaTrader 5 terminal (recommended: it is the data the application will see live).** For each
pair: *View, Symbols* (Ctrl+U), the *Bars* tab, the pair, timeframe *M1*, a date range, *Request*, then
*Export Bars*; save as CSV. The menu names above are from memory of recent builds and could **not** be checked
in the environment this project was built in; any M1 export that has date, time, open, high, low and close
(and ideally tick volume and spread) works. How far back M1 history goes depends on your broker. The export
carries the **broker's server time**, which is also what the application uses.

* Some terminals write UTF-16 files; those are read (with their byte-order mark). Decimal **points**, not commas.
* The export normally has a `<SPREAD>` column. **Check how much of it is filled** (step 3): older bars often
  carry 0, and 0 means "unknown" ([why it matters](BACKTESTING.md#spread-and-the-live-filter)).
* Export when the market is closed (a weekend), or delete the last row: a candle that was still forming is not
  a real candle.

**From elsewhere** (for example HistData.com): possible, but know what you are mixing. Their candles are built
from another feed than your broker's, their clock is a fixed offset (US Eastern without daylight saving, as
documented by them), and they carry no spread. A backtest on such data says even less about your live data.

Keep the five files together, for example in `C:\BinaryBotData`. The tool never changes them.

## 3. Check each file before the long run

```powershell
binary-bot-backtest --check-data --pair EURUSD=C:\BinaryBotData\EURUSD_M1.csv `
    --pair GBPUSD=C:\BinaryBotData\GBPUSD_M1.csv --pair USDJPY=C:\BinaryBotData\USDJPY_M1.csv `
    --pair USDCHF=C:\BinaryBotData\USDCHF_M1.csv --pair AUDUSD=C:\BinaryBotData\AUDUSD_M1.csv
```

(Put quotes around `"EURUSD=C:\My Data\EURUSD.csv"` if a path has spaces.) It takes seconds and writes nothing.

| Line | What you want to see | If not |
|---|---|---|
| `bars kept` | about 1,400 bars per trading day; few removed | many *invalid* or *duplicate*: the export is damaged, re-export |
| `period` | the first and last time you expect, **as written in the file** | a period that is hours or days off: the export used another clock; say so in your notes |
| `span ... gaps` | about one gap per weekend, 2,800 to 2,900 minutes | many other long gaps: missing history, the run will skip signals around them |
| `price step` | `1e-05` for EURUSD, GBPUSD, USDCHF, AUDUSD; `0.001` for USDJPY (5-digit and 3-digit quotes) | something else: look at the file |
| `spread` | recorded on (nearly) every bar | **0 or a small share**: the live spread filter cannot be applied. Either find data with spreads or decide an assumption (step 4) |
| `warning` | none | read each one |

Files that cannot be read stop with a plain message: `not valid UTF-8 or UTF-16 text`, `cannot find columns`,
`no usable rows`. Fix the file; do not edit the tool to accept it.

## 4. Decide the assumptions before you look at any result

Write these down **first**. Choosing them after seeing results is how a backtest fools its author.

| Question | Default | Option |
|---|---|---|
| Payout of your platform for 1-minute options on these pairs | 80 % (break-even 55.6 %) | `--payout 0.85` |
| Spread, where the data has none | none: the filter is skipped and a candidate verdict is withdrawn | `--assumed-spread-points 12` (your broker's typical spread in *points*) |
| Is the spread charged at entry? | no | `--spread-mode bar_spread` or `fixed_points` with `--fixed-spread-points` |
| Worse entry price | none | `--slippage-points 1` |
| Ties (open equals close) | refunded | `--tie-rule loss` |

The report also re-settles the same signals under harsher assumptions, so you see how fragile a result is.
**Every variant you try counts.** If you try three payouts and two spread assumptions, you looked six times:
pass `--family-size` with the total (a batch already counts its five instruments).

## 5. Run

```powershell
binary-bot-backtest --out C:\BinaryBotResults\run-01 `
    --pair EURUSD=C:\BinaryBotData\EURUSD_M1.csv --pair GBPUSD=C:\BinaryBotData\GBPUSD_M1.csv `
    --pair USDJPY=C:\BinaryBotData\USDJPY_M1.csv --pair USDCHF=C:\BinaryBotData\USDCHF_M1.csv `
    --pair AUDUSD=C:\BinaryBotData\AUDUSD_M1.csv --payout 0.80
```

* **Time and memory.** Measured on a 2-vCPU Linux machine (Windows will differ): about 0.55 ms per bar, so one
  year of M1 (about 370,000 bars) takes about 3.5 minutes and about 0.8 GB per instrument; the five
  instruments run one after the other, so memory does not add up (about 20 minutes in all). A longer file needs
  `--max-bars 400000` (the most recent bars).
* The progress is written to the console. Closing the window stops the run: the instrument that was running
  leaves nothing partial behind, instruments that had finished keep their own reports, but the batch summary is
  only written when all of them have finished.
* Do **not** add `--surrogates` to the first run: each surrogate costs about as much as the whole run (20 of
  them: about an hour per instrument). Run them later on one instrument that deserves a closer look
  (`--csv ... --symbol EURUSD --surrogates 20 --family-size 5`).
* Files are named with the time of the start and never overwrite earlier runs.

## 6. Read the results, in this order

1. **`backtest_batch_<time>.md`**: the headline, the instruments that failed, and the table. The p-value
   **p x 5** is what counts: a candidate needs it below 0.05 (that is p below 0.01 for one of five).
2. For each instrument, **`backtest_<PAIR>_<time>.md`**, from the top:
   * **Warnings.** Read every one. `SPREAD` means the live filter was not applied (or an assumption stood in
     for it). `CAUSALITY SPOT-CHECK FAILED` means do not trust that run. `LIVE-WINDOW PARITY` means the
     application would have decided differently on some bars: the backtest then describes a slightly different
     engine.
   * **Data.** Bars, period, gaps, spread coverage: the same as step 3.
   * **Results.** The **out-of-sample** row is the only one that counts for a verdict: the last quarter of the
     data, never used to choose anything. It needs **300 decided signals** to say anything. The win rate must
     beat the break-even *and* its interval must stay above it.
   * **Walk-forward.** Pooled over rolling windows; a favourable out-of-sample result that walk-forward does not
     confirm is withdrawn.
   * **Settlement sensitivity.** Ties as losses, five points of slippage, the bar spread charged. A result that
     disappears under these was never robust.
   * **Segments** are exploratory: hypotheses for the *next* data set, not findings.
   * **Live-window parity**, **causality** and **provenance** at the end.

| Verdict | What you may say | What you may not say |
|---|---|---|
| NO SIGNALS | the engine published nothing on this data | that it is "safe" |
| INSUFFICIENT SAMPLE | nothing can be concluded yet: more data | anything from the win rate |
| BELOW BREAK-EVEN | under these assumptions the rules lose | that a better payout would save them without re-testing |
| NO DETECTABLE EDGE | not distinguishable from chance (also after a withdrawal: the reasons are listed) | that there is a small edge |
| CANDIDATE EDGE | a hypothesis that passed every check here: worth a forward test | that it will win, that it is "validated", or anything about a platform |

## 7. What would justify going further, and what would not

* A **candidate in at least one instrument**, after the correction, confirmed by walk-forward, surviving the
  sensitivity rows and with no parity warning, justifies a **forward test**: run the application live for weeks
  and compare its *Live results (forward, proxy)* with the backtest, ideally with a record of what your platform
  actually paid. Do not trade real money on a backtest.
* **No candidate** is a result. Report it as one. Do not change the rules to get one.
* **Never**: pick the best instrument or setting after looking, re-run with other options until something is
  green, drop the weak instruments from the table, or remove `--family-size`.

## 8. Keep the evidence

Keep the whole results folder and a note with: the command line, the assumptions (step 4), the version
(`BinaryBot1Min.exe --version`), the SHA-256 of each data file (`certutil -hashfile file SHA256`, also printed in
the reports) and the **batch fingerprint**. To check reproducibility, run the same command again into another
folder: the batch fingerprint and every result fingerprint must be identical
([why](BACKTESTING.md#provenance-and-reproducibility)). A difference on another PC can come from different library
versions; the reports record them.

## 9. Problems

| Message or symptom | Cause | What to do |
|---|---|---|
| `error: file not found` | wrong path in `--pair` | quote paths with spaces; check the drive letter |
| `not valid UTF-8 or UTF-16 text` | an unusual encoding | re-export, or save as UTF-8 from a text editor |
| `cannot find columns [...] in header [...]` | the header has other names | the header must contain time (or date and time), open, high, low, close |
| `no usable rows` | decimal commas, or the wrong delimiter or time format | open the file; times like `2025.01.02 00:00:00` or `2025-01-02 00:00` are read |
| `N bars are not enough` | fewer than about 800 bars | more data (30 days is the least for a smoke test; a year or more for a conclusion) |
| out of memory | a very long file | `--max-bars 400000` |
| `--pair EURGBP: not a supported instrument` | only the five pairs are supported | use `--csv` with `--symbol` for a single other label |
| exit code 2 at the end | at least one instrument could not be run | the batch summary lists which and why; the others finished |

If something looks wrong in the numbers rather than in the files, keep the reports and open an issue; do not
adjust anything to make a number look better.

## Record sheet (copy it)

```
Date / PC / Python version:
Software version (BinaryBot1Min.exe --version):
Data source and export date, broker, server time zone:
Data files (name, SHA-256):
Assumptions chosen BEFORE the run (payout, spread, slippage, tie rule):
Number of variants tried in all (family size):
Command line:
Batch fingerprint (and the one of the repeat run):
Per instrument: out-of-sample decided / win rate / p x N / verdict / warnings:
What I conclude, and what I do NOT conclude:
Next step (forward test? more data? stop?):
```
