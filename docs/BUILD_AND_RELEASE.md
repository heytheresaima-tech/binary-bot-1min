# Build and release

## What a build is

`packaging/binary_bot.spec` describes a **one-folder, windowed PyInstaller build** (no UPX): the
executable `BinaryBot1Min.exe` next to an `_internal` folder holding the interpreter, the libraries and the
Qt files. One-folder was chosen over one-file because the Qt libraries stay separate files (simpler LGPL
compliance), start-up unpacks nothing to a temporary folder, and antivirus products like self-extracting
executables less. See [ADR 0007](adr/0007-pyside6-and-one-folder-build.md).

MetaTrader 5 is **not** bundled. The `MetaTrader5` package is bundled (it is imported by name at run time,
so the spec collects it explicitly) and the user installs the terminal separately.

Build locally on Windows (Python 3.12):

```
python -m pip install --require-hashes -r requirements/lock-windows-py312.txt
python -m pip install --no-deps -e .
python scripts/make_icon.py assets/binary_bot.ico
python scripts/license_inventory.py THIRD_PARTY_LICENSES.txt
pyinstaller packaging/binary_bot.spec --noconfirm --clean
copy LICENSE NOTICE THIRD_PARTY_LICENSES.txt THIRD_PARTY_NOTICES.md dist\BinaryBot1Min\
dist\BinaryBot1Min\BinaryBot1Min.exe --self-check --self-check-output self-check.json
python scripts/package_release.py dist/BinaryBot1Min 0.1.0
```

`scripts/package_release.py` writes `BinaryBot1Min-<version>-win64.zip` and a `.sha256` file in the format
`sha256sum --check` reads (LF line ending; a CRLF file would fail that check on Linux). It exits with an error,
and writes no checksum, if the archive lacks the executable, `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` or
`THIRD_PARTY_LICENSES.txt`.

## The self-check

`BinaryBot1Min.exe --self-check [--self-check-output FILE]` starts the real application headless in a
scratch data folder (that is deleted again), waits for the engine to come up and for the MetaTrader 5
connection to settle (connected, or an error that needs the user; up to 15 s), closes the window, waits for
the engine to stop, and writes a JSON report. It succeeds only if the window was created, the engine
started, the shutdown was clean and the engine stopped, and (in a Windows build) the `MetaTrader5` package
is importable. It **never launches a terminal** (`auto_launch` is off in the scratch settings) and never
touches your settings. A missing terminal is reported as a note, not as a failure: a build server has none.
Exit codes: 0 ok, 1 failed, 2 usage error, 3 another instance is running.

The executable is a windowed program, so it has no console; the report goes to the `--self-check-output`
file.

`--self-check-platform {offscreen,native}` chooses the Qt platform. `offscreen` (default) needs no display.
**`native` uses the real windowing system**; on Windows this loads `qwindows.dll`, the plugin every user's window
depends on, and the check fails unless Qt really reports the `windows` platform. The report also states the
Qt and PySide6 versions, the platform plugins present in the build, whether the program is frozen, where it
lives, where a normal start would keep its data (`%LOCALAPPDATA%\BinaryBot1Min`, outside the installation
folder, which the check demands), the working folder, and how long start-up and shut-down took. Paths have the
Windows user name replaced by `<user>`, so a report can be shared. A successful self-check is **not** a
real-terminal validation: it proves the program starts and stops cleanly, nothing more.

### The diagnostics run

`BinaryBot1Min.exe --diagnose` (see [MT5_INTEGRATION.md](MT5_INTEGRATION.md), "The diagnostics report") observes
MetaTrader 5 for a while without a window and writes a JSON and a text report; it is how an owner shows how the
data path behaves on their PC. The Windows build runs it on the **built** executable on a runner that has no
terminal, where the correct outcome is exit code 1 and a report that says plainly "No MetaTrader 5 terminal
found", names the failed terminal check, was produced by the frozen executable, keeps its data outside the
installation folder and contains no account name. That proves the diagnostics path works in the frozen build and
fails clearly; it proves nothing about a terminal.

### What the build verifies before it zips anything

`windows-build.yml` runs, in this order, on the unpacked one-folder build: `scripts/verify_bundle.py` (the
executable, the Python runtime, Qt's core libraries, the `platforms` plugins `qwindows.dll` and
`qoffscreen.dll`, the MetaTrader5 extension, NumPy and SciPy compiled modules and the license files must all be
present; it records an inventory and a SHA-256 manifest of every file); then three runs of the built
executable, each started from an **empty working folder** that must still be empty afterwards: the offscreen
self-check, the native self-check and the diagnostics run; and finally a comparison with the manifest: **the
bundle must be byte-identical after the program ran** (it never writes into its own installation folder). Only
then is the archive made. The inventory, both self-check reports and the diagnostics report (JSON and text) are
kept as artifacts of the run.

