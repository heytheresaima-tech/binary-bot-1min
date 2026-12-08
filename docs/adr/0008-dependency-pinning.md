# 0008 - Exact pins plus hash-locked, per-platform requirement files

## Context
A signal tool must be reproducible, and supply-chain surprises are unacceptable in a product that
installs on a user's trading machine.

## Decision
* Production dependencies are pinned exactly in `pyproject.toml`.
* `scripts/lock_dependencies.py` produces hash-locked requirement files for Windows and Linux on CPython
  3.12 with `uv pip compile`. CI installs from them with `--require-hashes`.
* `uv lock` could not be used in the authoring sandbox (it needs a Python 3.12 download), which is why
  the lock files are requirement files rather than `uv.lock`.
* A dependency audit (`pip-audit`) runs in CI; GitHub Actions are pinned to commit SHAs with minimal
  permissions.

## Consequences
* Updating a dependency is a deliberate change: edit the pin, re-run the lock script, run the tests.
* The Linux lock file exists to run CI; the product itself is a Windows application.
