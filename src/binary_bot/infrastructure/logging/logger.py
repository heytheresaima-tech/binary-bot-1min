"""Structured (JSON-lines) logging with redaction of sensitive values and rotating files."""

from __future__ import annotations

import json
import logging
import re
import sys
import threading
import traceback
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from types import TracebackType
from typing import Any

from binary_bot.configuration.settings import LoggingSettings

ROOT_LOGGER_NAME = "binary_bot"
_HANDLER_TAG = "_binary_bot_handler"

_SENSITIVE_KEY = re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|authorization)")
_SENSITIVE_PAIR = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization)\b(\s*[=:]\s*)([^\s,;&]+)"
)
REDACTED = "***REDACTED***"


def redact_text(text: str) -> str:
    """Mask `password=...`-style pairs inside free text."""
    return _SENSITIVE_PAIR.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)


def redact_value(value: Any, key: str | None = None) -> Any:
    if key is not None and _SENSITIVE_KEY.search(key):
        return REDACTED
    if isinstance(value, Mapping):
        return {str(k): redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact_value(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class SensitiveDataFilter(logging.Filter):
    """Never let credentials reach a log sink."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = redact_text(message)
        record.args = None
        context = getattr(record, "context", None)
        if context:
            record.context = redact_value(context)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line: timestamp, severity, module, symbol, event id, exception, context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "severity": record.levelname,
            "module": record.name,
            "event": getattr(record, "event", None) or "log",
            "symbol": getattr(record, "symbol", None),
            "message": record.getMessage(),
            "thread": record.threadName,
        }
        context = getattr(record, "context", None)
        if context:
            payload["context"] = context
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc_value, exc_tb = record.exc_info
            payload["exception"] = {
                "type": exc_type.__name__,
                "message": redact_text(str(exc_value)),
                "traceback": redact_text(
                    "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                ),
            }
        return json.dumps(payload, default=str, ensure_ascii=False)


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str,
    *,
    symbol: str | None = None,
    exc_info: bool | BaseException | None = None,
    **context: Any,
) -> None:
    """Emit a structured event: stable `event` identifier, optional symbol and diagnostic context."""
    logger.log(
        level,
        message,
        exc_info=exc_info,
        extra={"event": event, "symbol": symbol, "context": context or None},
    )


def configure_logging(settings: LoggingSettings, log_dir: Path) -> logging.Logger:
    """(Re)configure the application logger. Safe to call repeatedly."""
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    logger.setLevel(getattr(logging, settings.level))
    logger.propagate = False
    shutdown_logging()

    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = TimedRotatingFileHandler(
        log_dir / "binary_bot.log",
        when="midnight",
        backupCount=settings.retention_days,
        encoding="utf-8",
        utc=True,
        delay=True,
    )
    handlers: list[logging.Handler] = [file_handler]
    if settings.console:
        handlers.append(logging.StreamHandler(sys.stderr))
    for handler in handlers:
        handler.setFormatter(JsonFormatter())
        handler.addFilter(SensitiveDataFilter())
        setattr(handler, _HANDLER_TAG, True)
        logger.addHandler(handler)
    return logger


def shutdown_logging() -> None:
    """Close and detach the application's log handlers (releases the log file, e.g. for deletion).

    Records logged afterwards propagate to the root logger again instead of vanishing.
    """
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    for handler in list(logger.handlers):
        if getattr(handler, _HANDLER_TAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.propagate = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(
        f"{ROOT_LOGGER_NAME}.{name}" if not name.startswith(ROOT_LOGGER_NAME) else name
    )


def install_exception_hooks(on_error: Callable[[str, BaseException], None] | None = None) -> None:
    """Route uncaught exceptions (main and worker threads) to the log instead of crashing silently."""
    logger = get_logger("uncaught")

    def _handle(exc: BaseException, origin: str) -> None:
        log_event(
            logger,
            logging.CRITICAL,
            "uncaught_exception",
            f"Uncaught exception in {origin}",
            exc_info=exc,
        )
        if on_error is not None:
            try:
                on_error(origin, exc)
            except Exception:
                logger.exception("error callback failed")

    def _sys_hook(
        exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        exc.__traceback__ = tb
        _handle(exc, "main thread")

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            args.exc_value.__traceback__ = args.exc_traceback
            _handle(args.exc_value, f"thread {args.thread.name if args.thread else '?'}")

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
