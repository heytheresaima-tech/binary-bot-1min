"""Static application constants (nothing here is user-configurable)."""

from __future__ import annotations

APP_NAME = "Binary Bot 1 Min"
APP_DIR_NAME = "BinaryBot1Min"
ORGANIZATION = "heytheresaima-tech"

#: The five logical instruments this product analyses.
SUPPORTED_INSTRUMENTS: tuple[str, ...] = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")

#: Base/quote currencies used to verify broker symbols through MT5 metadata.
INSTRUMENT_CURRENCIES: dict[str, tuple[str, str]] = {
    "EURUSD": ("EUR", "USD"),
    "GBPUSD": ("GBP", "USD"),
    "USDJPY": ("USD", "JPY"),
    "USDCHF": ("USD", "CHF"),
    "AUDUSD": ("AUD", "USD"),
}

#: Human readable names, e.g. "EUR/USD".
INSTRUMENT_DISPLAY: dict[str, str] = {k: f"{v[0]}/{v[1]}" for k, v in INSTRUMENT_CURRENCIES.items()}

SIGNAL_TIMEFRAME = "M1"
SIGNAL_EXPIRY_SECONDS = 60
M1_SECONDS = 60

#: Bar timestamps/offsets in real time zones always sit on a 15-minute grid.
SERVER_OFFSET_QUANTUM_SECONDS = 900

#: Environment variable that overrides the per-user data directory (portable installs, tests).
DATA_DIR_ENV = "BINARY_BOT_DATA_DIR"

DISCLAIMER = (
    "Binary Bot 1 Min is an analysis tool for MANUAL decision support. It never places orders and "
    "never connects to a broker. Signals are not financial advice, carry no guarantee of profit "
    "or accuracy, and the Signal Quality Score is NOT a probability of winning. Trading binary "
    "options and leveraged products can lose your entire stake."
)
