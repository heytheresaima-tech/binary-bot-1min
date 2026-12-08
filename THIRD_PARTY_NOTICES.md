# Third-party notices

Binary Bot 1 Min is built on the open-source components below. The complete list for a given build,
with every license text, is generated from the installed packages' own metadata by
`scripts/license_inventory.py` and shipped in the zip as `THIRD_PARTY_LICENSES.txt`.

Binary Bot 1 Min itself is licensed under the Apache License 2.0 (see `LICENSE` and `NOTICE`, and
[ADR 0010](docs/adr/0010-apache-license.md)). This file is information, not legal advice.

## Runtime components

| Component | Version | License | Use |
|---|---|---|---|
| NumPy | 2.4.6 | BSD-3-Clause (with bundled permissive parts) | arrays and numerics |
| SciPy | 1.17.1 | BSD-3-Clause | statistics (binomial test, distributions) |
| Pydantic / pydantic-core | 2.14.4 / 2.50.5 | MIT | validated settings and models |
| psutil | 7.2.2 | BSD-3-Clause | process and memory information, finding a running terminal |
| PySide6-Essentials / shiboken6 (Qt for Python, Qt 6) | 6.12.1 | LGPL-3.0-only **or** GPL-2.0-only **or** GPL-3.0-only | the user interface |
| MetaTrader5 (Windows x64 only) | 5.0.6231 | MIT (as declared in the package metadata) | reading market data from the terminal |
| annotated-types, typing-extensions, typing-inspection | see the generated list | MIT / PSF-2.0 | dependencies of Pydantic |

## Build tool (not part of the running program)

* **PyInstaller 6.22.3** creates the executable folder. It is GPL-2.0-or-later with an exception that
  allows the bundled programs it produces to be distributed under any license.

## Qt and the LGPL

The application uses Qt for Python under the **LGPL-3.0**. To keep that straightforward:

* the Windows build is a **one-folder** distribution, so the Qt and PySide6 libraries are separate files
  in the `_internal` folder next to the executable, not merged into it (see
  [ADR 0007](docs/adr/0007-pyside6-and-one-folder-build.md));
* the application does not modify Qt;
* you can replace those libraries with your own build of the same Qt for Python version;
* the Qt for Python source code and license texts are available from <https://www.qt.io/qt-for-python>
  and <https://code.qt.io/>, and the license texts are included in `THIRD_PARTY_LICENSES.txt`.

## Trademarks

MetaTrader and MetaTrader 5 are trademarks of MetaQuotes Ltd. Binary Bot 1 Min is an independent project
and is not affiliated with, endorsed by or connected to MetaQuotes or to any broker or trading platform.
It does not connect to, log in to or automate any trading platform.
