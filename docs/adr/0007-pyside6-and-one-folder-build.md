# 0007 - PySide6 and a PyInstaller one-folder build

## Context
A premium dark desktop UI with high-DPI support is required. PySide6 (Qt for Python) is licensed
LGPL-3.0 (or GPL); PyInstaller bundles an interpreter and the libraries. A one-file executable unpacks
itself to a temporary folder on every start, which is slower and is flagged more often by antivirus
products. A one-folder build keeps the Qt libraries as separate files.

## Decision
* PySide6 (Essentials only) for the UI.
* PyInstaller **one-folder** build, zipped for distribution, with a SHA-256 checksum file. One-file is not
  offered because it has not been shown to be better here.
* MetaTrader 5 is not bundled: the user installs the terminal, and the `MetaTrader5` package is imported
  lazily on Windows only.
* The build runs `binary-bot --self-check` on the produced executable before an artifact is published.

## Consequences
* Dynamic linking to separate Qt libraries in a one-folder build keeps the LGPL obligations simple;
  licenses are listed in THIRD_PARTY_NOTICES.md. This is not legal advice.
* A green build does not prove that the executable works against a real terminal.
