"""TEST-ONLY sample inputs for the diagnostics report: one healthy, fully described five-pair market."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import ClockStatus, ConnectionState, HealthStatus
from binary_bot.core.events import HealthReport
from binary_bot.diagnostics.report import (
    DiagnosticsInputs,
    InstrumentDiagnostics,
    Percentiles,
    TimingSummary,
)
from binary_bot.diagnostics.stall import StallSummary
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot
from binary_bot.infrastructure.mt5.types import CallRecord, CallStats, FunctionStats, TerminalStatus
from binary_bot.market.candles import CandleArrays

FIVE = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD")
OFFSET = 7200
NOW = datetime(2027, 1, 18, 10, 30, 20, tzinfo=UTC)  # a Monday, market open
NOW_SERVER = int(NOW.timestamp()) + OFFSET
CURRENT_MINUTE = NOW_SERVER // 60 * 60


def candles(last_closed_open: int, n: int = 600) -> CandleArrays:
    t = last_closed_open - 60 * np.arange(n - 1, -1, -1, dtype=np.int64)
    base = 1.1 + 0.0001 * np.sin(np.arange(n) / 20.0)
    return CandleArrays.from_columns(
        t, base, base + 2e-4, base - 2e-4, base, np.full(n, 40.0), np.full(n, 12.0)
    )


def instrument(symbol: str, **over: object) -> InstrumentDiagnostics:
    values: dict[str, object] = {
        "symbol": symbol,
        "broker_symbol": symbol + "m",
        "phase": "WAITING_FOR_CANDLE",
        "health": "OK",
        "health_detail": "600 closed candles loaded.",
        "data_status": "OK",
        "data_status_detail": "Data complete and current.",
        "stored_candles": 600,
        "last_closed_open_server": CURRENT_MINUTE - 60,
        "forming_open_server": CURRENT_MINUTE,
        "tick_age_s": 0.4,
        "bid": 1.10000,
        "ask": 1.10012,
        "digits": 5,
        "point": 1e-5,
        "analyses_run": 3,
        "candles_missed": 0,
        "analyses_dropped": 0,
        "last_signal": "none yet",
        "scheduler_delay_ms": 320.0,
        "scheduler_delay_max_ms": 540.0,  # the slowest of the run, slower than the latest
        "processing_ms": 14.0,
        "data_latency_ms": 350.0,
    }
    values.update(over)
    return InstrumentDiagnostics(**values)  # type: ignore[arg-type]


def make_inputs(**over: object) -> DiagnosticsInputs:
    instruments = tuple(instrument(s) for s in FIVE)
    values: dict[str, object] = {
        "mode": "headless diagnose run",
        "duration_s": 150.0,
        "connection": ConnectionSnapshot(
            ConnectionState.CONNECTED,
            "connected",
            r"C:\Users\Alice\AppData\Local\Programs\MetaTrader 5\terminal64.exe",
            r"C:\Users\Alice\AppData\Local\Programs\MetaTrader 5\terminal64.exe",
            TerminalStatus(
                True,
                5120,
                100000,
                21.0,
                "Some Broker Ltd",
                "MetaTrader 5",
                r"C:\Users\Alice\AppData\Local\Programs\MetaTrader 5",
                r"C:\Users\Alice\AppData\Roaming\MetaQuotes\Terminal\ABCDEF",
            ),
            0,
            False,
            True,
        ),
        "clock": ClockDiagnostics(ClockStatus.VERIFIED, OFFSET, 180.0, 60, NOW, timedelta(0), ()),
        "instruments": instruments,
        "candles": {s: candles(CURRENT_MINUTE - 60) for s in FIVE},
        "gateway": CallStats(
            1200,
            0,
            3.0,
            4.0,
            "",
            {
                "tick": FunctionStats(900, 0, 12.0, 2.0),
                "initialize": FunctionStats(1, 0, 310.0, 310.0),
            },
            (CallRecord("initialize", 5.0, 310.0, False),),
            None,
        ),
        "timing": TimingSummary(
            analyses=15,
            published_signals=0,
            processing_ms=Percentiles(15, 14.0, 22.0, 31.0),
            scheduler_delay_ms=Percentiles(15, 330.0, 540.0, 610.0),
            data_latency_ms=Percentiles(15, 350.0, 560.0, 640.0),
            publication_latency_ms=Percentiles(0, None, None, None),
        ),
        "stalls": StallSummary(None, 0, 0.0, 0.0, None, ()),
        "health": HealthReport(
            overall=HealthStatus.OK,
            cpu_percent=3.0,
            rss_mb=140.0,
            thread_count=14,
            queue_depth=0,
            queue_capacity=32,
            mt5_response_ms=4.0,
            analysis_ms_p50=14.0,
            analysis_ms_p95=22.0,
            instruments=dict.fromkeys(FIVE, HealthStatus.OK),
            workers_alive=3,
            workers_expected=3,
            messages=(),
        ),
        "connection_events": (
            {
                "at": "2027-01-18T10:28:00+00:00",
                "old": "DISCONNECTED",
                "new": "CONNECTED",
                "reason": "connected",
                "detail": "",
            },
        ),
        "operational_events": (),
        "settings": {"instruments": list(FIVE), "history_bars": 2000, "auto_launch": False},
    }
    values.update(over)
    return DiagnosticsInputs(**values)  # type: ignore[arg-type]
