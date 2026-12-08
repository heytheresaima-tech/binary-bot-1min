from __future__ import annotations

import json
import logging
import shutil
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from binary_bot.configuration.settings import LoggingSettings
from binary_bot.infrastructure.logging.logger import (
    REDACTED,
    configure_logging,
    get_logger,
    install_exception_hooks,
    log_event,
    redact_text,
    redact_value,
    shutdown_logging,
)


def test_redaction_of_free_text_and_mappings() -> None:
    assert "hunter2" not in redact_text("connect login=1 password=hunter2, server=x")
    assert REDACTED in redact_text("token: abc123")
    data = redact_value(
        {"password": "x", "nested": {"api_key": "k", "ok": "v"}, "list": ["secret=zz"]}
    )
    assert data["password"] == REDACTED
    assert data["nested"] == {"api_key": REDACTED, "ok": "v"}
    assert "zz" not in json.dumps(data)


def test_structured_json_line_has_required_fields_and_never_leaks_secrets(tmp_path: Path) -> None:
    logger = configure_logging(LoggingSettings(level="DEBUG"), tmp_path)
    child = get_logger("unit")
    log_event(
        child,
        logging.INFO,
        "signal_rejected",
        "rejected password=topsecret",
        symbol="EURUSD",
        reason="stale",
        password="p",
    )
    try:
        raise ValueError("boom token=abc")
    except ValueError:
        child.exception("failed")
    for handler in logger.handlers:
        handler.flush()
    lines = (tmp_path / "binary_bot.log").read_text(encoding="utf-8").strip().splitlines()
    first, second = (json.loads(line) for line in lines)
    for key in ("timestamp", "severity", "module", "event", "symbol", "message"):
        assert key in first
    assert first["event"] == "signal_rejected"
    assert first["symbol"] == "EURUSD"
    assert first["context"]["reason"] == "stale"
    assert "topsecret" not in lines[0]
    assert first["context"]["password"] == REDACTED
    assert second["exception"]["type"] == "ValueError"
    assert "token=abc" not in lines[1]
    assert "token=" + REDACTED in lines[1]


def test_reconfiguration_does_not_duplicate_handlers(tmp_path: Path) -> None:
    configure_logging(LoggingSettings(), tmp_path)
    logger = configure_logging(LoggingSettings(console=True), tmp_path)
    assert len([h for h in logger.handlers if getattr(h, "_binary_bot_handler", False)]) == 2
    logger = configure_logging(LoggingSettings(), tmp_path)
    assert len([h for h in logger.handlers if getattr(h, "_binary_bot_handler", False)]) == 1


def test_shutdown_releases_the_log_file_so_its_folder_can_be_deleted(tmp_path: Path) -> None:
    logger = configure_logging(LoggingSettings(), tmp_path / "logs")
    get_logger("unit").warning("written before shutdown")
    assert (tmp_path / "logs" / "binary_bot.log").exists()
    ours = [h for h in logger.handlers if getattr(h, "_binary_bot_handler", False)]
    assert ours and all(getattr(h, "stream", None) is not None for h in ours)  # file is open
    shutdown_logging()
    assert [h for h in logger.handlers if getattr(h, "_binary_bot_handler", False)] == []
    assert all(
        getattr(h, "stream", None) is None for h in ours
    )  # the file handle was really closed
    shutdown_logging()  # nothing left to close: harmless
    shutil.rmtree(tmp_path / "logs")  # fails on Windows if the file were still held open
    assert not (tmp_path / "logs").exists()
    get_logger("unit").warning("after shutdown")  # logging after shutdown must not raise
    assert logger.propagate is True  # ... and goes to the root logger (stderr) instead of vanishing


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The process-wide exception hooks are restored after each test."""
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    configure_logging(LoggingSettings(level="DEBUG"), tmp_path)
    yield tmp_path / "binary_bot.log"
    shutdown_logging()


def _records(log_file: Path) -> list[dict[str, Any]]:
    for handler in logging.getLogger("binary_bot").handlers:
        handler.flush()
    return [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines()]


def test_an_uncaught_exception_in_the_main_thread_is_logged_and_reported(hooks: Path) -> None:
    seen: list[tuple[str, str]] = []
    install_exception_hooks(
        lambda origin, exc: seen.append((origin, f"{type(exc).__name__}: {exc}"))
    )
    try:
        raise KeyError("password=hunter2 missing")
    except KeyError:
        sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]
    (record,) = [r for r in _records(hooks) if r["event"] == "uncaught_exception"]
    assert record["severity"] == "CRITICAL" and record["module"] == "binary_bot.uncaught"
    assert record["exception"]["type"] == "KeyError" and "hunter2" not in json.dumps(record)
    assert "Traceback" in record["exception"]["traceback"]  # the traceback is kept for the report
    assert seen == [("main thread", "KeyError: 'password=hunter2 missing'")]


def test_an_uncaught_exception_in_a_worker_thread_names_the_thread(hooks: Path) -> None:
    seen: list[str] = []
    install_exception_hooks(lambda origin, _exc: seen.append(origin))

    def explode() -> None:
        raise RuntimeError("worker failed")

    worker = threading.Thread(target=explode, name="bb-analysis-7")
    worker.start()
    worker.join()
    assert seen == ["thread bb-analysis-7"]
    (record,) = [r for r in _records(hooks) if r["event"] == "uncaught_exception"]
    assert "bb-analysis-7" in record["message"] and record["exception"]["type"] == "RuntimeError"


def test_a_failing_error_callback_does_not_hide_the_original_error(hooks: Path) -> None:
    def broken(_origin: str, _exc: BaseException) -> None:
        raise ValueError("the reporter is broken too")

    install_exception_hooks(broken)
    try:
        raise OSError("disk full")
    except OSError:
        sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]  # must not raise
    messages = [r["message"] for r in _records(hooks)]
    assert "Uncaught exception in main thread" in messages and "error callback failed" in messages


def test_hooks_work_without_a_callback_and_ctrl_c_keeps_the_default_behaviour(
    hooks: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default_calls: list[type[BaseException]] = []
    monkeypatch.setattr(sys, "__excepthook__", lambda exc_type, *_a: default_calls.append(exc_type))
    install_exception_hooks()
    try:
        raise ValueError("no callback registered")
    except ValueError:
        sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]
    assert [r["event"] for r in _records(hooks)] == ["uncaught_exception"]
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)  # the user pressed Ctrl+C
    assert default_calls == [KeyboardInterrupt]
    assert len(_records(hooks)) == 1  # ... which is not an application error
    threading.excepthook(  # a thread that died without an exception value is ignored
        threading.ExceptHookArgs((RuntimeError, None, None, None))
    )
    assert len(_records(hooks)) == 1


def test_the_traceback_handed_to_the_hook_is_the_one_that_is_logged(hooks: Path) -> None:
    def inner_function_that_failed() -> None:
        raise ValueError("raised elsewhere")

    try:
        inner_function_that_failed()
    except ValueError as caught:
        traceback = caught.__traceback__
    detached = ValueError("raised elsewhere")  # same error, but the object carries no traceback
    assert detached.__traceback__ is None
    install_exception_hooks()
    sys.excepthook(ValueError, detached, traceback)
    (record,) = [r for r in _records(hooks) if r["event"] == "uncaught_exception"]
    assert "inner_function_that_failed" in record["exception"]["traceback"]
