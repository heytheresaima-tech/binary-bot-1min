# Security policy

## What this software is, and what it is not

Binary Bot 1 Min is a **local desktop application** for manual signal analysis. It has no server, no
accounts and no cloud component. It opens no network port and makes no network connection of its own: it
reads market data from the MetaTrader 5 terminal installed on the same PC and writes its own files under
`%LOCALAPPDATA%\BinaryBot1Min`. It never asks for, stores or logs a broker login or password (you log in inside
MetaTrader 5), it never places orders and it never talks to a broker or a trading platform.

So the realistic security problems are: a vulnerable dependency; a flaw in how the application handles a file
it reads (a CSV for a backtest, its own settings or database); information ending up in a log or a diagnostics
report; or a weakness in how releases are built and published.

## Supported versions

There is **no released version yet**: the project is a release candidate whose release the owner has put on
hold. Only the current `main` branch is supported, and fixes go there. When releases exist, this section will
say which ones receive fixes.

## Reporting a vulnerability

Please do **not** open a public issue for a vulnerability.

Use GitHub's private reporting: on the repository page choose **Security**, then **Report a vulnerability**.
(The repository owner has to switch *Private vulnerability reporting* on under Settings, Code security. If you
do not see the button, open a public issue that says only "security contact please", with no details, and the
owner will arrange a private channel.)

Tell us what you found, how to reproduce it, which version or commit it affects and what you think the impact
is. Please do not attach real account data, passwords or a real diagnostics report from your PC without
checking it first (the reports replace your Windows user and computer name, but read them before you share them).

This is a one-owner project without a security team: you will get an answer as soon as the owner can give one,
and there is no guaranteed response time.

## What the project already does

* **Dependencies** are locked with hashes for two platforms and installed with `--require-hashes`. `pip-audit`
  runs on every push and pull request and **every Monday** (`.github/workflows/dependency-audit.yml`); a failed
  run is the notification. The locks are re-made by hand (`scripts/lock_dependencies.py`) when the audit reports a
  vulnerable version.
* **Build and release.** Third-party GitHub Actions are pinned to a commit, and Dependabot proposes updates to
  them. Workflows are read-only; the only job that can write (publishing a release) can only be reached by a
  pushed version tag. `scripts/check_no_secrets.py` scans the tracked files in CI.
* **No trading surface.** A test limits the application to an allow-list of read-only MetaTrader 5 functions and
  forbids every order, position and account function and any use of a login or password.
* **Private data.** Logs redact credentials. Diagnostics reports never contain account data and replace the
  Windows user name and computer name.

## Out of scope

Vulnerabilities in MetaTrader 5, in a broker or in a trading platform; a PC that is already compromised;
Windows SmartScreen warnings for the executable (it is not code-signed, see the README); problems that need the
victim to run a modified copy of the program; scanner output without a demonstrated impact.
