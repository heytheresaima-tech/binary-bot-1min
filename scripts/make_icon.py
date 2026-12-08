"""Write the application icon as a Windows .ico (used by the PyInstaller build).

QT_QPA_PLATFORM=offscreen python scripts/make_icon.py assets/binary_bot.ico
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QGuiApplication

from binary_bot.gui.icon import render_icon

ICON_PIXELS = 256


def main(argv: list[str]) -> int:
    target = Path(argv[1] if len(argv) > 1 else "assets/binary_bot.ico")
    app = QGuiApplication.instance() or QGuiApplication(["make_icon"])
    target.parent.mkdir(parents=True, exist_ok=True)
    if not render_icon(ICON_PIXELS).save(str(target)):
        print(f"could not write {target} (is Qt's ico image plugin available?)", file=sys.stderr)
        return 1
    print(f"wrote {target} ({target.stat().st_size} bytes)")
    del app
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
