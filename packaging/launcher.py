"""PyInstaller entry point: the console-script wrapper that pip generates cannot be frozen directly."""

from __future__ import annotations

import sys

from binary_bot.main import main

if __name__ == "__main__":
    sys.exit(main())
