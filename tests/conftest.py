from __future__ import annotations

import os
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


@pytest.fixture
def manual_clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "test.sqlite3")
    apply_migrations(database)
    yield database
    database.close()
