"""One version, written in two places, must agree - and a release needs its changelog section."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from binary_bot import __version__

ROOT = Path(__file__).resolve().parents[2]


def test_the_package_version_is_semantic_and_matches_pyproject() -> None:
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    assert declared == __version__
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)


def test_the_changelog_has_a_section_for_the_current_version() -> None:
    """release.yml refuses to publish a tag whose version has no changelog section."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## \[{re.escape(__version__)}\]", changelog, re.MULTILINE)
