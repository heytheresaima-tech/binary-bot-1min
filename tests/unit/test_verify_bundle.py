"""The bundle verification script: required files, inventory, and "the bundle was not modified by running it"."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_bundle.py"


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_bundle", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def put(root: Path, relative: str, content: bytes = b"x") -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A stand-in for the PyInstaller output folder (test double: the real one is built on Windows)."""
    root = tmp_path / "BinaryBot1Min"
    for name in (
        "BinaryBot1Min.exe",
        "LICENSE",
        "NOTICE",
        "THIRD_PARTY_NOTICES.md",
        "THIRD_PARTY_LICENSES.txt",
    ):
        put(root, name)
    put(root, "_internal/python312.dll")
    for dll in ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll"):
        put(root, f"_internal/PySide6/{dll}")
    for plugin in ("qwindows.dll", "qoffscreen.dll", "qminimal.dll"):
        put(root, f"_internal/PySide6/plugins/platforms/{plugin}")
    put(root, "_internal/PySide6/plugins/imageformats/qico.dll")
    put(root, "_internal/MetaTrader5/_core.cp312-win_amd64.pyd")
    put(root, "_internal/numpy/_core/_multiarray_umath.cp312-win_amd64.pyd")
    put(root, "_internal/scipy/special/_ufuncs.cp312-win_amd64.pyd")
    return root


def test_a_complete_bundle_has_nothing_missing(tool: ModuleType, bundle: Path) -> None:
    assert tool.missing_requirements(bundle) == []


@pytest.mark.parametrize(
    ("remove", "needle"),
    [
        ("_internal/PySide6/plugins/platforms/qwindows.dll", "qwindows"),
        ("_internal/PySide6/plugins/platforms/qoffscreen.dll", "qoffscreen"),
        ("_internal/PySide6/Qt6Widgets.dll", "Qt6Widgets"),
        ("_internal/MetaTrader5/_core.cp312-win_amd64.pyd", "MetaTrader5"),
        ("_internal/numpy/_core/_multiarray_umath.cp312-win_amd64.pyd", "NumPy"),
        ("_internal/scipy/special/_ufuncs.cp312-win_amd64.pyd", "SciPy"),
        ("_internal/python312.dll", "Python runtime"),
        ("BinaryBot1Min.exe", "BinaryBot1Min.exe"),
        ("NOTICE", "NOTICE"),
        ("THIRD_PARTY_LICENSES.txt", "THIRD_PARTY_LICENSES"),
    ],
)
def test_every_required_part_is_reported_when_it_is_missing(
    tool: ModuleType, bundle: Path, remove: str, needle: str
) -> None:
    (bundle / remove).unlink()
    problems = tool.missing_requirements(bundle)
    assert len(problems) == 1 and needle in problems[0]


def test_a_platform_plugin_outside_a_platforms_folder_does_not_count(
    tool: ModuleType, bundle: Path
) -> None:
    """qwindows.dll in the wrong place is not found by Qt, so it must not satisfy the check."""
    (bundle / "_internal/PySide6/plugins/platforms/qwindows.dll").unlink()
    put(bundle, "_internal/somewhere/qwindows.dll")
    assert any("qwindows" in p for p in tool.missing_requirements(bundle))


def test_the_inventory_lists_plugins_and_sizes(tool: ModuleType, bundle: Path) -> None:
    info = tool.inventory(bundle)
    assert info["file_count"] == sum(1 for p in bundle.rglob("*") if p.is_file())
    assert info["qt_plugins"]["platforms"] == ["qminimal", "qoffscreen", "qwindows"]
    assert info["qt_plugins"]["imageformats"] == ["qico"]
    assert info["total_bytes"] > 0 and info["metatrader5_core"] == ["_core.cp312-win_amd64.pyd"]


def test_a_manifest_detects_added_removed_and_modified_files(
    tool: ModuleType, bundle: Path
) -> None:
    before = tool.manifest(bundle)
    assert tool.diff_manifests(before, tool.manifest(bundle)) == {
        "added": [],
        "removed": [],
        "modified": [],
    }
    put(bundle, "binary_bot.sqlite3")  # something the application wrote next to itself
    (bundle / "NOTICE").unlink()
    put(bundle, "LICENSE", b"changed")
    diff = tool.diff_manifests(before, tool.manifest(bundle))
    assert diff == {"added": ["binary_bot.sqlite3"], "removed": ["NOTICE"], "modified": ["LICENSE"]}


def test_manifest_paths_use_forward_slashes(tool: ModuleType, bundle: Path) -> None:
    assert "_internal/PySide6/plugins/platforms/qwindows.dll" in tool.manifest(bundle)


def test_main_writes_the_inventory_and_a_manifest_and_succeeds(
    tool: ModuleType, bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inventory, manifest = tmp_path / "inv.json", tmp_path / "before.json"
    code = tool.main(
        [
            "verify_bundle",
            str(bundle),
            "--inventory",
            str(inventory),
            "--write-manifest",
            str(manifest),
        ]
    )
    assert code == 0
    assert json.loads(inventory.read_text(encoding="utf-8"))["qt_plugins"]["platforms"]
    assert "qwindows" in capsys.readouterr().out
    assert tool.main(["verify_bundle", str(bundle), "--compare", str(manifest)]) == 0


def test_main_fails_on_a_missing_part_and_on_a_modified_bundle(
    tool: ModuleType, bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = tmp_path / "before.json"
    assert tool.main(["verify_bundle", str(bundle), "--write-manifest", str(manifest)]) == 0
    put(bundle, "left_behind.log")
    assert tool.main(["verify_bundle", str(bundle), "--compare", str(manifest)]) == 1
    assert "left_behind.log" in capsys.readouterr().err
    (bundle / "_internal/PySide6/plugins/platforms/qwindows.dll").unlink()
    assert tool.main(["verify_bundle", str(bundle)]) == 1
    assert "qwindows" in capsys.readouterr().err


def test_main_reports_usage_errors(
    tool: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert tool.main(["verify_bundle"]) == 2
    assert tool.main(["verify_bundle", str(tmp_path / "nothing")]) == 2
    assert "usage" in capsys.readouterr().err.lower()
