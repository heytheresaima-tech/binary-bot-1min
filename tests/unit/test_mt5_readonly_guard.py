"""The application only READS from MetaTrader 5: a mechanical guard, not a promise.

The `MetaTrader5` package also contains functions that trade (`order_send`) and functions that read the
account (`account_info`, `positions_get`, ...). The application never needs them, and a future change that
starts using one must fail here and be noticed, instead of slipping in.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "src" / "binary_bot" / "infrastructure" / "mt5" / "api.py"

#: Every MetaTrader5 function the application may call. All of them read market or terminal data, except
#: symbol_select (adds a pair to Market Watch, as a user would) and initialize/shutdown (attach/detach).
ALLOWED = {
    "initialize",
    "shutdown",
    "last_error",
    "terminal_info",
    "symbols_get",
    "symbol_info",
    "symbol_select",
    "symbol_info_tick",
    "copy_rates_from_pos",
}
FORBIDDEN = (
    "order_send",
    "order_check",
    "order_calc_margin",
    "order_calc_profit",
    "positions_get",
    "positions_total",
    "orders_get",
    "orders_total",
    "history_deals_get",
    "history_deals_total",
    "history_orders_get",
    "history_orders_total",
    "account_info",
    "copy_ticks_from",
    "copy_ticks_range",
    "market_book_add",
    "market_book_get",
    "market_book_release",
)
CHECKED_FOLDERS = (
    ROOT / "src",
    ROOT / "tests" / "mt5_live",
    ROOT / "scripts",
)
THIS_FILE = Path(__file__).resolve()


def python_files() -> list[Path]:
    files = [p for folder in CHECKED_FOLDERS for p in folder.rglob("*.py")]
    files += (ROOT / "tests" / "fixtures").glob("live_*.py")
    return sorted(p for p in files if p.resolve() != THIS_FILE)


def test_the_adapter_calls_only_allow_listed_metatrader_functions() -> None:
    source = API.read_text(encoding="utf-8")
    through_call = set(re.findall(r'_call\(\s*"([A-Za-z_]+)"', source))
    direct = set(re.findall(r"\bmt5\.([a-z_]+)\(", source))
    direct |= set(re.findall(r"self\._module\.([a-z_]+)\(", source))
    used = through_call | direct
    assert used, "the scan found nothing: the adapter's call style changed, update this guard"
    assert used <= ALLOWED, f"not allow-listed: {sorted(used - ALLOWED)}"
    assert through_call | {"initialize", "shutdown", "last_error"} == ALLOWED, (
        "the allow-list names a function the adapter no longer uses (or the other way round)"
    )


def test_no_trading_or_account_function_is_named_in_the_code() -> None:
    pattern = re.compile(r"\b(" + "|".join(FORBIDDEN) + r")\b")
    offenders = {
        str(path.relative_to(ROOT)): sorted(set(pattern.findall(path.read_text(encoding="utf-8"))))
        for path in python_files()
        if pattern.search(path.read_text(encoding="utf-8"))
    }
    # The maintainer tool lists the names it looks for in the binary; that is not a call.
    offenders.pop("scripts/inspect_mt5_package.py", None)
    assert offenders == {}, offenders


def test_the_application_never_logs_in_to_an_account() -> None:
    """`initialize(path, timeout=...)` only: no login, password or server argument is ever passed."""
    source = API.read_text(encoding="utf-8")
    assert re.search(r"mt5\.initialize\(path, timeout=timeout_ms\)", source)
    assert not re.search(r"\b(login|password|server)\s*=", source)
    assert not re.search(r"\bmt5\.login\b|\._module\.login\b", source)
