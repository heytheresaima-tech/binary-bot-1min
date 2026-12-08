"""List the licenses of everything the application ships, with the license texts.

The runtime closure is computed from the dependencies declared in pyproject.toml (not from whatever
happens to be installed, so build and test tools are left out) and read from the installed
distributions' metadata:

    python scripts/license_inventory.py THIRD_PARTY_LICENSES.txt

The build workflow runs this on the Windows build machine and ships the result inside the zip.
"""

from __future__ import annotations

import re
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
LICENSE_FILE = re.compile(r"(^|/)(licen[cs]e|copying|notice|authors)[^/]*$", re.IGNORECASE)
LICENSE_CLASSIFIER = "License :: "


def runtime_requirements(pyproject: Path = ROOT / "pyproject.toml") -> list[Requirement]:
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return [Requirement(text) for text in data["project"]["dependencies"]]


def closure(requirements: list[Requirement]) -> dict[str, metadata.Distribution]:
    """Installed distributions reachable from the requirements whose markers apply here."""
    found: dict[str, metadata.Distribution] = {}
    pending = list(requirements)
    while pending:
        requirement = pending.pop()
        if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
            continue
        name = canonicalize_name(requirement.name)
        if name in found:
            continue
        try:
            dist = metadata.distribution(requirement.name)
        except metadata.PackageNotFoundError:
            continue  # e.g. MetaTrader5 on a system it does not exist for
        found[name] = dist
        pending.extend(Requirement(text) for text in dist.requires or [])
    return dict(sorted(found.items()))


def license_of(dist: metadata.Distribution) -> str:
    """The declared license: PEP 639 expression, else the License field, else a classifier."""
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return str(expression).strip()
    declared = (meta.get("License") or "").strip()
    if declared and declared.upper() != "UNKNOWN" and len(declared) < 200:
        return declared.splitlines()[0]
    classifiers = [
        c[len(LICENSE_CLASSIFIER) :].split(" :: ")[-1]
        for c in meta.get_all("Classifier") or []
        if c.startswith(LICENSE_CLASSIFIER)
    ]
    return "; ".join(classifiers) if classifiers else "UNKNOWN"


def license_texts(dist: metadata.Distribution) -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = []
    for file in dist.files or []:
        if LICENSE_FILE.search(file.as_posix()):
            try:
                texts.append(
                    (
                        file.name,
                        dist.locate_file(file).read_text(encoding="utf-8", errors="replace"),
                    )
                )
            except OSError:
                continue
    return texts


def render(found: dict[str, metadata.Distribution]) -> str:
    lines = [
        "THIRD-PARTY LICENSES - Binary Bot 1 Min",
        "",
        "The components below are shipped with, or required by, this application. Licenses are read from",
        "each package's own metadata at build time; the full texts follow the table.",
        "",
        f"{'Package':32s} {'Version':14s} License",
        "-" * 90,
    ]
    for dist in found.values():
        lines.append(f"{dist.metadata['Name']:32s} {dist.version:14s} {license_of(dist)}")
    for dist in found.values():
        for filename, text in license_texts(dist):
            lines += [
                "",
                "=" * 90,
                f"{dist.metadata['Name']} {dist.version} - {filename}",
                "=" * 90,
                "",
                text.rstrip(),
            ]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    found = closure(runtime_requirements())
    unknown = [name for name, dist in found.items() if license_of(dist) == "UNKNOWN"]
    text = render(found)
    if len(argv) > 1:
        Path(argv[1]).write_text(text, encoding="utf-8")
        print(f"wrote {argv[1]}: {len(found)} packages")
    else:
        sys.stdout.write(text)
    if unknown:
        print(f"warning: no license declared by {', '.join(unknown)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
