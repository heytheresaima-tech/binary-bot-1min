"""Locate a MetaTrader 5 terminal without launching anything.

Sources, in order of preference:
  1. manual path override from Settings (validated; if it does not exist the error is reported in the
     result and another terminal is used instead, which is only logged - audit finding F18);
  2. a terminal that is already running (reused - this is what prevents duplicate instances);
  3. the Windows registry (uninstall entries of MetaQuotes and broker-branded installers);
  4. MetaQuotes data folders (%APPDATA%\\MetaQuotes\\Terminal\\<hash>\\origin.txt records the install dir);
  5. common installation directories.

All environment access goes through small injectable probes so the logic is unit-testable on any
OS; the real probes (psutil, winreg) are only exercised on Windows.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import psutil

_log = logging.getLogger("binary_bot.mt5.discovery")

TERMINAL_EXE = "terminal64.exe"
_SOURCE_RANK = {"manual": 0, "running": 1, "registry": 2, "metaquotes_data": 3, "common_path": 4}


@dataclass(frozen=True, slots=True)
class TerminalCandidate:
    path: str  # full path of terminal64.exe
    source: str
    running_pid: int | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    candidates: tuple[TerminalCandidate, ...]
    running: tuple[TerminalCandidate, ...]
    manual_error: str | None = None
    #: terminal64.exe processes that exist but whose location Windows would not tell us (typically a
    #: terminal started as administrator). They are running, so launching "another" would duplicate them.
    unreadable_pids: tuple[int, ...] = ()

    @property
    def best(self) -> TerminalCandidate | None:
        return self.candidates[0] if self.candidates else None


class ProcessLister(Protocol):
    def terminals(self) -> list[tuple[int, str]]:
        """(pid, executable path) of every running terminal64.exe."""
        ...


class RegistryReader(Protocol):
    def install_locations(self) -> list[str]: ...


class PsutilProcessLister:
    def scan(self) -> tuple[list[tuple[int, str]], list[int]]:
        """(readable terminals as (pid, exe path), pids of terminals whose path could not be read)."""
        found: list[tuple[int, str]] = []
        unreadable: list[int] = []
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                exe = proc.info.get("exe") or ""
                pid = int(proc.info["pid"])
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if name != TERMINAL_EXE:
                continue
            if exe:
                found.append((pid, str(exe)))
            else:  # psutil reports exe=None when Windows denies access to the process
                unreadable.append(pid)
        return found, unreadable

    def terminals(self) -> list[tuple[int, str]]:
        return self.scan()[0]


class WinRegistryReader:
    """Reads uninstall entries that look like a MetaTrader installation (Windows only)."""

    _ROOTS = (
        ("HKLM", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ("HKLM", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        ("HKCU", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )

    def install_locations(self) -> list[str]:
        if not _is_windows():
            return []
        winreg: Any = importlib.import_module("winreg")  # only exists on Windows
        hives = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}
        out: list[str] = []
        for hive_name, subkey in self._ROOTS:
            try:
                root = winreg.OpenKey(hives[hive_name], subkey)
            except OSError:
                continue
            with root:
                index = 0
                while True:
                    try:
                        name = winreg.EnumKey(root, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(root, name) as entry:
                            display = self._value(winreg, entry, "DisplayName")
                            if not any(t in display.lower() for t in ("metatrader", "mt5")):
                                continue
                            for field in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                value = self._value(winreg, entry, field).strip().strip('"')
                                if not value:
                                    continue
                                path = Path(value.split(",")[0].strip('"'))
                                out.append(str(path if path.suffix == "" else path.parent))
                    except OSError:
                        continue
        return out

    @staticmethod
    def _value(winreg: Any, key: Any, name: str) -> str:
        try:
            value, _ = winreg.QueryValueEx(key, name)
        except OSError:
            return ""
        return str(value) if value is not None else ""


def _is_windows() -> bool:
    return sys.platform == "win32"


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


class TerminalDiscovery:
    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        processes: ProcessLister | None = None,
        registry: RegistryReader | None = None,
    ) -> None:
        self._env = dict(os.environ) if env is None else dict(env)
        self._processes = processes or PsutilProcessLister()
        self._registry = registry or WinRegistryReader()

    # ------------------------------------------------------------------ public
    def _scan_processes(self) -> tuple[list[tuple[int, str]], list[int]]:
        """Running terminals with a known path, and those without (one pass over the process list)."""
        try:
            scan = getattr(self._processes, "scan", None)
            if callable(scan):
                found, unreadable = scan()
                return list(found), list(unreadable)
            return list(self._processes.terminals()), []
        except Exception:
            _log.warning("could not enumerate running processes", exc_info=True)
            return [], []

    def running_terminals(self) -> list[TerminalCandidate]:
        return [TerminalCandidate(exe, "running", pid) for pid, exe in self._scan_processes()[0]]

    def discover(self, manual_path: str | None = None) -> DiscoveryResult:
        """Gather candidates; the first is the recommended one. Never launches anything."""
        seen: dict[str, TerminalCandidate] = {}
        manual_error: str | None = None

        def add(cand: TerminalCandidate) -> None:
            key = _norm(cand.path)
            existing = seen.get(key)
            if existing is None or _SOURCE_RANK[cand.source] < _SOURCE_RANK[existing.source]:
                pid = cand.running_pid or (existing.running_pid if existing else None)
                seen[key] = TerminalCandidate(cand.path, cand.source, pid, cand.note)
            elif cand.running_pid and existing.running_pid is None:
                seen[key] = TerminalCandidate(
                    existing.path, existing.source, cand.running_pid, existing.note
                )

        if manual_path:
            manual, manual_error = self._validate_manual(manual_path)
            if manual:
                add(manual)

        found, unreadable = self._scan_processes()
        running = [TerminalCandidate(exe, "running", pid) for pid, exe in found]
        for cand in running:
            add(cand)
        for directory in self._registry_dirs():
            exe = self._exe_in(directory)
            if exe:
                add(TerminalCandidate(exe, "registry"))
        for directory in self._origin_dirs():
            exe = self._exe_in(directory)
            if exe:
                add(TerminalCandidate(exe, "metaquotes_data"))
        for directory in self._common_dirs():
            exe = self._exe_in(directory)
            if exe:
                add(TerminalCandidate(exe, "common_path"))

        ordered = sorted(
            seen.values(),
            key=lambda c: (_SOURCE_RANK[c.source], c.running_pid is None, c.path.lower()),
        )
        running_keys = {_norm(c.path) for c in running}
        running_final = tuple(c for c in ordered if _norm(c.path) in running_keys)
        return DiscoveryResult(tuple(ordered), running_final, manual_error, tuple(unreadable))

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _validate_manual(path: str) -> tuple[TerminalCandidate | None, str | None]:
        p = Path(path)
        if p.is_dir():
            p = p / TERMINAL_EXE
        if not p.is_file():
            return None, f"Configured MT5 path does not exist: {path}"
        note = ""
        if p.name.lower() != TERMINAL_EXE:
            note = f"unexpected file name {p.name!r}; the 64-bit terminal is {TERMINAL_EXE}"
        return TerminalCandidate(str(p), "manual", None, note), None

    @staticmethod
    def _exe_in(directory: str | Path) -> str | None:
        exe = Path(directory) / TERMINAL_EXE
        try:
            return str(exe) if exe.is_file() else None
        except OSError:
            return None

    def _registry_dirs(self) -> Iterable[str]:
        try:
            return self._registry.install_locations()
        except Exception:
            _log.warning("registry probe failed", exc_info=True)
            return []

    def _origin_dirs(self) -> list[str]:
        appdata = self._env.get("APPDATA")
        if not appdata:
            return []
        base = Path(appdata) / "MetaQuotes" / "Terminal"
        out: list[str] = []
        try:
            for origin in base.glob("*/origin.txt"):
                raw = origin.read_bytes()
                text = ""
                for enc in ("utf-16", "utf-8"):
                    try:
                        text = raw.decode(enc).strip().strip("\ufeff")
                        if text:
                            break
                    except UnicodeError:
                        continue
                if text:
                    out.append(text)
        except OSError:
            return out
        return out

    def _common_dirs(self) -> list[str]:
        roots: list[Path] = []
        for var in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            value = self._env.get(var)
            if value:
                roots.append(Path(value))
        local = self._env.get("LOCALAPPDATA")
        if local:
            roots.append(Path(local) / "Programs")
        drive = self._env.get("SystemDrive")
        if drive:
            roots.append(Path(drive + os.sep))
        out: list[str] = []
        for root in roots:
            try:
                if not root.is_dir():
                    continue
                for pattern in ("*MetaTrader*", "*MT5*"):
                    out.extend(str(d) for d in root.glob(pattern) if d.is_dir())
            except OSError:
                continue
        return out
