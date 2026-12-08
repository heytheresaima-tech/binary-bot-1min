"""Zip the built application folder and write its SHA-256 checksum file.

    python scripts/package_release.py dist/BinaryBot1Min 0.1.0

Writes ``BinaryBot1Min-0.1.0-win64.zip`` and ``BinaryBot1Min-0.1.0-win64.zip.sha256`` into the current
folder. The checksum file is exactly what ``sha256sum --check`` reads: the hash, two spaces, the file
name, and a plain LF line ending (a Windows shell would otherwise write CRLF, which makes the check fail
on Linux and in the release job). Zip entries use forward slashes, as the zip format specifies.

The archive is verified before the script succeeds: the executable and the license files must be in it.
"""

from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

REQUIRED_FILES = (
    "BinaryBot1Min.exe",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "THIRD_PARTY_LICENSES.txt",
)
USAGE = "usage: package_release.py <application folder> <version>"
CHUNK = 1024 * 1024


def archive_name(folder: Path, version: str) -> str:
    return f"{folder.name}-{version}-win64.zip"


def build_archive(folder: Path, version: str, out_dir: Path) -> Path:
    """Zip ``folder`` (keeping the folder itself as the single top-level entry)."""
    archive = out_dir / archive_name(folder, version)
    # strict_timestamps=False: zip cannot store dates before 1980, and some bundled files carry one
    # (wheels built with a reproducible-build epoch); they are stored as 1980-01-01 instead of failing
    with zipfile.ZipFile(
        archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6, strict_timestamps=False
    ) as bundle:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                bundle.write(path, Path(folder.name, path.relative_to(folder)).as_posix())
    return archive


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksum(archive: Path) -> Path:
    target = archive.with_name(archive.name + ".sha256")
    target.write_bytes(f"{sha256_of(archive)}  {archive.name}\n".encode("ascii"))
    return target


def missing_from_archive(archive: Path, folder_name: str) -> list[str]:
    with zipfile.ZipFile(archive) as bundle:
        broken = bundle.testzip()
        if broken is not None:
            raise zipfile.BadZipFile(f"corrupt entry in the archive: {broken}")
        names = set(bundle.namelist())
    return [f for f in REQUIRED_FILES if f"{folder_name}/{f}" not in names]


def main(argv: list[str], out_dir: Path | None = None) -> int:
    if len(argv) != 3:
        print(USAGE, file=sys.stderr)
        return 2
    folder, version = Path(argv[1]), argv[2]
    if not folder.is_dir():
        print(f"not a folder: {folder}\n{USAGE}", file=sys.stderr)
        return 2
    target_dir = out_dir or Path.cwd()
    archive = build_archive(folder, version, target_dir)
    missing = missing_from_archive(archive, folder.name)
    if missing:
        print(f"missing from the archive: {', '.join(missing)}", file=sys.stderr)
        return 1
    checksum = write_checksum(archive)
    print(f"{archive.name}: {archive.stat().st_size / 1_048_576:.1f} MB")
    print(checksum.read_text(encoding="ascii").rstrip("\n"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
