"""Fail if tracked files appear to contain credentials, tokens or private keys.

Run from the repository root:  python scripts/check_no_secrets.py
Lines containing `secret-scan: allow` are ignored (for documented fake examples).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS: dict[str, re.Pattern[str]] = {
    "private key block": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b"),
    "GitHub fine-grained token": re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b"),
    "AWS access key id": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "hard-coded password literal": re.compile(
        r"""(?ix)\b(password|passwd|pwd|api[_-]?key|secret)\b\s*[:=]\s*(['"])(?!\s*\2)(?!\*{3})[^'"\n]{6,}\2"""
    ),
}
ALLOW_MARKER = "secret-scan: allow"
SKIP_SUFFIXES = {".png", ".ico", ".jpg", ".jpeg", ".gif", ".lock", ".sqlite3", ".exe", ".dll"}
SKIP_NAMES = {"check_no_secrets.py"}  # holds the patterns themselves
SKIP_PREFIXES = ("requirements/",)  # hashed lock files contain only package hashes


def tracked_files(root: Path) -> list[Path]:
    out = subprocess.run(  # noqa: S603
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout.decode()
    return [root / p for p in out.split("\0") if p]


def scan_text(text: str, name: str) -> list[str]:
    findings: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for label, pattern in PATTERNS.items():
            if pattern.search(line):
                findings.append(f"{name}:{lineno}: possible {label}")
    return findings


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    findings: list[str] = []
    for path in tracked_files(root):
        rel = path.relative_to(root).as_posix()
        if (
            path.suffix in SKIP_SUFFIXES
            or path.name in SKIP_NAMES
            or rel.startswith(SKIP_PREFIXES)
            or not path.is_file()
        ):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        findings.extend(scan_text(text, rel))
    if findings:
        sys.stderr.write("Potential secrets found:\n" + "\n".join(findings) + "\n")
        return 1
    sys.stdout.write("No secrets detected in tracked files.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
