"""The dependency rule between the packages, enforced mechanically (docs/ARCHITECTURE.md).

Inner packages never import outer ones: the domain (``core``), the pure market/strategy/engine logic and
the configuration know nothing about SQLite, MetaTrader 5, threads or Qt. A change that breaks the rule
fails here instead of surfacing later as a circular import or an untestable module.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "binary_bot"

#: package -> the other binary_bot packages it may import (nothing else).
ALLOWED: dict[str, set[str]] = {
    "core": set(),
    "configuration": {"core"},
    "application": {"core"},
    "market": {"configuration", "core"},
    "strategies": {"configuration", "core", "market"},
    "signal_engine": {"configuration", "core", "market", "strategies"},
    "infrastructure": {"configuration", "core", "market"},
    # Exportable reports: pure formatting and measurements; reads the plain data of the layers below.
    "diagnostics": {"configuration", "core", "infrastructure", "market"},
    "backtesting": {
        "configuration",
        "core",
        "infrastructure",
        "market",
        "signal_engine",
        "strategies",
    },
    "services": {
        "application",
        "configuration",
        "core",
        "diagnostics",
        "infrastructure",
        "market",
        "signal_engine",
        "strategies",
    },
    # The GUI reaches the engine only through the LiveEngine protocol (gui/app_context.py), never
    # through ``services``; it reads stored data through the repositories. It may build and write the
    # exportable diagnostics report (a pure function of the plain data the engine hands over).
    "gui": {
        "application",
        "backtesting",
        "configuration",
        "core",
        "diagnostics",
        "infrastructure",
        "market",
        "signal_engine",
    },
}
#: The composition root wires everything together.
ROOT_MODULES = {"main", "__init__", "__main__"}


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names: list[str] = []
        if isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        for name in names:
            parts = name.split(".")
            if parts[0] == "binary_bot" and len(parts) > 1:
                found.add(parts[1])
    return found


def _package_dependencies() -> dict[str, dict[str, list[str]]]:
    """package -> imported package -> the files that import it."""
    result: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC)
        package = relative.parts[0] if len(relative.parts) > 1 else relative.stem
        for imported in _imports(path):
            if imported != package:
                result[package][imported].append(str(relative))
    return result


def test_every_package_is_covered_by_the_rule() -> None:
    packages = {p.name for p in SRC.iterdir() if p.is_dir() and not p.name.startswith("__")}
    assert packages == set(ALLOWED), "a package was added or removed: update the dependency rule"
    stray = {
        p.stem for p in SRC.glob("*.py") if p.stem not in ROOT_MODULES
    }  # loose modules belong in a package
    assert stray == set()


@pytest.mark.parametrize("package", sorted(ALLOWED))
def test_a_package_imports_only_what_the_rule_allows(package: str) -> None:
    dependencies = _package_dependencies().get(package, {})
    illegal = {
        imported: files
        for imported, files in dependencies.items()
        if imported not in ALLOWED[package]
    }
    assert not illegal, f"{package} must not import {sorted(illegal)}; offending files: {illegal}"


def test_the_gui_never_imports_the_live_services_directly() -> None:
    """Qt code talks to the engine through a protocol, so the GUI can be tested without the engine."""
    assert "services" not in _package_dependencies().get("gui", {})


def test_the_pure_layers_do_not_know_about_qt_sqlite_or_metatrader() -> None:
    forbidden = {"PySide6", "sqlite3", "MetaTrader5"}
    offenders: list[str] = []
    for package in (
        "core",
        "configuration",
        "market",
        "strategies",
        "signal_engine",
        "application",
    ):
        for path in (SRC / package).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                modules: list[str] = []
                if isinstance(node, ast.ImportFrom) and node.module:
                    modules.append(node.module)
                elif isinstance(node, ast.Import):
                    modules.extend(alias.name for alias in node.names)
                offenders.extend(
                    f"{path.relative_to(SRC)} imports {m}"
                    for m in modules
                    if m.split(".")[0] in forbidden
                )
    assert offenders == []
