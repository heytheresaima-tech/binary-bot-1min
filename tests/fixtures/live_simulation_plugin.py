"""REHEARSAL of the live-terminal suite against a SIMULATED terminal (a maintainer tool, not run in CI).

    PYTHONPATH=src:tests pytest tests/mt5_live --run-mt5-live -p fixtures.live_simulation_plugin -s
    LIVE_SIM_FAULT=stale_history ... same command: the suite must then FAIL where it should

It puts the clock-driven double of the MetaTrader5 module in place of the real package, pretends a
terminal process is running, and lets the suite run in real time (about 5 minutes). It exists to check
the suite's own logic before it is run on a real terminal. A pass proves nothing about a real terminal.
"""

from __future__ import annotations

import os
import sys
import time

from binary_bot.infrastructure.mt5 import api as mt5_api
from binary_bot.infrastructure.mt5 import discovery
from fixtures.realtime_mt5_module import RealtimeMt5Module

PAIRS = {p: p + "m" for p in ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")}
TERMINAL = "C:\\Simulated\\MT5\\terminal64.exe"

sys.modules["MetaTrader5"] = RealtimeMt5Module(  # type: ignore[assignment]
    PAIRS, now=time.time, fault=os.environ.get("LIVE_SIM_FAULT") or None
)
mt5_api.mt5_package_supported = lambda: True  # type: ignore[assignment]
discovery.PsutilProcessLister.scan = lambda self: ([(4242, TERMINAL)], [])  # type: ignore[method-assign]
