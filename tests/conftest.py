from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

# Headless Qt for every test run (CI and developer machines without a display).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from fixtures.clocks import ManualClock


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-mt5-live",
        action="store_true",
        default=False,
        help="run tests that need a real Windows MetaTrader 5 terminal",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-mt5-live"):
        return
    skip = pytest.mark.skip(reason="needs a real MT5 terminal on Windows (use --run-mt5-live)")
    for item in items:
        if "mt5_live" in item.keywords:
            item.add_marker(skip)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """On GitHub Actions every failure also becomes an annotation on the check run.

    Annotations are readable through the API; the raw job log is not always reachable by tooling, so a
    red build would otherwise not say which test failed.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true" or not report.failed:
        return
    lines = [line for line in report.longreprtext.strip().splitlines() if line.strip()]
    message = f"{report.nodeid} ({report.when}): {' | '.join(lines[-3:])}"[:700]
    message = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"\n::error title=pytest failure::{message}", file=sys.__stdout__, flush=True)


@pytest.fixture
def manual_clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.sqlite3")
    apply_migrations(database)
    yield database
    database.close()
