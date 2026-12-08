# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification: a one-folder, windowed build of Binary Bot 1 Min.

    python scripts/make_icon.py assets/binary_bot.ico          # Windows build only (the exe icon)
    pyinstaller packaging/binary_bot.spec --noconfirm --clean

One-folder rather than one-file: the Qt libraries stay separate files (which keeps the LGPL obligations
simple), start-up does not unpack anything to a temporary folder, and antivirus products dislike
self-extracting executables. MetaTrader 5 itself is NOT bundled: the user installs the terminal.
"""

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is provided by PyInstaller
sys.path.insert(0, str(ROOT / "src"))

from binary_bot import __version__  # noqa: E402

NAME = "BinaryBot1Min"
IS_WINDOWS = sys.platform == "win32"

datas: list = []
binaries: list = []
# Everything in our own package (some modules are imported inside functions) ...
hiddenimports: list = collect_submodules("binary_bot")
# ... and the MetaTrader5 package, which is imported by name at run time and so invisible to the analysis.
if IS_WINDOWS:
    mt5_datas, mt5_binaries, mt5_hidden = collect_all("MetaTrader5")
    datas += mt5_datas
    binaries += mt5_binaries
    hiddenimports += mt5_hidden


def _version_resource() -> str | None:
    """The file-properties tab of the exe (Windows only)."""
    if not IS_WINDOWS:
        return None
    numbers = [int(part) for part in __version__.split(".")[:3]] + [0] * 3
    quad = tuple(numbers[:3]) + (0,)
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={quad}, prodvers={quad}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'Binary Bot 1 Min - manual signal analysis'),
      StringStruct('FileVersion', '{__version__}.0'),
      StringStruct('InternalName', '{NAME}'),
      StringStruct('OriginalFilename', '{NAME}.exe'),
      StringStruct('ProductName', 'Binary Bot 1 Min'),
      StringStruct('ProductVersion', '{__version__}.0')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    target = ROOT / "build" / "version_info.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return str(target)


icon_file = ROOT / "assets" / "binary_bot.ico"

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest", "mypy", "ruff", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,  # a windowed program; --self-check writes its report to a file, see docs
    icon=str(icon_file) if IS_WINDOWS and icon_file.exists() else None,
    version=_version_resource(),
    upx=False,  # compressed executables trigger antivirus false positives
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=NAME,
)
