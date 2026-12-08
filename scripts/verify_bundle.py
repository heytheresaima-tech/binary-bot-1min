"""Verify and inventory the PyInstaller one-folder bundle (the Windows build).

    python scripts/verify_bundle.py dist/BinaryBot1Min --inventory bundle-inventory.json \\
        --write-manifest bundle-before.json
    ... run the built executable ...
    python scripts/verify_bundle.py dist/BinaryBot1Min --compare bundle-before.json

What it checks, without assuming PyInstaller's exact folder layout (parts are searched for):

* the parts a Windows user's window cannot start without: the executable, the Python runtime, Qt's core
  libraries and its ``platforms`` plugins (``qwindows.dll`` for the real window, ``qoffscreen.dll`` for the
  headless self-check), the MetaTrader5 extension, NumPy and SciPy compiled modules, and the license files;
* an inventory (plugins present, sizes) that the build keeps as an artifact;
* ``--compare``: the bundle must be byte-identical after the executable was run, i.e. the program never
  writes into its own installation folder (user data belongs under ``%LOCALAPPDATA%``).

Exit codes: 0 ok, 1 a requirement is missing or the bundle changed, 2 usage error.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

LICENSE_FILES = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES.txt")
QT_PLUGIN_FOLDERS = ("platforms", "styles", "imageformats", "iconengines")
CHUNK = 1024 * 1024
USAGE = (
    "usage: verify_bundle.py <bundle folder> [--inventory FILE] [--write-manifest FILE] "
    "[--compare FILE]"
)


def files_named(bundle: Path, pattern: str, *, parent: str | None = None) -> list[Path]:
    """Files matching ``pattern`` anywhere below ``bundle`` (optionally directly inside a ``parent`` folder)."""
    found = [p for p in bundle.rglob(pattern) if p.is_file()]
    if parent is not None:
        found = [p for p in found if p.parent.name.lower() == parent.lower()]
    return sorted(found)


def missing_requirements(bundle: Path) -> list[str]:
    problems: list[str] = []
    if not (bundle / "BinaryBot1Min.exe").is_file():
        problems.append("BinaryBot1Min.exe is missing")
    checks = (
        ("Python runtime (python3*.dll)", files_named(bundle, "python3*.dll")),
        ("Qt6Core.dll", files_named(bundle, "Qt6Core.dll")),
        ("Qt6Gui.dll", files_named(bundle, "Qt6Gui.dll")),
        ("Qt6Widgets.dll", files_named(bundle, "Qt6Widgets.dll")),
        ("Qt platform plugin qwindows.dll (the real Windows window)",
         files_named(bundle, "qwindows.dll", parent="platforms")),
        ("Qt platform plugin qoffscreen.dll (headless self-check)",
         files_named(bundle, "qoffscreen.dll", parent="platforms")),
        ("MetaTrader5 extension (_core*.pyd)", files_named(bundle, "_core*.pyd", parent="MetaTrader5")),
        ("NumPy compiled core (_multiarray_umath*.pyd)", files_named(bundle, "_multiarray_umath*.pyd")),
        ("SciPy compiled modules (scipy/**/*.pyd)",
         [p for p in files_named(bundle, "*.pyd") if "scipy" in {x.lower() for x in p.parts}]),
    )  # fmt: skip
    for label, found in checks:
        if not found:
            problems.append(f"{label} is missing")
    problems.extend(f"{name} is missing" for name in LICENSE_FILES if not (bundle / name).is_file())
    return problems


def inventory(bundle: Path) -> dict[str, object]:
    files = [p for p in bundle.rglob("*") if p.is_file()]
    plugins: dict[str, list[str]] = {}
    for folder in QT_PLUGIN_FOLDERS:
        names = {p.stem for p in files if p.parent.name.lower() == folder and "plugins" in p.parts}
        plugins[folder] = sorted(names)
    return {
        "file_count": len(files),
        "total_bytes": sum(p.stat().st_size for p in files),
        "top_level": sorted(p.name for p in bundle.iterdir()),
        "python_runtime": [p.name for p in files_named(bundle, "python3*.dll")],
        "qt_plugins": plugins,
        "metatrader5_core": [
            p.name for p in files_named(bundle, "_core*.pyd", parent="MetaTrader5")
        ],
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def manifest(bundle: Path) -> dict[str, str]:
    """relative path (forward slashes) -> SHA-256 of every file."""
    return {
        p.relative_to(bundle).as_posix(): _sha256(p)
        for p in sorted(bundle.rglob("*"))
        if p.is_file()
    }


def diff_manifests(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    return {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "modified": sorted(k for k in set(before) & set(after) if before[k] != after[k]),
    }


def _option(argv: list[str], name: str) -> Path | None:
    if name not in argv:
        return None
    index = argv.index(name)
    if index + 1 >= len(argv):
        raise SystemExit(f"{name} needs a file name\n{USAGE}")
    return Path(argv[index + 1])


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1].startswith("--"):
        print(USAGE, file=sys.stderr)
        return 2
    bundle = Path(argv[1])
    if not bundle.is_dir():
        print(f"not a folder: {bundle}\n{USAGE}", file=sys.stderr)
        return 2
    inventory_file = _option(argv, "--inventory")
    write_manifest = _option(argv, "--write-manifest")
    compare = _option(argv, "--compare")
    exit_code = 0

    if compare is not None:
        before = json.loads(compare.read_text(encoding="utf-8"))
        diff = diff_manifests(before, manifest(bundle))
        if any(diff.values()):
            print(
                f"the bundle CHANGED while the program ran: {json.dumps(diff, indent=2)}",
                file=sys.stderr,
            )
            return 1
        print(f"bundle unchanged: {len(before)} files byte-identical after the run")
        return 0

    problems = missing_requirements(bundle)
    info = inventory(bundle)
    print(f"{info['file_count']} files, {int(str(info['total_bytes'])) / 1_048_576:.1f} MB")
    for folder, names in info["qt_plugins"].items():  # type: ignore[attr-defined]
        print(f"  Qt {folder:13s}: {', '.join(names) or '-'}")
    print(f"  MetaTrader5 core: {', '.join(info['metatrader5_core']) or '-'}")  # type: ignore[arg-type]
    if inventory_file is not None:
        inventory_file.parent.mkdir(parents=True, exist_ok=True)
        inventory_file.write_text(json.dumps(info, indent=2), encoding="utf-8")
    if write_manifest is not None:
        write_manifest.parent.mkdir(parents=True, exist_ok=True)
        write_manifest.write_text(json.dumps(manifest(bundle)), encoding="utf-8")
    for problem in problems:
        print(f"MISSING: {problem}", file=sys.stderr)
        exit_code = 1
    if not problems:
        print("all required parts are present")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
