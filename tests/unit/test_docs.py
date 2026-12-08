"""Documentation hygiene: every relative link points at a file that exists, and the documents the
README promises are there."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MARKDOWN = sorted([*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")])
LINK = re.compile(r"\]\(([^)\s]+)\)")
REQUIRED = (
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "NOTICE",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES.md",
    "docs/ARCHITECTURE.md",
    "docs/STRATEGIES.md",
    "docs/SIGNAL_ENGINE.md",
    "docs/MT5_INTEGRATION.md",
    "docs/BACKTESTING.md",
    "docs/REAL_DATA_BACKTEST.md",
    "docs/TESTING.md",
    "docs/BUILD_AND_RELEASE.md",
    "docs/TROUBLESHOOTING.md",
    "docs/WINDOWS_VALIDATION.md",
    "docs/AUDIT_2026-12-08.md",
    "docs/ROADMAP.md",
    "docs/PROJECT_STATUS.md",
    "docs/adr/README.md",
)


@pytest.mark.parametrize("name", REQUIRED)
def test_the_promised_documents_exist(name: str) -> None:
    assert (ROOT / name).is_file()


@pytest.mark.parametrize("document", MARKDOWN, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_point_at_existing_files(document: Path) -> None:
    broken: list[str] = []
    for target in LINK.findall(document.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        path = target.split("#", 1)[0]
        if path and not (document.parent / path).resolve().exists():
            broken.append(target)
    assert broken == [], f"{document.relative_to(ROOT)} links to missing files: {broken}"


def test_every_decision_record_is_listed_in_the_index() -> None:
    index = (ROOT / "docs" / "adr" / "README.md").read_text(encoding="utf-8")
    records = sorted(p.name for p in (ROOT / "docs" / "adr").glob("0*.md"))
    assert records, "no decision records found"
    assert [name for name in records if name not in index] == []
