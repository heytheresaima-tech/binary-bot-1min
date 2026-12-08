"""The project is Apache-2.0, and everything that states a license says the same thing."""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1].parent
#: SHA-256 of LICENSE as installed on 2026-12-08 (the text served by GitHub's license API, which is the
#: Apache text with its appendix). An accidental edit - or a swapped license - changes this.
LICENSE_SHA256 = "c95bae1d1ce0235ecccd3560b772ec1efb97f348a79f0fbe0a634f0c2ccefe2c"
SECTIONS = (
    "1. Definitions.",
    "2. Grant of Copyright License.",
    "3. Grant of Patent License.",
    "4. Redistribution.",
    "5. Submission of Contributions.",
    "6. Trademarks.",
    "7. Disclaimer of Warranty.",
    "8. Limitation of Liability.",
    "9. Accepting Warranty or Additional Liability.",
    "END OF TERMS AND CONDITIONS",
)


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_license_file_is_the_unmodified_apache_text() -> None:
    text = read("LICENSE")
    assert text.lstrip().startswith("Apache License")
    assert "Version 2.0, January 2004" in text
    assert [s for s in SECTIONS if s not in text] == []
    # the appendix template is left exactly as published: the copyright holder is named in NOTICE
    assert "Copyright [yyyy] [name of copyright owner]" in text
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == LICENSE_SHA256


def test_the_notice_names_the_copyright_holder_and_points_at_the_license() -> None:
    notice = read("NOTICE")
    assert notice.startswith("Binary Bot 1 Min\nCopyright 2026 heytheresaima-tech")
    assert "Apache License, Version 2.0" in notice
    assert "THIRD_PARTY_NOTICES.md" in notice


def test_the_package_metadata_declares_the_same_license_and_ships_both_files() -> None:
    project = tomllib.loads(read("pyproject.toml"))["project"]
    assert project["license"] == "Apache-2.0"
    assert project["license-files"] == ["LICENSE", "NOTICE"]
    assert not [c for c in project.get("classifiers", []) if c.startswith("License ::")]  # PEP 639
    for name in project["license-files"]:
        assert (ROOT / name).is_file()


def test_every_document_that_mentions_the_license_agrees() -> None:
    assert "Apache License 2.0" in read("README.md")
    assert "Apache License 2.0" in read("THIRD_PARTY_NOTICES.md")
    for name in ("README.md", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md", "docs/ROADMAP.md"):
        assert not re.search(
            r"placeholder|all rights reserved|license is undecided", read(name), re.I
        ), name
    adr = read("docs/adr/0010-apache-license.md")
    assert "Apache-2.0" in adr and "SHA-256" in adr


def test_the_third_party_notices_do_not_claim_the_project_is_under_another_license() -> None:
    notices = read("THIRD_PARTY_NOTICES.md")
    assert not re.search(r"project's own license is still to be decided", notices)
    runtime_table = notices.split("## Runtime components", 1)[1].split("##", 1)[0]
    assert "Binary Bot" not in runtime_table  # the table lists other people's components only