## Workflows (`.github/workflows`)

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yml` | every push and pull request | lint, format, strict types, secret scan (Ubuntu); the full test suite with coverage gate (Ubuntu and Windows, Python 3.12); dependency audit |
| `dependency-audit.yml` | every Monday 04:23 UTC and "Run workflow" | `pip-audit` of both lock files (read-only; a failed run is the notification) |
| `windows-build.yml` | pushes that touch the source, packaging, locks, license files or the workflow; also called by `release.yml` | builds the one-folder app on `windows-latest`, **starts the built executable with `--self-check` and `--diagnose`**, zips it with `scripts/package_release.py`, re-checks the SHA-256 file with `sha256sum --check`, uploads `windows-build` (zip, checksum, `self-check.json`, `diagnose-report.json` and `.txt`); the text of the executable's diagnostics report (no terminal on the runner) is also published as an annotation, the one kind of run output that can be read without the log archive |
| `release.yml` | a pushed tag `vX.Y.Z` or `vX.Y.Z-rc.N` (publishes), or "Run workflow" (rehearsal, publishes nothing) | checks the tag against `pyproject.toml` and `CHANGELOG.md`, runs `ci.yml` and `windows-build.yml` on that commit, extracts the release notes from the changelog and, only for a pushed tag and only if everything passed, publishes the GitHub Release with the zip, checksum and self-check report (a tag with a suffix is a **pre-release**) |

All actions are pinned to commit SHAs (Dependabot, `.github/dependabot.yml`, proposes updates for them) and each
job requests the minimum permissions (`contents: read`; only the `publish` job, which exists only for a pushed
tag, has `contents: write`). Dependencies come from the hash-locked requirement files
([ADR 0008](adr/0008-dependency-pinning.md)); `pip` itself is pinned too (`pip==26.3` in every workflow, one
version, enforced by a test), and Python dependencies are deliberately not managed by Dependabot because a bot
cannot re-lock two platforms consistently: the weekly audit tells you when to re-lock with
`scripts/lock_dependencies.py`. The reporting policy is [SECURITY.md](../SECURITY.md).

## Versioning

Semantic versioning. The version is written in `pyproject.toml` and in `src/binary_bot/__init__.py`; a unit
test (`tests/unit/test_version.py`) fails if they differ or if `CHANGELOG.md` lacks a section for it.
Tags are `vX.Y.Z`; release candidates are `vX.Y.Z-rc.N`.

## Rehearsing a release (publishes nothing)

On GitHub: **Actions, Release, Run workflow**, choose the branch (normally `main`) and type the tag you intend
to use (for example `v0.1.0-rc.1`), or from a terminal:

```
gh workflow run release.yml --ref main -f rehearsal_tag=v0.1.0-rc.1
```

It runs the same tag check, the full tests, the Windows build with the self-check, the checksum verification
on Linux of the file that Windows produced, and the release-notes extraction. It ends in a **read-only** job
that prints the notes and the list of files that would be attached into the run summary. No tag is created and
no release is made: the only job that can write to the repository (`publish`) is skipped unless the run was
started by a pushed tag, and tests (`tests/unit/test_workflows.py`) enforce this. What a rehearsal cannot show
is the last step, `gh release create`, and the trigger by a pushed tag: neither has been run, because nothing
has been tagged. (A rehearsal of this workflow, up to the publishing step, passed on 2026-12-08; see
[PROJECT_STATUS.md](PROJECT_STATUS.md).)

## Making a release

The current state is documented in [PROJECT_STATUS.md](PROJECT_STATUS.md): the owner has put the release on
hold until the checks below have been done on their own machine.

1. Work through [WINDOWS_VALIDATION.md](WINDOWS_VALIDATION.md) on a Windows PC with a logged-in MetaTrader 5
   terminal (it includes `pytest tests/mt5_live --run-mt5-live -s` and `BinaryBot1Min.exe --diagnose`), and run a
   backtest on real M1 data for the five pairs, following
   [REAL_DATA_BACKTEST.md](REAL_DATA_BACKTEST.md) (`binary-bot-backtest --pair EURUSD=... --out reports`). Read the
   results honestly ([ROADMAP.md](ROADMAP.md)).
2. Make sure `main` is green (CI and the Windows build) and that `CHANGELOG.md` has a section
   `## [X.Y.Z] - date` that states the limitations honestly. Check the version in `pyproject.toml`.
3. Rehearse (above).
4. Tag the commit on `main` and push the tag: `git tag -a vX.Y.Z -m "..."` then `git push origin vX.Y.Z`
   (for a release candidate `vX.Y.Z-rc.N`). The release workflow creates the GitHub Release itself, and only
   after the tests and the Windows build have passed. Do not create the release by hand first: it would be
   published before those checks have run.
5. Verify the published files: `sha256sum --check BinaryBot1Min-X.Y.Z-win64.zip.sha256`.

### What a green release does and does not prove

It proves that the tests passed on Ubuntu and Windows with Python 3.12, and that the executable that was
built started, showed its window and stopped cleanly on a clean Windows machine with the `MetaTrader5`
package importable. It does **not** prove that the application works against a real MetaTrader 5 terminal
(none is installed on the runner), that the signals have any edge, or that the file is trusted by Windows
SmartScreen (it is not code-signed). Until the checks in [MT5_INTEGRATION.md](MT5_INTEGRATION.md) have been
run on a real terminal and a backtest on real data has been reviewed, releases should be published as
pre-releases (release candidates).
