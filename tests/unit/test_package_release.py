"""The release packaging script: archive layout, the checksum file format, and the checks that stop a
bad archive from being published."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "package_release.py"


@pytest.fixture(scope="module")
def packaging() -> ModuleType:
    spec = importlib.util.spec_from_file_location("package_release", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def application(tmp_path: Path, packaging: ModuleType) -> Path:
    """A stand-in for the PyInstaller output folder (test double: the real one is built on Windows)."""
    folder = tmp_path / "dist" / "BinaryBot1Min"
    (folder / "_internal" / "PySide6").mkdir(parents=True)
    for name in packaging.REQUIRED_FILES:
        (folder / name).write_bytes(f"contents of {name}\n".encode())
    (folder / "_internal" / "PySide6" / "Qt6Core.dll").write_bytes(b"\x00\x01" * 2048)
    return folder


def test_the_archive_keeps_one_top_level_folder_and_uses_forward_slashes(
    application: Path, packaging: ModuleType, tmp_path: Path
) -> None:
    archive = packaging.build_archive(application, "1.2.3", tmp_path)
    assert archive.name == "BinaryBot1Min-1.2.3-win64.zip"
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        assert bundle.testzip() is None
    assert all(n.startswith("BinaryBot1Min/") for n in names)
    assert not any("\\" in n for n in names)
    assert "BinaryBot1Min/_internal/PySide6/Qt6Core.dll" in names
    assert packaging.missing_from_archive(archive, "BinaryBot1Min") == []


def test_a_file_with_a_timestamp_before_1980_does_not_break_packaging(
    application: Path, packaging: ModuleType, tmp_path: Path
) -> None:
    """Zip cannot store dates before 1980, and some files in a bundle (copied from wheels built with a
    reproducible-build epoch) carry one: that must not abort the release."""
    old = application / "_internal" / "old_file.txt"
    old.write_bytes(b"from a reproducible build\n")  # bytes: write_text would write CRLF on Windows
    os.utime(old, (0, 0))  # 1970-01-01
    archive = packaging.build_archive(application, "1.2.3", tmp_path)
    with zipfile.ZipFile(archive) as bundle:
        info = bundle.getinfo("BinaryBot1Min/_internal/old_file.txt")
        assert info.date_time[0] >= 1980  # clamped, not rejected
        assert bundle.read(info) == b"from a reproducible build\n"  # the content is intact


def test_the_checksum_file_is_in_the_format_sha256sum_reads(
    application: Path, packaging: ModuleType, tmp_path: Path
) -> None:
    archive = packaging.build_archive(application, "1.2.3", tmp_path)
    checksum = packaging.write_checksum(archive)
    raw = checksum.read_bytes()
    expected = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert raw == f"{expected}  {archive.name}\n".encode("ascii")
    assert b"\r" not in raw  # CRLF would make `sha256sum --check` fail on Linux


@pytest.mark.skipif(shutil.which("sha256sum") is None, reason="needs GNU sha256sum")
def test_the_real_sha256sum_accepts_the_file_and_rejects_a_tampered_archive(
    application: Path, packaging: ModuleType, tmp_path: Path
) -> None:
    archive = packaging.build_archive(application, "1.2.3", tmp_path)
    checksum = packaging.write_checksum(archive)
    command = ["sha256sum", "--check", checksum.name]
    assert subprocess.run(command, cwd=tmp_path, capture_output=True).returncode == 0
    archive.write_bytes(archive.read_bytes() + b"tampered")
    assert subprocess.run(command, cwd=tmp_path, capture_output=True).returncode != 0


def test_an_archive_without_the_executable_or_the_licenses_is_reported(
    application: Path, packaging: ModuleType, tmp_path: Path
) -> None:
    (application / "NOTICE").unlink()
    (application / "BinaryBot1Min.exe").unlink()
    archive = packaging.build_archive(application, "1.2.3", tmp_path)
    assert packaging.missing_from_archive(archive, "BinaryBot1Min") == [
        "BinaryBot1Min.exe",
        "NOTICE",
    ]


def test_main_packages_and_prints_the_result(
    application: Path,
    packaging: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    assert packaging.main(["package_release", str(application), "0.9.0"], out) == 0
    printed = capsys.readouterr().out
    assert "BinaryBot1Min-0.9.0-win64.zip" in printed
    archive = out / "BinaryBot1Min-0.9.0-win64.zip"
    checksum = out / "BinaryBot1Min-0.9.0-win64.zip.sha256"
    published_hash = checksum.read_text(encoding="ascii").split()[0]
    assert published_hash == hashlib.sha256(archive.read_bytes()).hexdigest()  # describes THIS file
    assert published_hash in printed  # and the log shows it


def test_main_refuses_to_publish_an_incomplete_build_and_writes_no_checksum(
    application: Path,
    packaging: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (application / "THIRD_PARTY_LICENSES.txt").unlink()
    out = tmp_path / "out"
    out.mkdir()
    assert packaging.main(["package_release", str(application), "0.9.0"], out) == 1
    assert "THIRD_PARTY_LICENSES.txt" in capsys.readouterr().err
    assert not list(out.glob("*.sha256"))  # no checksum for an archive that must not ship


def test_main_reports_usage_errors(
    packaging: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert packaging.main(["package_release"]) == 2
    assert packaging.main(["package_release", str(tmp_path / "nothing"), "1.0.0"]) == 2
    assert "usage" in capsys.readouterr().err
