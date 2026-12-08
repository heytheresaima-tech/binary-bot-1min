# 0001 - Python 3.12+ is the target; the development sandbox had only 3.11

## Context
The product targets Python 3.12 or newer (`requires-python = ">=3.12"`, CI and the Windows build use
3.12). The sandbox in which the code was written could not obtain 3.12: only Python 3.11.2 was installed
and the interpreter downloads (python-build-standalone, Debian mirrors) were unreachable. PyPI and the
GitHub API were reachable.

## Decision
* Keep the 3.12+ target; do not lower `requires-python` to fit the sandbox.
* Develop and run the test-suite locally on 3.11.2 with `pytest`'s `pythonpath` (the package is not
  installed, because pip refuses to install a 3.12-only project on 3.11).
* Treat the GitHub Actions run on 3.12 (Ubuntu and Windows) as the authoritative verification. A phase is
  reported as verified only when that run is green.
* Avoid syntax and library features that exist only on 3.12 where a plain equivalent is available
  (for example generic methods are written with `TypeVar`).

## Consequences
* Local results are necessary but not sufficient: a green local run says nothing about 3.12-only
  behaviour. CI covers that gap.
* Python 3.13 and later are untested.
* The lock files are generated for CPython 3.12 (`requirements/lock-*-py312.txt`), not for the sandbox
  interpreter.
