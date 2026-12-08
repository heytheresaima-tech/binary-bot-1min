from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from binary_bot.infrastructure.mt5.discovery import (
    DiscoveryResult,
    PsutilProcessLister,
    TerminalDiscovery,
    WinRegistryReader,
)


class Procs:
    def __init__(self, found: list[tuple[int, str]] | None = None, boom: bool = False) -> None:
        self.found, self.boom = found or [], boom

    def terminals(self) -> list[tuple[int, str]]:
        if self.boom:
            raise RuntimeError("access denied")
        return self.found


class ProcsWithUnreadable(Procs):
    """A lister that also reports terminal64.exe processes whose path it could not read."""

    def __init__(self, found: list[tuple[int, str]], unreadable: list[int]) -> None:
        super().__init__(found)
        self.unreadable = unreadable

    def scan(self) -> tuple[list[tuple[int, str]], list[int]]:
        return self.found, self.unreadable


class Reg:
    def __init__(self, dirs: list[str] | None = None, boom: bool = False) -> None:
        self.dirs, self.boom = dirs or [], boom

    def install_locations(self) -> list[str]:
        if self.boom:
            raise OSError("registry unavailable")
        return self.dirs


def install(root: Path, *parts: str) -> Path:
    folder = root.joinpath(*parts)
    folder.mkdir(parents=True)
    (folder / "terminal64.exe").write_bytes(b"MZ")
    return folder


def disc(tmp: Path, procs: Procs | None = None, reg: Reg | None = None) -> TerminalDiscovery:
    env = {
        "ProgramFiles": str(tmp / "pf"),
        "ProgramFiles(x86)": str(tmp / "pf86"),
        "LOCALAPPDATA": str(tmp / "local"),
        "APPDATA": str(tmp / "roaming"),
        "SystemDrive": str(tmp / "c"),
    }
    return TerminalDiscovery(env, procs or Procs(), reg or Reg())


def test_nothing_found_yields_empty_result(tmp_path: Path) -> None:
    res = disc(tmp_path).discover()
    assert res == DiscoveryResult((), (), None) and res.best is None


def test_common_paths_are_found_including_broker_branded_folders(tmp_path: Path) -> None:
    a = install(tmp_path, "pf", "MetaTrader 5")
    b = install(tmp_path, "pf", "Acme Broker MetaTrader 5")
    install(tmp_path, "pf", "Other Program")
    res = disc(tmp_path).discover()
    assert {Path(c.path).parent for c in res.candidates} == {a, b}
    assert {c.source for c in res.candidates} == {"common_path"}


def test_registry_beats_common_path_and_duplicates_collapse(tmp_path: Path) -> None:
    folder = install(tmp_path, "pf", "MetaTrader 5")
    res = disc(tmp_path, reg=Reg([str(folder), str(tmp_path / "missing")])).discover()
    assert len(res.candidates) == 1 and res.candidates[0].source == "registry"


def test_metaquotes_data_folder_origin_file_utf16(tmp_path: Path) -> None:
    folder = install(tmp_path, "elsewhere", "MyBrokerTerminal")
    data = tmp_path / "roaming" / "MetaQuotes" / "Terminal" / "ABC123"
    data.mkdir(parents=True)
    (data / "origin.txt").write_bytes(str(folder).encode("utf-16"))
    res = disc(tmp_path).discover()
    assert [c.source for c in res.candidates] == ["metaquotes_data"]
    assert Path(res.candidates[0].path).parent == folder


def test_running_terminal_is_preferred_and_reuse_is_reported(tmp_path: Path) -> None:
    installed = install(tmp_path, "pf", "MetaTrader 5")
    running_dir = install(tmp_path, "custom", "Portable")
    procs = Procs([(4321, str(running_dir / "terminal64.exe"))])
    res = disc(tmp_path, procs).discover()
    assert res.best is not None and res.best.source == "running" and res.best.running_pid == 4321
    assert len(res.running) == 1 and Path(res.running[0].path).parent == running_dir
    assert any(Path(c.path).parent == installed for c in res.candidates)


def test_running_pid_is_attached_to_the_registry_entry_of_the_same_exe(tmp_path: Path) -> None:
    folder = install(tmp_path, "pf", "MetaTrader 5")
    procs = Procs([(99, str(folder / "terminal64.exe"))])
    res = disc(tmp_path, procs, Reg([str(folder)])).discover()
    assert len(res.candidates) == 1 and res.candidates[0].running_pid == 99
    assert res.running and res.running[0].running_pid == 99


