# Project status

A persistent, honest record of what is done, what was verified and how, what is not, and what is next.
Last updated: 2026-12-08 (pull request #7).

**Overall: release candidate 0.1.0, unreleased. Not ready for a final release.** The application, the
engine, the backtester and the packaging exist and are tested; but nothing has been run against a real
MetaTrader 5 terminal and no real-market backtest exists. The license is Apache-2.0 (the owner's decision,
[ADR 0010](adr/0010-apache-license.md)). **The owner has put the release on hold**: no tag and no GitHub
Release exists. They will run the live-terminal checks and a real-data backtest first and then tag
`v0.1.0-rc.1` themselves ([BUILD_AND_RELEASE.md](BUILD_AND_RELEASE.md)).

**Engineering audit (2026-12-08):** [AUDIT_2026-12-08.md](AUDIT_2026-12-08.md) lists 24 findings with
evidence and status (F1 to F18 from the audit, F19 to F24 found while fixing). The audit found, among others, that the `MetaTrader5` package very probably holds the
Python GIL during every call (so a long call can stall the window), that a failed first history load left an
instrument dead until a reconnect, and that a spread-less CSV export silently loosens a backtest. The fixes
are delivered as separate pull requests; the audit document is the authority on what is fixed and what is open.
Fixed so far: F2, F7, F11, F12, F15 (PR #3), F3, F8, F17 (PR #4), F9 (PR #5), F4, F5, F6, F10, F19 to F24
(PR #6), F13, F14, F18 (PR #7). **Open:** F1 (now measurable on a real machine, and only worth a separate-process
split if the owner's first report shows a freeze); F16 (branch protection) and switching on *Private vulnerability
reporting* are owner actions.

**Next steps for the owner:** [WINDOWS_VALIDATION.md](WINDOWS_VALIDATION.md), the checklist for a real Windows PC
with a logged-in terminal, and [REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md), the guide for a backtest on
real M1 exports of the five pairs. Neither has been performed by anyone yet.

## What is verified, and how

| Claim | Evidence | Where it is *not* verified |
|---|---|---|
| Tests pass on Python 3.12, Ubuntu and Windows | GitHub Actions `CI` (green on every phase commit except the first foundation commit and one flaky Ubuntu run, see below) | Python 3.13+ |
| Lint, format, strict types, secret scan, dependency audit are clean | the same CI jobs | - |
| Backtest reports are reproducible and name their inputs | tests, and one measured run (PR #6): a five-instrument batch run twice in separate processes with different `PYTHONHASHSEED` gave identical batch and per-instrument fingerprints | another PC or other library versions (the versions are recorded in every report) |
| Coverage 98 % (gate: 80 %) | local full run on 2026-12-07, Python 3.11; CI enforces the gate | the discovery module (76 %) and Windows-only code paths |
| The Windows executable builds, starts, shows its window, stops cleanly and has the `MetaTrader5` package importable | `windows-build.yml` on `windows-latest`: it starts the **built** exe with `--self-check` and fails otherwise (green on commit e701ebf) | a real user PC: SmartScreen, antivirus, high-DPI laptops, a real terminal |
| The release pipeline works up to the publishing step | a **rehearsal** of `release.yml` from the PR branch (2026-12-08, run 47983404448, commit `21f49a0`): tag check, full tests on Ubuntu and Windows, Windows build with the self-check, `sha256sum --check` on Linux of the archive Windows produced, release-notes extraction; the `publish` job was skipped as designed and the repository still had 0 tags and 0 releases afterwards (checked through the API). An earlier rehearsal (run 47982555002) stopped at a red Windows test job and correctly published nothing | the pushed-tag trigger and `gh release create`: never run, because nothing was tagged |
| One analysis takes about 12-18 ms of processing (p95 18 ms) and memory stays flat | `tests/services/test_instrument.py` performance tests on a 2-vCPU Linux sandbox, Python 3.11, synthetic data | Windows hardware, real broker data |
| The layered dependency rule holds | `tests/unit/test_architecture.py` | - |
| Diagnostics (`--diagnose`, the Diagnostics export) are correct, attach-only and leak no personal data | unit, service and GUI tests (every derived figure, strict JSON, redaction of user and computer names, never launches a terminal, never touches the user's settings); every mutation of the derivations and the export path was caught by a test | the real terminal: a report from a test double proves nothing about it (see below for the Windows-build run) |
| MetaTrader 5 behaviour | developed against test doubles only | **everything**: see MT5_INTEGRATION.md "Not verified on a real terminal"; `tests/mt5_live` exists for you to run |
| Profitability of any strategy | **no evidence at all**; no real-data backtest was run | everything |

## Phases (the plan of the master prompt, section 29)

All work was done on branch `arena/8115cb79-binary-bot-1min` (base `main` at `0d4d940`).
[Pull request #1](https://github.com/heytheresaima-tech/binary-bot-1min/pull/1) (phases 1-9) was merged
into `main` on 2026-12-08 (merge commit `59ab25c`; checked through the GitHub API) after CI had passed on
its last commit. The license and the release-rehearsal workflow were delivered afterwards in
[pull request #2](https://github.com/heytheresaima-tech/binary-bot-1min/pull/2). The repository has only
the default branch `main` and no branch protection, so the branch/PR flow stands in for the
main/develop/feature layout. The GitHub connector was
unavailable in the authoring environment, so every GitHub operation used the `git` and `gh` command-line
tools.

| Phase | Content | Commit | Tests collected (cumulative) | CI |
|---|---|---|---|---|
| 0 | repository validation, research, ADRs, roadmap | this documentation set | - | - |
| 1 | foundation: scaffold, typed core, config, logging, SQLite, CI | `1ef1e13` | 69 | first run red (lint: three unused `noqa`, two unformatted files), fixed in the next push; then green |
| 3 | market processing: candle store, causal indicators and features | `b5fc992` | 120 | green |
| 2 | MetaTrader 5: discovery, connection state machine, facade, symbol mapping, data quality | `b83f3b1` | 191 | green |
| 4 | five strategies, regime classifier | `234be9c` | 257 | green |
| 5 | signal engine: ten layers, scoring, conflict resolution, publication gate | `b0055d4` | 315 | green |
| 6 | backtesting | `b08a8db` | 428 | green |
| 7a | live services: monitors, scheduler, workers, health | `73ee9a2` | 527 | green |
| 7 | PySide6 GUI, entry point, live-terminal checks | `c7b03f2` | 784 | one Ubuntu run failed on a race in the self-check, found and fixed later (see "Known issues") |
| 9 (part) | packaging, workflows, license inventory, icon | `e701ebf` | 799 | green; Windows build green |
| 8-9 | documentation, performance budget, fixes found by CI annotations | later commits of PR #1 | 846 | see "Known issues" |
| 8 | integration and performance measurement | in PR #1 | - | - |
| 9 | documentation, release preparation | PR #1, then PR #2 (license, release rehearsal, packaging script) | 886 | see PR #2 |
| 10 | final release | **not done, on hold by the owner** (see "Release readiness") | - | - |

(The phase order in the table is the order they were committed: market processing came before the MT5
layer.)

### Phase reports

Each report lists the files in the commit that introduced the phase (`git show --stat <commit>`).

**Phase 1 - foundation.** *Status:* complete. *Implemented:* hatchling packaging with exact pins and
hash-locked requirements, strict Ruff/MyPy configuration, typed domain models, validated settings
(Pydantic), structured JSON logging with redaction, SQLite persistence with migrations and uniqueness
constraints, event bus, MT5 server-clock estimator, CI. *Tests:* 69 collected; they passed in the
following green run. *Limitations:* the first push failed lint. *Next:* market processing.

**Phase 3 - market processing.** *Status:* complete. *Implemented:* candle containers and a bounded closed-
candle store, M5/M15 resampling from completed bars, causal indicators and features, sessions. *Tests:*
anti-look-ahead tests (truncation changes nothing). *Limitations:* none known beyond the global ones.

**Phase 2 - MetaTrader 5.** *Status:* complete against test doubles. *Implemented:* terminal discovery,
connection state machine with bounded backoff, thread-safe MT5 facade, lazy `MetaTrader5` import, symbol
mapping, layer-1 data quality. *Tests:* 191 cumulative, 93 % coverage at the time. *Limitations:* never
run against a real terminal; registry and process discovery run only on Windows.

**Phase 4 - strategies.** *Status:* complete. *Implemented:* five independent modules and the explainable
regime classifier. *Tests:* scenario tests per strategy, a parity test that caught an injected non-causal
z-score. *Limitations:* no evidence of an edge on real data.

**Phase 5 - signal engine.** *Status:* complete. *Implemented:* ten layers, objective conflict resolution,
transparent quality score, publication gate, deterministic ids, settlement. *Tests:* a ten-mutant check, all
killed. *Limitations:* `historical_reliability` is unavailable and left out of the score.

**Phase 6 - backtesting.** *Status:* complete. *Implemented:* causal simulator, partitions, walk-forward,
segmentation, confidence intervals, surrogates, reports, CLI. *Tests:* 428 cumulative, 96 % coverage.
*Limitations:* only synthetic sanity checks were run; a proxy settlement model.

**Phase 7 - live services and GUI.** *Status:* complete, headless-tested. *Implemented:* per-instrument
monitors, boundary scheduler, bounded workers, health, storage before publishing; the full PySide6
application, entry point, single-instance lock, self-check. *Tests:* 784 collected at the GUI commit (780
passed locally, 4 opt-in skipped), 244 GUI tests today. *Limitations:* not seen on a real Windows desktop
with scaling; no real terminal.

**Phase 8 - integration and performance.** *Status:* measured, nothing needed optimising. A single
analysis (all five real strategies, 2000-bar history, real SQLite) took p50 12-15 ms, p95 16-22 ms, max 58 ms
on a 2-vCPU sandbox over 800 consecutive minutes; the whole pipeline had 130 MB RSS and grew by 3.5 MB over
750 analyses. Against the 3000 ms publication budget that is two orders of magnitude of headroom, so the
latency that matters is the wait for MT5 to show the new candle, which the application measures and
displays rather than assumes. Start-up: the import of the GUI chain takes about 1.2 s (dominated by SciPy
and Qt); a headless self-check start and stop takes about 1.8 s. A candidate optimisation (lazy SciPy
import) was measured and rejected: `scipy.signal`, needed by the indicators, already loads what
`scipy.stats` needs. *Not measured:* Windows hardware, a real terminal, a multi-hour soak.

**Phase 9 - release preparation.** *Status:* complete. *Implemented:* documentation set, ADRs, roadmap,
third-party notices and license inventory, workflows (`ci.yml`, `windows-build.yml`, `release.yml`), the
Apache-2.0 license with `NOTICE` and PEP 639 metadata, a tested packaging script (`scripts/package_release.py`:
zip, `sha256sum`-format checksum file, refuses an archive without the executable and the license files), and a
release workflow that can be *rehearsed* from the Actions tab without publishing anything (only a pushed
version tag can reach the step that creates a release; tests prove it). *Tests:* see TESTING.md; workflow
structure, the release gate and the license are covered by `tests/unit/test_workflows.py`,
`test_package_release.py` and `test_license.py`. *Limitations:* the release workflow has never run for a real
tag (nothing was tagged, by the owner's decision). It was rehearsed on GitHub up to, but not including, the
publishing step (see the table above); the pushed-tag trigger and `gh release create` remain unexercised.
*Next:* the owner's checks, then the tag.

**Phase 10 - final release.** *Status:* **intentionally not executed.** The owner decided to hold the
release until they have run the live-terminal checks and a real-data backtest. No tag, no GitHub Release,
no published binary.

## Second directive: audit, then validation preparation (2026-12-08)

The owner asked for a read-only audit first, then fixes of genuine defects only, a Windows validation package,
diagnostics and backtest checks; no tag, no release, no overclaiming. Work is delivered as pull requests, each
merged only after green CI:

| PR | Merge commit | Content |
|---|---|---|
| [#3](https://github.com/heytheresaima-tech/binary-bot-1min/pull/3) | `24045fc` | the audit document and the MT5-binary inspection tool; fixes F2, F7, F11, F12, F15 |
| [#4](https://github.com/heytheresaima-tech/binary-bot-1min/pull/4) | `2d44bec` | build verification (bundle, native self-check), the rewritten read-only live suite rehearsed against a simulated terminal, redaction; fixes F3, F8, F17 |
| [#5](https://github.com/heytheresaima-tech/binary-bot-1min/pull/5) | `d2bb54b` | diagnostics: `--diagnose`, the exported report, the stall monitor, per-call latency; [WINDOWS_VALIDATION.md](WINDOWS_VALIDATION.md); fixes F9. Evidence: CI and Windows build green on the PR head `93d0e88` (including the first run of the diagnose step on the built executable, which has no terminal and failed clearly as designed) and again on the merge commit; 0 tags and 0 releases afterwards |
| [#6](https://github.com/heytheresaima-tech/binary-bot-1min/pull/6) | `011e406` | backtest tooling: five instruments in one command with a multiple-comparison correction, provenance and fingerprints, spread-less data, the streaming loader, the live-window parity check, `--check-data`; [REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md); fixes F4, F5, F6, F10, F19 to F24. Evidence: all nine check runs green on the PR head `4871098` (lint/types/secrets, tests on Ubuntu and Windows, the dependency audit and the Windows build, each for the push and the pull-request trigger where both ran), and again on the merge commit (CI run 48040939223, Windows build 48040939226); 0 tags and 0 releases afterwards |
| #7 (this change) | - | the connection notice when the configured terminal path is not used (F18), icons no longer left in the temp folder (F13), pinned pip, the weekly dependency audit, Dependabot for the Actions, `SECURITY.md` (F14) |

Still to come: nothing planned beyond what the owner's validation finds. Whether the MetaTrader 5 calls must move to
a separate process (F1) depends on what the owner's first report shows.

Tests at the time of this change: 1420 collected (1402 run by default, 18 opt-in live-terminal tests). The
full run on Linux, Python 3.11 (the CI matrix runs 3.12): **1401 passed, 19 skipped (the 18 live-terminal tests
and one Windows-only test), no failure, coverage 97.9 %** (CI gate: 80 %); ruff, ruff format, mypy and the
secret scan were clean. Every new unit of the backtest tooling and of the F13, F14 and F18 changes was
mutation-checked by hand (bytecode caching off); the only mutants that survive are equivalent ones. What the continuous-integration run of this pull
request shows is recorded in the pull request itself and in the table above once it has merged.

## Release readiness (section 31)

| Area | State |
|---|---|
| Repository | structure, CI, docs, ADRs in place; pull request #1 merged after green checks; license Apache-2.0 |
| Market data | **not verified**: no real terminal; `tests/mt5_live` is the way to verify |
| Analysis | implemented and tested on synthetic and constructed data; behaviour on real data unknown |
| Backtesting | implemented, with a five-instrument batch mode, provenance and a multiple-comparison correction; the owner's guide exists ([REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md)); **no real-data run** |
| GUI | implemented and interaction-tested headless; the built exe starts on a Windows runner |
| Stability | isolation and shutdown tested; flat memory over 7 simulated hours; **no real-terminal soak** |
| Release | pipeline exists; its Windows build is verified on a runner; a rehearsal run is possible; **on hold by the owner - nothing is tagged or published** |
| Validation package | the owner's checklist [WINDOWS_VALIDATION.md](WINDOWS_VALIDATION.md) and the diagnostics report exist; **nobody has run them on a real PC yet** |

Because the market-data and real-backtest items are open, the project stays in release-candidate state: a
pre-release tag (`v0.1.0-rc.1`) is the most that is justified, and the owner has chosen to hold even that
until they have run the checks in the roadmap.

## Known issues and open decisions

* **Flaky Ubuntu CI runs (explained and fixed).** The Ubuntu test job failed on commits `c7b03f2` and
  `f2945ac` and passed on others with the same code. The job logs could not be read from the sandbox, so CI
  was changed to write failing test names as annotations; the second failure named the test:
  `test_the_self_check_notes_that_a_missing_terminal_proves_nothing_about_mt5`. Cause: the headless
  self-check reported the connection state as soon as the engine said "started", while the terminal search
  was still running, so on a slow machine the report said DISCOVERING instead of ERROR. This was a real race
  in `--self-check` (it could also have shown a transient state in the Windows build report); the check now
  waits for the connection to settle, with two regression tests.
* **A different, once-seen local timeout** (`test_the_pool_is_bounded`, before the fixture change described
  in TESTING.md) has not recurred in 8 further runs of the GUI suite under CPU contention, but its cause is
  not proven; a related, reproducible hazard (a Python-owned widget collected on a worker thread crashes Qt)
  was fixed in the test fixtures.
* **Open audit findings** (see [AUDIT_2026-12-08.md](AUDIT_2026-12-08.md)): the MT5 calls very probably hold
  the GIL (F1; the diagnostics now measure it) and `main` has no branch protection (F16, an owner action).
  Everything else on the list is fixed; what remains unknown can only be settled on the owner's machine:
  whether the application's live window decides like the backtest on real data (the parity check in every
  report measures it), and every real-terminal behaviour in [WINDOWS_VALIDATION.md](WINDOWS_VALIDATION.md).
* The copyright line in `NOTICE` is the owner's GitHub account name. If a legal name or a company should
  appear instead, that is a one-line change (ADR 0010).
* Two parts of the release workflow have never run: the trigger on a pushed tag and the `gh release create`
  step (the rest was rehearsed, see above). Rehearse again on `main` right before tagging (Actions,
  "Release", "Run workflow"). If the first real tag fails at the publishing step, look at the Releases page:
  delete any partial release and the tag, fix the cause, and tag again.
* The executable is unsigned.
* Local development used Python 3.11 only ([ADR 0001](adr/0001-python-version-and-verification.md)).
* GitHub Actions job logs and artifacts are not reachable from the authoring sandbox; build results were
  read from step conclusions and check-run annotations.
