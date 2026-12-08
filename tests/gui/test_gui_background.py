"""BackgroundRunner: off-thread work with GUI-thread results, latest-wins per key, safe shutdown."""

from __future__ import annotations

import threading
import time

import pytest
from pytestqt.qtbot import QtBot

from binary_bot.gui.background import BackgroundRunner

pytestmark = pytest.mark.gui


def test_the_older_result_of_a_key_is_dropped_when_a_newer_job_was_submitted(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    release_first = threading.Event()
    applied: list[str] = []

    def slow() -> str:
        release_first.wait(5)
        return "old"

    runner.submit("search", slow, applied.append)
    runner.submit("search", lambda: "new", applied.append)
    qtbot.waitUntil(lambda: applied == ["new"], timeout=20_000)
    release_first.set()  # the superseded job finishes later and must not overwrite the newer result
    qtbot.waitUntil(lambda: runner.in_flight == 0, timeout=20_000)
    qtbot.wait(50)
    assert applied == ["new"]


def test_different_keys_do_not_cancel_each_other(qtbot: QtBot, runner: BackgroundRunner) -> None:
    applied: list[str] = []
    runner.submit("a", lambda: "A", applied.append)
    runner.submit("b", lambda: "B", applied.append)
    qtbot.waitUntil(lambda: sorted(applied) == ["A", "B"], timeout=20_000)


def test_a_failing_job_reports_its_error_instead_of_crashing(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    errors: list[Exception] = []
    done: list[object] = []

    def boom() -> None:
        raise ValueError("database is locked")

    runner.submit("k", boom, done.append, errors.append)
    qtbot.waitUntil(lambda: bool(errors), timeout=20_000)
    assert isinstance(errors[0], ValueError) and not done
    runner.submit("silent", boom, done.append)  # no error handler: swallowed (and logged), no crash
    qtbot.waitUntil(lambda: runner.in_flight == 0, timeout=20_000)


def test_a_failing_result_callback_does_not_break_the_runner(
    qtbot: QtBot, runner: BackgroundRunner
) -> None:
    applied: list[str] = []

    def bad_callback(_value: str) -> None:
        raise RuntimeError("callback bug")

    runner.submit("one", lambda: "x", bad_callback)
    runner.submit("two", lambda: "y", applied.append)
    qtbot.waitUntil(lambda: applied == ["y"], timeout=20_000)


def test_closing_stops_delivery_and_ignores_new_work(qtbot: QtBot) -> None:
    runner = BackgroundRunner()
    gate = threading.Event()
    applied: list[str] = []
    runner.submit("k", lambda: (gate.wait(0.2), "late")[1], applied.append)
    runner.close()
    runner.submit("after", lambda: "never", applied.append)  # refused
    gate.set()
    qtbot.wait(300)
    assert applied == [] and runner.in_flight == 0


def test_the_pool_is_bounded(qtbot: QtBot) -> None:
    runner = BackgroundRunner(max_threads=2)
    active = 0
    peak = 0
    lock = threading.Lock()

    def job() -> int:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return 1

    done: list[int] = []
    for i in range(8):
        runner.submit(f"job{i}", job, done.append)
    qtbot.waitUntil(lambda: len(done) == 8, timeout=20_000)
    assert peak <= 2
    runner.close()