def test_manual_override_is_first_and_validated(tmp_path: Path) -> None:
    custom = install(tmp_path, "d", "Mine")
    install(tmp_path, "pf", "MetaTrader 5")
    d = disc(tmp_path)
    by_exe = d.discover(str(custom / "terminal64.exe"))
    by_dir = d.discover(str(custom))
    assert by_exe.best is not None and by_exe.best.source == "manual"
    assert by_dir.best is not None and by_dir.best.path.endswith("terminal64.exe")
    bad = d.discover(str(tmp_path / "nope" / "terminal64.exe"))
    assert bad.manual_error and "does not exist" in bad.manual_error
    assert (
        bad.best is not None and bad.best.source == "common_path"
    )  # fall back, but report the error
    odd = tmp_path / "d" / "Mine" / "other.exe"
    odd.write_bytes(b"MZ")
    flagged = d.discover(str(odd))
    assert flagged.best is not None and "unexpected file name" in flagged.best.note


def test_probe_failures_never_break_discovery(tmp_path: Path) -> None:
    install(tmp_path, "pf", "MetaTrader 5")
    res = disc(tmp_path, Procs(boom=True), Reg(boom=True)).discover()
    assert len(res.candidates) == 1


def test_real_probes_are_safe_on_any_platform() -> None:
    assert isinstance(PsutilProcessLister().terminals(), list)
    assert isinstance(WinRegistryReader().install_locations(), list)


@pytest.mark.skipif(sys.platform == "win32", reason="relies on POSIX process names")
def test_the_real_process_lister_finds_a_running_process_named_like_the_terminal(
    tmp_path: Path,
) -> None:
    """A real process whose executable is called terminal64.exe (a symlink to this interpreter)."""
    fake = tmp_path / "terminal64.exe"
    fake.symlink_to(sys.executable)
    process = subprocess.Popen([str(fake), "-c", "import time; time.sleep(30)"])
    try:
        deadline = time.monotonic() + 10
        found: list[tuple[int, str]] = []
        while not found and time.monotonic() < deadline:
            found = [
                (pid, exe) for pid, exe in PsutilProcessLister().terminals() if pid == process.pid
            ]
            time.sleep(0.05)
        assert found, "the running process was not listed"
        assert found[0][1]  # its executable path is reported (the interpreter behind the symlink)
    finally:
        process.kill()
        process.wait(timeout=10)


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows registry exists only on Windows")
def test_the_real_registry_reader_finds_a_metatrader_uninstall_entry() -> None:
    """Writes a temporary entry under HKCU (the current user's own hive) and removes it again."""
    import winreg

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\BinaryBotTestMetaTrader5"
    location = r"C:\Broker Terminal 5"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as entry:
        winreg.SetValueEx(entry, "DisplayName", 0, winreg.REG_SZ, "MetaTrader 5 (test entry)")
        winreg.SetValueEx(entry, "InstallLocation", 0, winreg.REG_SZ, location)
    try:
        assert location in WinRegistryReader().install_locations()
    finally:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)


# ---------------------------------------------------------------------------- unreadable processes


class _FakeProcess:
    """What psutil.process_iter yields; `exe` is None when psutil raised AccessDenied for it."""

    def __init__(self, pid: int, name: str, exe: str | None) -> None:
        self.info = {"pid": pid, "name": name, "exe": exe}


def _patch_processes(monkeypatch: pytest.MonkeyPatch, procs: list[_FakeProcess]) -> None:
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: iter(procs))


def test_the_process_lister_separates_readable_from_unreadable_terminals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_processes(
        monkeypatch,
        [
            _FakeProcess(11, "terminal64.exe", r"C:\MT5\terminal64.exe"),
            _FakeProcess(22, "TERMINAL64.EXE", None),  # path unreadable (e.g. elevated process)
            _FakeProcess(33, "terminal64.exe", ""),
            _FakeProcess(44, "chrome.exe", None),  # not a terminal: never reported
        ],
    )
    lister = PsutilProcessLister()
    readable, unreadable = lister.scan()
    assert readable == [(11, r"C:\MT5\terminal64.exe")]
    assert unreadable == [22, 33]
    assert lister.terminals() == readable  # the old interface is unchanged


def test_discovery_reports_a_running_terminal_it_cannot_locate(tmp_path: Path) -> None:
    result = disc(tmp_path, ProcsWithUnreadable([], [4242])).discover()
    assert result.unreadable_pids == (4242,)
    assert result.running == () and result.candidates == ()  # nothing is claimed about its path


def test_a_lister_without_scan_simply_reports_no_unreadable_terminals(tmp_path: Path) -> None:
    result = disc(tmp_path, Procs([(7, r"C:\MT5\terminal64.exe")])).discover()
    assert result.unreadable_pids == () and [c.running_pid for c in result.running] == [7]
