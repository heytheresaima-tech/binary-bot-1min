"""Exception hierarchy. Every error raised deliberately by this application derives from BinaryBotError."""

from __future__ import annotations


class BinaryBotError(Exception):
    """Base class for all application errors."""


class ConfigurationError(BinaryBotError):
    """Invalid or unreadable configuration."""


class DatabaseError(BinaryBotError):
    """Local persistence failure."""


class DataIntegrityError(BinaryBotError):
    """Market data failed validation and must not be used for analysis."""


class StrategyError(BinaryBotError):
    """A strategy module failed while evaluating."""


class MT5Error(BinaryBotError):
    """Base class for MetaTrader 5 integration errors."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class MT5NotAvailableError(MT5Error):
    """The MetaTrader5 Python package cannot be used (not Windows x64, or not installed)."""


class TerminalNotFoundError(MT5Error):
    """No usable MetaTrader 5 terminal executable could be discovered."""


class MT5ConnectionError(MT5Error):
    """Initialising or talking to the terminal failed."""


class SymbolMappingError(MT5Error):
    """A logical instrument could not be mapped to a verified broker symbol."""
