# Troubleshooting

Where to look first: the **Diagnostics** page (connection, clock, delays, per-instrument health, recent
events), the footer line of the main window, and the log file `logs\binary_bot.log` in the data folder
(`%LOCALAPPDATA%\BinaryBot1Min`, or the folder named by `BINARY_BOT_DATA_DIR`). Logs are JSON lines;
passwords and tokens are redacted.

| Symptom | Likely cause | What to do |
|---|---|---|
| Header pill says **MT5 error**; Diagnostics says "No MetaTrader 5 terminal found" | the terminal is not installed, or is in an unusual folder | install MetaTrader 5; or set the full path to `terminal64.exe` in Settings -> MetaTrader 5 and press Retry |
| Diagnostics says "A MetaTrader 5 terminal is running, but Windows does not let this application read where it is installed" | the terminal was started as administrator and this application was not (or the reverse), so its location cannot be read; nothing was launched, to avoid a second copy | start both at the same privilege level (both normal, or both as administrator), or set the full path to `terminal64.exe` in Settings -> MetaTrader 5 |
| The connection is in ERROR on a non-Windows system | the `MetaTrader5` package exists only for 64-bit Windows | run the application on Windows |
| Connection stays CONNECTING or RECONNECTING | the terminal is not logged in, or its trade server is unreachable | open the terminal, log in to your account, check its connection indicator; the application retries with a growing delay up to 60 s, or press Retry |
| A card says **LOADING HISTORY** for a long time, or shows a failed history load | the terminal is still downloading candles for that symbol | wait: the application retries on its own (after 5 s, 10 s, 20 s, 40 s, then every 60 s); opening a chart of the symbol in the terminal once speeds it up |
| A card stays **INACTIVE** ("Not connected to a broker symbol yet") or shows the wrong broker symbol | your broker does not offer the pair, or several names match | Diagnostics shows the reason and the alternatives; pin the right name under `market.symbol_overrides` in `config.json` |
| A card says **DATA BLOCKED** | gaps, no recent ticks, a stale or restated candle; the layer-1 check refuses to analyse | the card and Diagnostics name the data state (GAP_DETECTED, STALE, FEED_INTERRUPTED, INVALID, INSUFFICIENT_HISTORY); usually the terminal lost its connection. Nothing is published for that pair until the data is healthy again |
| The data state says **MARKET_CLOSED** | weekend or a silent feed | nothing to do |
| No signals for a long time | NO SIGNAL is the normal result; the filters are strict by design | see Live analysis for the reasons per strategy and layer; do not loosen thresholds to "get signals" |
| Clock pill says **Clock unverified** | not enough fresh ticks yet to measure the server offset | wait a little (it needs at least five fresh ticks); nothing is published until it is verified |
| Clock pill says **Clock drift warning** or **excessive** | the PC clock and the broker's time disagree | synchronise the Windows clock (Settings -> Time & language -> Sync now); with excessive drift nothing is published |
| "Binary Bot 1 Min is already running" (exit code 3) | another instance uses the same data folder, or a crashed one left a lock | close the other window; a stale lock from a crash is taken over after 30 s |
| "Settings were corrupt - defaults loaded" | `config.json` could not be read | the bad file was kept as `config.json.corrupt-<time>`; fix it or re-enter your settings |
| "The local database cannot be opened" | the SQLite file is damaged or locked | close the application, move `binary_bot.sqlite3` away, start again (history and stored reports in it are lost) |
| Text is too small or too large | interface size | Settings -> Appearance -> Interface size (%) |
| Windows SmartScreen or antivirus warns about the download | the executable is not code-signed | verify the SHA-256 checksum published with the release; code signing is on the [roadmap](ROADMAP.md) |

## Reporting a problem

Include the version (window title), the Diagnostics page, and the last lines of `binary_bot.log`
(they contain no credentials). Run `BinaryBot1Min.exe --self-check --self-check-output report.json` to
get a machine-readable start/stop report; it does not touch your terminal settings and never launches the
terminal.
