from __future__ import annotations

import json
import logging
from pathlib import Path

from binary_bot.configuration.settings import LoggingSettings
from binary_bot.infrastructure.logging.logger import (
    REDACTED,
    configure_logging,
    get_logger,
    log_event,
    redact_text,
    redact_value,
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
