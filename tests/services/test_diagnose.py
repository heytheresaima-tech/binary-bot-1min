"""`--diagnose`: the real engine for a while against a (simulated) terminal, then a shareable report.

The simulated terminal is a test double; these tests prove the run's behaviour and the report's safety
(attach-only, user data untouched, no personal data), not compatibility with a real terminal.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from binary_bot.configuration.settings import AppSettings, SettingsStore, TerminalSettings
from binary_bot.infrastructure.mt5.api import RealMt5Api
from binary_bot.main import EXIT_FAILED, EXIT_OK, EXIT_USAGE, Options, run_diagnose
from fixtures.fake_mt5 import EXE, FakeDiscovery, FakeMt5Api
from fixtures.realtime_mt5_module import RealtimeMt5Module

FIVE = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")
BROKERS = {pair: pair + "m" for pair in FIVE}
OWN_THREADS = ("bb-mt5", "bb-scheduler", "bb-health", "bb-analysis", "bb-stall")


@pytest.fixture(autouse=True)
def _no_leaked_threads() -> Iterator[None]:
    yield
    deadline = time.monotonic() + 5.0
    while True:
        leftovers = [t.name for t in threading.enumerate() if t.name.startswith(OWN_THREADS)]
        if not leftovers or time.monotonic() > deadline:
            break
        time.sleep(0.02)
    assert not leftovers, f"threads left running after the run: {leftovers}"


def healthy_api() -> RealMt5Api:
    return RealMt5Api(RealtimeMt5Module(BROKERS, now=time.time))


def run(tmp_path: Path, **kwargs: Any) -> tuple[int, dict[str, Any], str, Path]:
    out = tmp_path / "out" / "diag.json"
    kwargs.setdefault("duration_s", 7.0)
    kwargs.setdefault("output", out)
    code = run_diagnose(Options(data_dir=tmp_path / "data"), **kwargs)
    target = kwargs["output"]
    data = json.loads(target.read_text(encoding="utf-8"))
    return code, data, target.with_suffix(".txt").read_text(encoding="utf-8"), target


def checks(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for check in data["checks"]:
        found.setdefault(check["name"], []).append(check)
    return found


# ---------------------------------------------------------------------------- a healthy run


def test_the_text_lists_the_real_connection_events_newest_first_under_their_column_names(
    tmp_path: Path,
) -> None:
    """The events come from the real repositories (not hand-made dicts), so their keys are the real ones."""
    _, data, text, _ = run(
        tmp_path, api=healthy_api(), discovery=FakeDiscovery([EXE], running=[(777, EXE)])
    )
    lines = text.splitlines()
    heading = next(i for i, x in enumerate(lines) if x.startswith("Recent connection events"))
    assert lines[heading].endswith(
        "(newest first; occurred_at_utc | old_state | new_state | reason | detail)"
    )
    first = lines[heading + 1]
    assert "| CONNECTING | CONNECTED |" in first  # the latest transition is listed first
    newest_first = [e["new_state"] for e in data["events"]["connection"]]
    assert newest_first[0] == "CONNECTED" and newest_first[-1] == "DISCOVERING"
    assert re.search(r"server time = UTC [+-]\d+\.\d\d h", text)  # signed, never a bare "UTC 2.0 h"


def test_a_diagnose_run_against_a_healthy_terminal_writes_json_and_text(tmp_path: Path) -> None:
    code, data, text, target = run(
        tmp_path, api=healthy_api(), discovery=FakeDiscovery([EXE], running=[(777, EXE)])
    )
    assert target.exists() and target.with_suffix(".txt").exists()
    assert data["mode"] == "headless diagnose run" and data["schema"] == 1
    assert 7.0 <= data["observed_s"] < 30.0  # it states how long it really looked
    assert "| observed for 7 s" in text.splitlines()[1]
    assert data["connection"]["state"] == "CONNECTED"
    assert data["connection"]["reused_running_terminal"] is True
    assert data["connection"]["launched_by_this_application"] is False
    rows = {row["symbol"]: row for row in data["symbols"]}
    assert set(rows) == set(FIVE)
    assert all(
        row["broker_symbol"] == BROKERS[s] and row["bars_stored"] >= 1000 for s, row in rows.items()
    )
    found = checks(data)
    assert found["Five-symbol discovery"][0]["status"] == "PASS"
    assert found["Server-time offset"][0]["status"] == "PASS"
    assert found["Server-time offset"][0]["data"]["offset_hours"] == 2.0
    assert (
        all(c["status"] == "PASS" for c in found["Closed candles"])
        and len(found["Closed candles"]) == 5
    )
    assert "Binary Bot 1 Min - diagnostics report" in text and "EURUSD" in text
    failed = [c["name"] for c in data["checks"] if c["status"] == "FAIL"]
    assert code == (EXIT_FAILED if failed else EXIT_OK)  # the exit code reflects the verdict
    assert data["verdict"]["failed"] == len(failed)


def test_the_run_reports_how_long_each_metatrader_function_took(tmp_path: Path) -> None:
    _, data, _, _ = run(
        tmp_path, api=healthy_api(), discovery=FakeDiscovery([EXE], running=[(777, EXE)])
    )
    functions = data["mt5_calls"]["by_function"]
    assert {
        "initialize",
        "terminal_info",
        "symbols_get",
        "symbol_info_tick",
        "copy_rates_from_pos",
    } <= set(functions)
    assert all(stat["max_ms"] >= 0 and stat["calls"] >= 1 for stat in functions.values())


# ------------------------------------------------------------------- safety: attach only, read only


def test_the_run_never_launches_a_terminal_even_if_the_users_settings_allow_it(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "data"
    SettingsStore(folder / "config.json").save(
        AppSettings(terminal=TerminalSettings(auto_launch=True, close_terminal_on_exit=True))
    )
    api = FakeMt5Api()
    code, data, _, _ = run(
        tmp_path,
        api=api,
        discovery=FakeDiscovery([EXE], running=[]),
        duration_s=4.0,
        error_grace_s=0.5,
    )
    assert api.init_calls == [], "a terminal was launched or attached to although none was running"
    assert (
        data["connection"]["state"] == "ERROR"
        and data["connection"]["reason"] == "terminal_not_running"
    )
    assert code == EXIT_FAILED
    assert any("auto-launch" in n.lower() or "attach" in n.lower() for n in data["notes"])


def test_allow_launch_lets_the_run_start_a_terminal_when_none_is_running(tmp_path: Path) -> None:
    api = FakeMt5Api()
    run(
        tmp_path,
        api=api,
        discovery=FakeDiscovery([EXE], running=[]),
        duration_s=3.0,
        error_grace_s=0.5,
        allow_launch=True,
    )
    assert api.init_calls and api.init_calls[0][0] == EXE


def test_the_run_never_closes_the_terminal_whatever_the_settings_say(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    SettingsStore(folder / "config.json").save(
        AppSettings(terminal=TerminalSettings(close_terminal_on_exit=True))
    )
    _, data, _, _ = run(
        tmp_path,
        api=healthy_api(),
        discovery=FakeDiscovery([EXE], running=[(777, EXE)]),
        duration_s=4.0,
    )
    assert data["settings"]["close_terminal_on_exit"] is False


def test_the_users_settings_and_data_folder_are_left_exactly_as_they_were(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    config = folder / "config.json"
    folder.mkdir()
    config.write_text("{ damaged settings", encoding="utf-8")  # load() would rename this file
    before = config.read_bytes()
    out = tmp_path / "somewhere" / "diag.json"
    _, data, _, _ = run(
        tmp_path,
        api=healthy_api(),
        discovery=FakeDiscovery([EXE], running=[(777, EXE)]),
        duration_s=4.0,
        output=out,
    )
    assert config.read_bytes() == before and [p.name for p in folder.iterdir()] == ["config.json"]
    assert any("untouched" in n for n in data["notes"])  # and the report says so


def test_the_default_output_goes_to_the_reports_folder_of_the_data_directory(
    tmp_path: Path,
) -> None:
    api = FakeMt5Api()
    code = run_diagnose(
        Options(data_dir=tmp_path / "data"),
        duration_s=3.0,
        api=api,
        discovery=FakeDiscovery([]),
        error_grace_s=0.5,
    )
    reports = sorted((tmp_path / "data" / "reports").glob("diagnostics-*.json"))
    assert len(reports) == 1 and reports[0].with_suffix(".txt").exists() and code == EXIT_FAILED


# --------------------------------------------------------------------------- no terminal at all


def test_a_missing_terminal_gives_a_clear_report_and_stops_early(tmp_path: Path) -> None:
    started = time.monotonic()
    code, data, text, _ = run(
        tmp_path, api=FakeMt5Api(), discovery=FakeDiscovery([]), duration_s=60.0, error_grace_s=1.0
    )
    assert time.monotonic() - started < 20.0, (
        "it must not wait the whole duration for a terminal that is not there"
    )
    assert code == EXIT_FAILED
    assert data["connection"]["state"] == "ERROR"
    assert "No MetaTrader 5 terminal found" in data["connection"]["detail"]
    terminal = checks(data)["Terminal connected to its trade server"][0]
    assert terminal["status"] == "FAIL" and "No MetaTrader 5 terminal found" in terminal["detail"]
    assert any("stopped early" in n for n in data["notes"])
    assert data["observed_s"] < 20.0  # what was observed, not the 60 s that were asked for
    assert "FAIL" in text.splitlines()[2] or "failed" in text.splitlines()[2]


# ----------------------------------------------------------------------------- interruption


def test_ctrl_c_still_produces_a_report(tmp_path: Path) -> None:
    calls = {"n": 0}

    def sleep(seconds: float) -> None:
        calls["n"] += 1
        if calls["n"] >= 6:
            raise KeyboardInterrupt
        time.sleep(0.05)

    _, data, _, _ = run(
        tmp_path,
        api=healthy_api(),
        discovery=FakeDiscovery([EXE], running=[(777, EXE)]),
        duration_s=60.0,
        sleep=sleep,
    )
    assert any("interrupted" in n for n in data["notes"])
    assert 0.0 < data["observed_s"] < 30.0
    assert data["connection"]["state"] in {
        "CONNECTED",
        "CONNECTING",
        "DISCOVERING",
        "STARTING_TERMINAL",
    }


# ---------------------------------------------------------------------------- privacy


def test_the_report_files_contain_no_user_name_and_no_account_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A distinctive account name in the home folder, the environment and the data path must not survive."""
    for variable in ("USERNAME", "USER", "LOGNAME"):
        monkeypatch.setenv(variable, "Zoltan")
    monkeypatch.setenv("COMPUTERNAME", "ZOLTAN-DESKTOP")
    monkeypatch.setenv("HOME", "/home/Zoltan")  # where the default data folder is derived from
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\Zoltan\AppData\Local")
    code, data, text, target = run(
        tmp_path,
        api=healthy_api(),
        discovery=FakeDiscovery(
            [r"C:\Users\Zoltan\AppData\Local\Programs\MT5\terminal64.exe"],
            running=[(777, r"C:\Users\Zoltan\AppData\Local\Programs\MT5\terminal64.exe")],
        ),
        duration_s=4.0,
    )
    blob = target.read_text(encoding="utf-8") + text
    assert "zoltan" not in blob.lower(), "the account or computer name leaked into the report"
    assert "<user>" in blob and "password" not in blob.lower()
    assert code in (EXIT_OK, EXIT_FAILED)

    def keys(value: object) -> set[str]:
        if isinstance(value, dict):
            return {str(k) for k in value} | {k for v in value.values() for k in keys(v)}
        if isinstance(value, list):
            return {k for v in value for k in keys(v)}
        return set()

    assert not ({"login", "password", "balance", "equity", "account", "server"} & keys(data))


# ------------------------------------------------------------------------------- bad output


def test_an_unwritable_output_location_is_a_usage_error_not_a_crash(tmp_path: Path) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where a folder is needed", encoding="utf-8")
    code = run_diagnose(
        Options(data_dir=tmp_path / "data"),
        duration_s=2.0,
        output=blocker / "diag.json",
        api=FakeMt5Api(),
        discovery=FakeDiscovery([]),
        error_grace_s=0.5,
    )
    assert code == EXIT_USAGE
