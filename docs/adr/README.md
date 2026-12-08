# Architecture decision records

Short records of the decisions that shape this project: the context, the decision and what follows
from it. A decision is never edited away; when it changes, a new record supersedes the old one.

| # | Decision | Status |
|---|----------|--------|
| [0001](0001-python-version-and-verification.md) | Python 3.12+ is the target; the development sandbox had only 3.11 | Accepted |
| [0002](0002-layered-architecture.md) | Layered packages with a mechanically enforced dependency rule | Accepted |
| [0003](0003-mt5-server-clock.md) | MT5 times are broker server time; the offset is measured, never assumed | Accepted |
| [0004](0004-proxy-settlement.md) | Outcomes are a labelled proxy; no claims about any trading platform | Accepted |
| [0005](0005-score-is-not-a-probability.md) | The Signal Quality Score is not a win probability | Accepted |
| [0006](0006-sqlite-persistence.md) | SQLite in WAL mode with uniqueness enforced by the database | Accepted |
| [0007](0007-pyside6-and-one-folder-build.md) | PySide6 and a PyInstaller one-folder build | Accepted |
| [0008](0008-dependency-pinning.md) | Exact pins plus hash-locked, per-platform requirement files | Accepted |
| [0009](0009-manual-assistance-only.md) | Manual trading assistance only: no execution, no platform automation | Accepted |
| [0010](0010-apache-license.md) | The project is licensed under Apache-2.0 | Accepted |
