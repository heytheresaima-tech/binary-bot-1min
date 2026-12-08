"""Inspect the compiled core of the pinned ``MetaTrader5`` wheel (maintainer tool, needs the network).

    python scripts/inspect_mt5_package.py --download            # fetch the pinned wheel and inspect it
    python scripts/inspect_mt5_package.py path/to/_core.cp312-win_amd64.pyd

It answers two questions without needing Windows or a terminal:

1. Do the attribute names the application reads (``terminal_info().maxbars``, ``symbol_info().currency_base``,
   ...) exist in the real package? A wrong name behind ``getattr(obj, name, default)`` would fail silently.
2. Does the extension import the CPython calls that release the GIL (``PyEval_SaveThread`` and friends)?
   If it does not, every MT5 call holds the GIL and freezes all Python threads, the GUI included, for as
   long as the call blocks. This is evidence, not proof (the calls could be resolved at run time), and
   it must be re-checked whenever the MetaTrader5 pin changes.

The result is printed; the exit code is 0 unless an adapter attribute name is missing.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

#: Every MetaTrader5 name that ``src/binary_bot/infrastructure/mt5/api.py`` uses (a test keeps it in sync).
ADAPTER_NAMES: dict[str, tuple[str, ...]] = {
    "functions": (
        "initialize",
        "shutdown",
        "last_error",
        "terminal_info",
        "symbols_get",
        "symbol_info",
        "symbol_select",
        "symbol_info_tick",
        "copy_rates_from_pos",
    ),
    "terminal_info fields": (
        "connected",
        "build",
        "maxbars",
        "ping_last",
        "company",
        "name",
        "path",
        "data_path",
    ),
    "symbol_info fields": (
        "name",
        "path",
        "description",
        "digits",
        "point",
        "currency_base",
        "currency_profit",
        "trade_mode",
        "visible",
        "custom",
    ),
    "tick fields": ("time", "time_msc", "bid", "ask", "last", "volume"),
    "rates fields": (
        "time",
        "open",
        "high",
        "low",
        "close",
        "tick_volume",
        "spread",
        "real_volume",
    ),
}
GIL_RELEASE_SYMBOLS = (
    "PyEval_SaveThread",
    "PyEval_RestoreThread",
    "PyGILState_Ensure",
    "PyGILState_Release",
    "PyEval_AcquireThread",
    "PyEval_ReleaseThread",
)
ROOT = Path(__file__).resolve().parents[1]


def printable_names(data: bytes) -> set[str]:
    """Identifier-like ASCII strings in a binary (names in a PE import table and string pool)."""
    return {m.group().decode("ascii") for m in re.finditer(rb"[A-Za-z_][A-Za-z0-9_]{2,60}", data)}


def analyse(data: bytes) -> dict[str, object]:
    names = printable_names(data)
    missing = {
        group: [n for n in wanted if n not in names]
        for group, wanted in ADAPTER_NAMES.items()
        if any(n not in names for n in wanted)
    }
    python_api = sorted(n for n in names if n.startswith(("Py", "_Py")))
    return {
        "missing_adapter_names": missing,
        "gil_release_imports": [n for n in GIL_RELEASE_SYMBOLS if n in names],
        "python_api_imports": len(python_api),
    }


def pinned_requirement() -> str:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for dep in pyproject["project"]["dependencies"]:
        if dep.lower().startswith("metatrader5"):
            return dep.split(";")[0].strip()
    raise SystemExit("MetaTrader5 is not a dependency in pyproject.toml")


def download_core() -> Path:
    target = Path(tempfile.mkdtemp(prefix="mt5-wheel-"))
    command = [
        sys.executable, "-m", "pip", "download", pinned_requirement(), "--no-deps",
        "--platform", "win_amd64", "--python-version", "3.12", "--only-binary=:all:",
        "-d", str(target), "--quiet",
    ]  # fmt: skip
    subprocess.run(command, check=True)
    wheel = next(target.glob("*.whl"))
    with zipfile.ZipFile(wheel) as bundle:
        member = next(n for n in bundle.namelist() if "_core" in n and n.endswith(".pyd"))
        bundle.extract(member, target)
    return target / member


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    path = download_core() if argv[1] == "--download" else Path(argv[1])
    result = analyse(path.read_bytes())
    print(f"inspected: {path}")
    print(f"Python C-API names imported by the extension: {result['python_api_imports']}")
    missing = result["missing_adapter_names"]
    print("adapter attribute names missing from the package:", missing or "none")
    gil = result["gil_release_imports"]
    if gil:
        print("GIL-release imports found:", ", ".join(gil))
        print("-> the extension can release the GIL while it waits (check which calls do).")
    else:
        print("GIL-release imports found: NONE")
        print(
            "-> every MT5 call very probably holds the GIL: a blocking call freezes all Python threads."
        )
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
