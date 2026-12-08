"""``python -m binary_bot`` starts the application the same way the ``binary-bot`` command does."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from binary_bot import __version__

SRC = Path(__file__).resolve().parents[2] / "src"


def test_python_dash_m_binary_bot_runs_the_application_entry_point() -> None:
    env = {**os.environ, "PYTHONPATH": str(SRC), "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-m", "binary_bot", "--version"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"Binary Bot 1 Min {__version__}"
