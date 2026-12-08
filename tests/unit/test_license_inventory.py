"""The license inventory shipped with the build, and the gate that keeps copyleft out of the closure."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "license_inventory.py"

#: Licenses that may be combined with a closed-source product without further obligations
#: beyond including the notice.
PERMISSIVE = re.compile(r"\b(MIT|BSD|Apache|PSF|Python|Zlib|0BSD|ISC|HPND)\b", re.IGNORECASE)
#: Dual-licensed LGPL-3.0 / GPL: used under the LGPL by dynamic linking in a one-folder build
#: (docs/adr/0007-pyside6-and-one-folder-build.md, THIRD_PARTY_NOTICES.md).
LGPL_ALLOWED = {"pyside6-essentials", "shiboken6"}
DEVELOPMENT_TOOLS = {
    "pytest",
    "pytest-cov",
    "pytest-qt",
    "ruff",
    "mypy",
    "pyinstaller",
    "pip-audit",
}


@pytest.fixture(scope="module")
def inventory() -> ModuleType:
    spec = importlib.util.spec_from_file_location("license_inventory", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_closure_contains_the_runtime_libraries_and_no_development_tools(
    inventory: ModuleType,
) -> None:
    found = inventory.closure(inventory.runtime_requirements())
    assert {"numpy", "scipy", "pydantic", "psutil", "pyside6-essentials", "shiboken6"} <= set(found)
    assert not DEVELOPMENT_TOOLS & set(found)


def test_every_runtime_package_declares_a_license(inventory: ModuleType) -> None:
    found = inventory.closure(inventory.runtime_requirements())
    undeclared = [n for n, dist in found.items() if inventory.license_of(dist) == "UNKNOWN"]
    assert undeclared == []


def test_nothing_but_the_lgpl_dual_licensed_qt_bindings_is_copyleft(inventory: ModuleType) -> None:
    found = inventory.closure(inventory.runtime_requirements())
    restricted = {
        name: inventory.license_of(dist)
        for name, dist in found.items()
        if name not in LGPL_ALLOWED and not PERMISSIVE.search(inventory.license_of(dist))
    }
    assert restricted == {}, f"review these licenses before shipping: {restricted}"
    for name in LGPL_ALLOWED & set(found):
        assert "LGPL" in inventory.license_of(found[name])  # usable under the LGPL, not GPL-only


def test_the_rendered_inventory_lists_every_package_and_carries_the_license_texts(
    inventory: ModuleType,
) -> None:
    found = inventory.closure(inventory.runtime_requirements())
    text = inventory.render(found)
    for dist in found.values():
        assert dist.metadata["Name"] in text
    assert "Permission is hereby granted" in text  # an MIT text was included
    assert text.endswith("\n")


def test_the_script_writes_the_file_and_the_pinned_runtime_dependencies_are_the_ones_read(
    inventory: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "THIRD_PARTY_LICENSES.txt"
    assert inventory.main(["license_inventory", str(target)]) == 0
    assert target.read_text(encoding="utf-8").startswith("THIRD-PARTY LICENSES")
    assert "wrote" in capsys.readouterr().out
    names = {r.name.lower() for r in inventory.runtime_requirements()}
    assert {"numpy", "scipy", "pydantic", "psutil", "pyside6-essentials"} <= names
    assert "pyqtgraph" not in names  # no unused dependency is shipped
