"""``python -m binary_bot`` starts the application, exactly like the ``binary-bot`` command."""

from __future__ import annotations

import sys

from binary_bot.main import main

if __name__ == "__main__":
    sys.exit(main())
