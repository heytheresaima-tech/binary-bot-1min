"""Regenerate the hashed, platform-specific dependency locks (requires `uv`).

    python scripts/lock_dependencies.py

Produces requirements/lock-windows-py312.txt (includes the Windows-only MetaTrader5 wheel) and
requirements/lock-linux-py312.txt (used by Linux CI). Every entry is pinned with sha256 hashes so
`pip install --require-hashes -r <lock>` is reproducible.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TARGETS = {
    "windows": "windows",
    "linux": "x86_64-manylinux_2_34",
}


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    (root / "requirements").mkdir(exist_ok=True)
    for name, platform in TARGETS.items():
        out = root / "requirements" / f"lock-{name}-py312.txt"
        cmd = [
            "uv", "pip", "compile", "pyproject.toml",
            "--group", "dev", "--group", "build", "--group", "audit",
            "--python-version", "3.12", "--python-platform", platform,
            "--generate-hashes", "--no-header", "--quiet", "-o", str(out),
        ]  # fmt: skip
        sys.stdout.write(f"locking {name} -> {out.relative_to(root)}\n")
        subprocess.run(cmd, cwd=root, check=True)  # noqa: S603
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
