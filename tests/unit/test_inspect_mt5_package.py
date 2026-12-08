"""The maintainer tool that inspects the real MetaTrader5 binary: logic, and sync with the adapter."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "inspect_mt5_package.py"
API_SOURCE = ROOT / "src" / "binary_bot" / "infrastructure" / "mt5" / "api.py"


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("inspect_mt5_package", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_binary(
    tool: ModuleType, *, drop: tuple[str, ...] = (), extra: tuple[str, ...] = ()
) -> bytes:
    names = {n for group in tool.ADAPTER_NAMES.values() for n in group} - set(drop)
    chunks = [n.encode() for n in sorted(names)] + [e.encode() for e in extra]
    return b"MZ\x90\x00" + b"\x00".join(chunks) + b"\x00PyArg_ParseTuple\x00PyTuple_New\x00"


def test_a_binary_with_every_adapter_name_and_no_gil_release_is_reported_as_such(
    tool: ModuleType,
) -> None:
    result = tool.analyse(fake_binary(tool))
    assert result["missing_adapter_names"] == {}
    assert result["gil_release_imports"] == []
    assert result["python_api_imports"] == 2


def test_a_missing_adapter_name_is_found_and_grouped(tool: ModuleType) -> None:
    result = tool.analyse(fake_binary(tool, drop=("maxbars", "currency_base")))
    assert result["missing_adapter_names"] == {
        "terminal_info fields": ["maxbars"],
        "symbol_info fields": ["currency_base"],
    }


def test_gil_release_imports_are_detected(tool: ModuleType) -> None:
    result = tool.analyse(fake_binary(tool, extra=("PyEval_SaveThread", "PyEval_RestoreThread")))
    assert result["gil_release_imports"] == ["PyEval_SaveThread", "PyEval_RestoreThread"]


def test_the_tools_name_list_matches_what_the_adapter_really_uses(tool: ModuleType) -> None:
    """If api.py starts using another MT5 function or attribute, this list (and the check) must follow."""
    source = API_SOURCE.read_text(encoding="utf-8")
    used_functions = set(re.findall(r'_call\("([a-z_]+)"', source))
    used_functions |= {"initialize", "shutdown", "last_error"}
    assert used_functions == set(tool.ADAPTER_NAMES["functions"])
    attributes = set(re.findall(r"(?:info|raw)\.([a-z_]+)", source))
    attributes |= set(re.findall(r'getattr\((?:info|raw), "([a-z_]+)"', source))
    listed = {n for k, names in tool.ADAPTER_NAMES.items() if k != "functions" for n in names}
    assert attributes <= listed, (
        f"attributes read by the adapter but not checked: {attributes - listed}"
    )


def test_the_pinned_requirement_is_read_from_pyproject(tool: ModuleType) -> None:
    assert tool.pinned_requirement().startswith("MetaTrader5==")
