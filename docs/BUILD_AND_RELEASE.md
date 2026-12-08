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
dist\BinaryBot1Min\BinaryBot1Min.exe --self-check --self-check-output self-check.json
```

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

## Workflows (`.github/workflows`)

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yml` | every push and pull request | lint, format, strict types, secret scan (Ubuntu); the full test suite with coverage gate (Ubuntu and Windows, Python 3.12); dependency audit |
| `windows-build.yml` | pushes that touch the source, packaging, locks or the workflow; also called by `release.yml` | builds the one-folder app on `windows-latest`, **starts the built executable with `--self-check`**, zips it, writes a SHA-256 file, uploads `windows-build` (zip, checksum, `self-check.json`) |
| `release.yml` | a tag `vX.Y.Z` or `vX.Y.Z-rc.N` | checks the tag against `pyproject.toml` and `CHANGELOG.md`, runs `ci.yml` and `windows-build.yml` on the tagged commit, and only if both pass publishes the GitHub Release with the zip and checksum (a tag with a suffix is a **pre-release**) |

All actions are pinned to commit SHAs and each job requests the minimum permissions (`contents: read`;
only the publish job has `contents: write`). Dependencies come from the hash-locked requirement files
([ADR 0008](adr/0008-dependency-pinning.md)).

## Versioning

Semantic versioning. The version is written in `pyproject.toml` and in `src/binary_bot/__init__.py`; a unit
test (`tests/unit/test_version.py`) fails if they differ or if `CHANGELOG.md` lacks a section for it.
Tags are `vX.Y.Z`; release candidates are `vX.Y.Z-rc.N`.

## Making a release

1. Make sure `main` is green (CI and the Windows build) and that `CHANGELOG.md` has a section
   `## [X.Y.Z] - date` that states the limitations honestly.
2. Check the version in `pyproject.toml`.
3. Tag the commit on `main` and push the tag: `git tag -a vX.Y.Z -m "..."` then `git push origin vX.Y.Z`
   (for a release candidate `vX.Y.Z-rc.N`). The release workflow creates the GitHub Release itself, and only
   after the tests and the Windows build have passed. Do not create the release by hand first: it would be
   published before those checks have run.
4. Verify the published files: `sha256sum --check BinaryBot1Min-X.Y.Z-win64.zip.sha256`.

### What a green release does and does not prove

It proves that the tests passed on Ubuntu and Windows with Python 3.12, and that the executable that was
built started, showed its window and stopped cleanly on a clean Windows machine with the `MetaTrader5`
package importable. It does **not** prove that the application works against a real MetaTrader 5 terminal
(none is installed on the runner), that the signals have any edge, or that the file is trusted by Windows
SmartScreen (it is not code-signed). Until the checks in [MT5_INTEGRATION.md](MT5_INTEGRATION.md) have been
run on a real terminal and a backtest on real data has been reviewed, releases should be published as
pre-releases (release candidates).
