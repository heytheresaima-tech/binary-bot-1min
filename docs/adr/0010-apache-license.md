# 0010 - Apache License 2.0

## Context
Until 2026-12-08 the repository carried a placeholder `LICENSE` ("all rights reserved"). That grants no
permission to use or redistribute anything, which contradicts publishing a downloadable build. The owner
was offered MIT, Apache-2.0, a proprietary "free to run" license and GPL-3.0, and chose **Apache-2.0**.

## Decision
* The project is licensed under the Apache License, Version 2.0 (SPDX: `Apache-2.0`).
* `LICENSE` is the unmodified Apache text (the template in its appendix is left as published; a test
  pins the file's SHA-256). `NOTICE` carries the attribution line, because section 4(d) of the license
  requires redistributions to keep it.
* `pyproject.toml` declares `license = "Apache-2.0"` and `license-files = ["LICENSE", "NOTICE"]` (PEP 639),
  so the wheel's metadata and files say the same thing.
* The Windows archive contains `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md` and the generated
  `THIRD_PARTY_LICENSES.txt`; the packaging script refuses to produce an archive without them.
* The copyright line is "Copyright 2026 heytheresaima-tech", the name of the repository owner's account.
  If a legal name or company should be named instead, change it in `NOTICE` (and nowhere else).
* Source files carry no per-file header: the license applies to the whole repository, and per-file
  boilerplate is optional under Apache-2.0.

## Compatibility with the dependencies
* MIT, BSD and PSF components (NumPy, SciPy, Pydantic, psutil, MetaTrader5 and their dependencies) can be
  combined with Apache-2.0 software freely; their notices are reproduced in `THIRD_PARTY_LICENSES.txt`.
* PySide6 / Qt for Python is LGPL-3.0 (or GPL). An Apache-2.0 application may use it when the LGPL
  libraries remain separate, replaceable files, which is why the build is **one-folder**
  ([ADR 0007](0007-pyside6-and-one-folder-build.md)). The application stays Apache-2.0; Qt stays LGPL-3.0,
  and `THIRD_PARTY_NOTICES.md` tells users how to replace it.
* PyInstaller is GPL-2.0-or-later with an exception that explicitly allows the programs it bundles to be
  distributed under any license.
* `tests/unit/test_license_inventory.py` fails if a new runtime dependency brings any other copyleft
  license into the shipped closure.

## Consequences
* Anyone may use, modify and redistribute the software, commercially too, under the terms of the license
  including its patent grant, and the software is provided "AS IS" (sections 7 and 8), which matches the
  disclaimers in the README and in the application.
* The license does not give anyone the right to use MetaQuotes' trademarks (see `NOTICE`).
* This record is a description of a decision, not legal advice.
