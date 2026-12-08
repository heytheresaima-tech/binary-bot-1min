"""The exportable diagnostics report: plain inputs in, a judged, redacted document (JSON and text) out.

The report answers, for someone who cannot look at the machine: is MetaTrader 5 connected, does each of the
five pairs deliver fresh, correctly timed candles, how late is a new candle noticed, how long did the
application freeze and which MetaTrader 5 call was running then. The judging is done by the shared checks
(`binary_bot.diagnostics.checks`); this module only gathers, derives and formats.

It never contains passwords or account data (login, server, balance and the like are never collected), and
the Windows user name and computer name are removed from every string.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.events import HealthReport
from binary_bot.diagnostics.checks import (
    CheckResult,
    CheckStatus,
    check_boundary_detection,
    check_candle_synchronisation,
    check_configured_terminal_path,
    check_forming_candle_is_current_minute,
    check_history,
    check_mt5_call_latency,
    check_server_offset,
    check_symbol_mapping,
    check_terminal_connected,
    check_tick_freshness,
    check_ui_responsiveness,
)
from binary_bot.diagnostics.redact import redact_text
from binary_bot.diagnostics.stall import StallSummary
from binary_bot.infrastructure.mt5.connection import ConnectionSnapshot
from binary_bot.infrastructure.mt5.types import CallStats, mt5_name
from binary_bot.market.candles import CandleArrays
from binary_bot.market.sessions import is_weekly_closure
from binary_bot.market.symbols import SymbolResolution

REPORT_SCHEMA = 1
M1 = 60
DEFAULT_TICK_LIMIT_S = 20.0
DEFAULT_BOUNDARY_LIMIT_S = 3.0
DEFAULT_MIN_BARS = 400
#: `initialize` legitimately takes long when a terminal has to start; every other call should be quick.
CALL_LIMITS_MS = {"initialize": 120_000.0, "symbols_get": 10_000.0, "copy_rates_from_pos": 8_000.0}
AMBIGUOUS_HINT = "choose one in Settings"


@dataclass(frozen=True, slots=True)
class Percentiles:
    n: int
    p50: float | None
    p95: float | None
    max: float | None


@dataclass(frozen=True, slots=True)
class TimingSummary:
    analyses: int
    published_signals: int
    processing_ms: Percentiles
    scheduler_delay_ms: Percentiles  # PC-clock boundary -> the new candle was noticed
    data_latency_ms: Percentiles  # the candle's own open time -> noticed (includes MT5's delay)
    publication_latency_ms: Percentiles  # target candle open -> signal released


@dataclass(frozen=True, slots=True)
class InstrumentDiagnostics:
    symbol: str
    broker_symbol: str | None
    phase: str
    health: str
    health_detail: str
    data_status: str
    data_status_detail: str
    stored_candles: int
    last_closed_open_server: int | None
    forming_open_server: int | None
    tick_age_s: float | None
    bid: float | None
    ask: float | None
    digits: int | None
    point: float | None
    analyses_run: int
    candles_missed: int
    analyses_dropped: int
    last_signal: str
    scheduler_delay_ms: float | None = None  # of the latest analysis
    scheduler_delay_max_ms: float | None = None  # the slowest since the engine started
    processing_ms: float | None = None
    data_latency_ms: float | None = None


@dataclass(frozen=True, slots=True)
class DiagnosticsInputs:
    mode: str
    duration_s: float | None
    connection: ConnectionSnapshot
    clock: ClockDiagnostics
    instruments: tuple[InstrumentDiagnostics, ...]
    candles: Mapping[str, CandleArrays]
    gateway: CallStats
    timing: TimingSummary
    stalls: StallSummary
    health: HealthReport
    connection_events: tuple[Mapping[str, object], ...] = ()
    operational_events: tuple[Mapping[str, object], ...] = ()
    settings: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DiagnosticReport:
    schema: int
    generated_at_utc: str
    mode: str
    observed_s: float | None
    application: Mapping[str, object]
    connection: Mapping[str, object]
    clock: Mapping[str, object]
    symbols: tuple[Mapping[str, object], ...]
    timing: Mapping[str, object]
    mt5_calls: Mapping[str, object]
    ui_responsiveness: Mapping[str, object]
    checks: tuple[CheckResult, ...]
    events: Mapping[str, object]
    settings: Mapping[str, object]
    verdict: Mapping[str, int]
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "generated_at_utc": self.generated_at_utc,
            "mode": self.mode,
            "observed_s": self.observed_s,
            "verdict": dict(self.verdict),
            "application": dict(self.application),
            "connection": dict(self.connection),
            "clock": dict(self.clock),
            "symbols": [dict(row) for row in self.symbols],
            "timing": dict(self.timing),
            "mt5_calls": dict(self.mt5_calls),
            "ui_responsiveness": dict(self.ui_responsiveness),
            "checks": [
                {"name": c.name, "status": c.status.value, "detail": c.detail, "data": dict(c.data)}
                for c in self.checks
            ],
            "events": dict(self.events),
            "settings": dict(self.settings),
            "notes": list(self.notes),
        }

    def to_text(self) -> str:
        return render_text(self)


# --------------------------------------------------------------------------------- helpers


def _clean(value: Any) -> Any:
    """Redact every string; NaN and infinity become null so the JSON stays strict."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _percentiles(p: Percentiles) -> dict[str, object]:
    return {"n": p.n, "p50": p.p50, "p95": p.p95, "max": p.max}


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat()


def _setting(inputs: DiagnosticsInputs, key: str, default: float) -> float:
    value = inputs.settings.get(key)
    return float(value) if isinstance(value, (int, float)) else default


def _prefixed(result: CheckResult, pair: str) -> CheckResult:
    return CheckResult(
        result.name, result.status, f"{pair}: {result.detail}", {**result.data, "pair": pair}
    )


# ---------------------------------------------------------------------------------- builder


def _symbol_rows(inputs: DiagnosticsInputs, now: datetime) -> list[dict[str, object]]:
    offset = inputs.clock.server_offset_seconds
    rows: list[dict[str, object]] = []
    for item in inputs.instruments:
        row: dict[str, object] = {
            "symbol": item.symbol,
            "broker_symbol": item.broker_symbol,
            "phase": item.phase,
            "health": item.health,
            "health_detail": item.health_detail,
            "data_status": item.data_status,
            "data_status_detail": item.data_status_detail,
            "bars_stored": item.stored_candles,
            "last_closed_open_server": item.last_closed_open_server,
            "last_closed_open_utc": None,
            "last_closed_age_s": None,
            "forming_open_server": item.forming_open_server,
            "expected_open_server": None,
            "forming_lag_minutes": None,
            "tick_age_s": item.tick_age_s,
            "bid": item.bid,
            "ask": item.ask,
            "spread_points": (
                None
                if item.bid is None or item.ask is None or not item.point
                else round((item.ask - item.bid) / item.point, 1)
            ),
            "digits": item.digits,
            "analyses_run": item.analyses_run,
            "candles_missed": item.candles_missed,
            "analyses_dropped": item.analyses_dropped,
            "last_signal": item.last_signal,
            "last_scheduler_delay_ms": item.scheduler_delay_ms,
            "max_scheduler_delay_ms": item.scheduler_delay_max_ms,
            "last_processing_ms": item.processing_ms,
            "last_data_latency_ms": item.data_latency_ms,
        }
        if offset is not None:
            expected = int((now.timestamp() + offset) // M1 * M1)
            row["expected_open_server"] = expected
            if item.forming_open_server is not None:
                row["forming_lag_minutes"] = (expected - item.forming_open_server) // M1
            if item.last_closed_open_server is not None:
                closed_utc = item.last_closed_open_server - offset
                row["last_closed_open_utc"] = _iso(closed_utc)
                row["last_closed_age_s"] = round(now.timestamp() - (closed_utc + M1), 1)
        rows.append(row)
    return rows


def _resolutions(inputs: DiagnosticsInputs) -> dict[str, SymbolResolution]:
    found: dict[str, SymbolResolution] = {}
    for item in inputs.instruments:
        if item.broker_symbol is not None:
            found[item.symbol] = SymbolResolution(
                item.symbol, item.broker_symbol, "exact", True, False, (), item.broker_symbol
            )
        elif AMBIGUOUS_HINT in item.health_detail:
            found[item.symbol] = SymbolResolution(
                item.symbol, "(several names)", "variant", False, True, (), item.health_detail
            )
        else:
            found[item.symbol] = SymbolResolution(
                item.symbol, None, "missing", False, False, (), item.health_detail
            )
    return found


def _checks(inputs: DiagnosticsInputs, now: datetime) -> list[CheckResult]:
    results: list[CheckResult] = []
    snapshot = inputs.connection
    terminal = snapshot.terminal
    if snapshot.notice:
        results.append(check_configured_terminal_path(snapshot.notice))
    if terminal is None:
        results.append(
            CheckResult(
                "Terminal connected to its trade server",
                CheckStatus.FAIL,
                f"no terminal information ({snapshot.state.value}: {snapshot.reason}) {snapshot.detail}".strip(),
            )
        )
    else:
        results.append(
            check_terminal_connected(
                connected=terminal.connected,
                build=terminal.build,
                max_bars=terminal.max_bars,
                ping_ms=terminal.ping_ms,
                needed_bars=int(_setting(inputs, "history_bars", 2000)),
                min_bars=int(_setting(inputs, "min_history_bars", 600)),
            )
        )
    expected = [i.symbol for i in inputs.instruments]
    results.append(check_symbol_mapping(_resolutions(inputs), expected))
    min_bars = int(_setting(inputs, "history_check_min_bars", DEFAULT_MIN_BARS))
    for item in inputs.instruments:
        closed = inputs.candles.get(item.symbol)
        if closed is not None and item.forming_open_server is not None:
            results.append(
                _prefixed(
                    check_history(closed, item.forming_open_server, min_bars=min_bars), item.symbol
                )
            )
    results.append(check_server_offset(inputs.clock))
    limit = _setting(inputs, "tick_limit_s", DEFAULT_TICK_LIMIT_S)
    for item in inputs.instruments:
        if item.forming_open_server is not None:
            results.append(
                _prefixed(
                    check_forming_candle_is_current_minute(
                        item.forming_open_server,
                        now,
                        inputs.clock.server_offset_seconds,
                        tick_age_s=item.tick_age_s,
                        tick_limit_s=limit,
                    ),
                    item.symbol,
                )
            )
    ages = {i.symbol: i.tick_age_s for i in inputs.instruments if i.broker_symbol is not None}
    results.append(check_tick_freshness(ages, limit_s=limit, weekly_closure=is_weekly_closure(now)))
    opens = {
        i.symbol: i.forming_open_server
        for i in inputs.instruments
        if i.forming_open_server is not None
    }
    results.append(check_candle_synchronisation(opens))
    # The slowest detection of each pair over the whole run, not just its latest one: a late candle at the
    # first boundary of a 150 s run must still count.
    delays = {
        i.symbol: i.scheduler_delay_max_ms / 1000.0
        for i in inputs.instruments
        if i.scheduler_delay_max_ms is not None
    }
    results.append(
        check_boundary_detection(
            delays,
            limit_s=_setting(inputs, "boundary_limit_s", DEFAULT_BOUNDARY_LIMIT_S),
            missed={i.symbol: i.candles_missed for i in inputs.instruments},
        )
    )
    stalls = inputs.stalls
    results.append(
        check_ui_responsiveness(
            max_ms=stalls.max_ms, count=stalls.count, explanation=stalls.describe()
        )
    )
    slowest = {mt5_name(name): stat.max_ms for name, stat in inputs.gateway.by_function.items()}
    results.append(check_mt5_call_latency(slowest, limits_ms=CALL_LIMITS_MS))
    return results


def _connection_section(inputs: DiagnosticsInputs) -> dict[str, object]:
    snap = inputs.connection
    terminal = snap.terminal
    section: dict[str, object] = {
        "state": snap.state.value,
        "reason": snap.reason,
        "detail": snap.detail,
        "attempt": snap.attempt,
        "terminal_path": snap.terminal_path,
        "reused_running_terminal": snap.reused_running_terminal,
        "launched_by_this_application": snap.launched_by_us,
        "notice": snap.notice,
    }
    if terminal is not None:
        section["terminal"] = {
            "connected_to_trade_server": terminal.connected,
            "build": terminal.build,
            "max_bars_in_chart": terminal.max_bars,
            "ping_ms": terminal.ping_ms,
            "company": terminal.company,
            "name": terminal.name,
            "install_path": terminal.path,
            "data_path": terminal.data_path,
        }
    return section


def _clock_section(clock: ClockDiagnostics) -> dict[str, object]:
    return {
        "status": clock.status.value,
        "server_offset_seconds": clock.server_offset_seconds,
        "server_offset_hours": None
        if clock.server_offset_seconds is None
        else round(clock.server_offset_seconds / 3600.0, 2),
        "skew_ms": clock.skew_ms,
        "fresh_tick_samples": clock.sample_count,
        "pc_utc_offset_seconds": clock.local_utc_offset.total_seconds(),
        "warnings": list(clock.warnings),
    }


def _calls_section(stats: CallStats) -> dict[str, object]:
    return {
        "calls": stats.calls,
        "failures": stats.failures,
        "last_error": stats.last_error,
        "ewma_ms": stats.ewma_latency_ms,
        "by_function": {
            mt5_name(name): {
                "calls": f.calls,
                "failures": f.failures,
                "max_ms": f.max_ms,
                "last_ms": f.last_ms,
            }
            for name, f in sorted(stats.by_function.items())
        },
        "slow_calls": [
            {"name": mt5_name(r.name), "duration_ms": round(r.duration_ms, 1), "failed": r.failed}
            for r in stats.slow_calls
        ],
    }


def build_report(
    inputs: DiagnosticsInputs,
    now_utc: datetime,
    *,
    application: Mapping[str, object] | None = None,
    notes: Sequence[str] = (),
) -> DiagnosticReport:
    checks = _checks(inputs, now_utc)
    counts = {status: sum(1 for c in checks if c.status is status) for status in CheckStatus}
    stalls = inputs.stalls
    cleaned = _clean(
        {
            "application": dict(application or {}),
            "connection": _connection_section(inputs),
            "clock": _clock_section(inputs.clock),
            "symbols": _symbol_rows(inputs, now_utc),
            "timing": {
                "analyses": inputs.timing.analyses,
                "signals_published": inputs.timing.published_signals,
                "processing_ms": _percentiles(inputs.timing.processing_ms),
                "scheduler_delay_ms": _percentiles(inputs.timing.scheduler_delay_ms),
                "data_latency_ms": _percentiles(inputs.timing.data_latency_ms),
                "publication_latency_ms": _percentiles(inputs.timing.publication_latency_ms),
            },
            "mt5_calls": _calls_section(inputs.gateway),
            "ui_responsiveness": {
                "window_s": stalls.window_s,  # null: the whole observation, from the engine's start
                "stall_count": stalls.count,
                "max_stall_ms": stalls.max_ms,
                "worst_stall_after_start_s": stalls.worst_after_start_s,
                "calls_during_worst_stall": [
                    {
                        "name": c.mt5_function,
                        "duration_ms": round(c.duration_ms, 1),
                        "failed": c.failed,
                    }
                    for c in stalls.overlapping_calls
                ],
                "explanation": stalls.describe(),
                "meaning": (
                    "A stall is a time during which ALL Python threads, the window included, did not run. "
                    "If it coincides with a MetaTrader 5 call, that call holds the interpreter lock."
                ),
            },
            "events": {
                "connection": [dict(e) for e in inputs.connection_events],
                "operational": [dict(e) for e in inputs.operational_events],
            },
            "settings": dict(inputs.settings),
            "notes": list(notes),
        }
    )
    redacted_checks = tuple(
        CheckResult(c.name, c.status, redact_text(c.detail), _clean(dict(c.data))) for c in checks
    )
    return DiagnosticReport(
        schema=REPORT_SCHEMA,
        generated_at_utc=now_utc.astimezone(UTC).isoformat(),
        mode=inputs.mode,
        observed_s=None if inputs.duration_s is None else round(inputs.duration_s, 1),
        application=cleaned["application"],
        connection=cleaned["connection"],
        clock=cleaned["clock"],
        symbols=tuple(cleaned["symbols"]),
        timing=cleaned["timing"],
        mt5_calls=cleaned["mt5_calls"],
        ui_responsiveness=cleaned["ui_responsiveness"],
        checks=redacted_checks,
        events=cleaned["events"],
        settings=cleaned["settings"],
        verdict={
            "passed": counts[CheckStatus.PASS],
            "warnings": counts[CheckStatus.WARN],
            "failed": counts[CheckStatus.FAIL],
            "skipped": counts[CheckStatus.SKIP],
        },
        notes=tuple(cleaned["notes"]),
    )


# ------------------------------------------------------------------------------------ files


def text_path_for(json_path: Path) -> Path:
    """The human-readable twin of a JSON report: the same name with ``.txt``."""
    return json_path.with_suffix(".txt")


def write_report(report: DiagnosticReport, json_path: Path) -> tuple[Path, Path]:
    """Write the report as JSON and as text next to each other; returns the paths actually written.

    A name without the ``.json`` extension gets it appended, so the pair is always ``<name>.json`` and
    ``<name>.txt``. Both files are UTF-8 with LF line ends on every platform. ``NaN`` and infinities are
    refused, so the JSON is always valid. Raises ``OSError`` when a file cannot be written; the caller
    decides how to tell the user.
    """
    if json_path.suffix.lower() != ".json":
        json_path = json_path.with_name(json_path.name + ".json")
    text_path = text_path_for(json_path)
    json_text = json.dumps(report.to_dict(), indent=2, allow_nan=False)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json_text, encoding="utf-8", newline="\n")
    text_path.write_text(report.to_text(), encoding="utf-8", newline="\n")
    return json_path, text_path


# ------------------------------------------------------------------------------------ text


def _rows(value: object) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _fmt(value: object, unit: str = "") -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.1f}{unit}"
    return f"{value}{unit}"


def _observed(seconds: float | None) -> str:
    if seconds is None:
        return "an unknown time"
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds / 60:.1f} min"


def render_text(report: DiagnosticReport) -> str:
    v = report.verdict
    lines = [
        "Binary Bot 1 Min - diagnostics report",
        f"generated {report.generated_at_utc} | {report.mode} | observed for {_observed(report.observed_s)}",
        f"VERDICT: {v['failed']} failed, {v['warnings']} warnings, {v['skipped']} skipped, {v['passed']} passed",
        "(a SKIP means nothing could be concluded; it is never a pass)",
        "",
    ]
    app = report.application
    if app:
        lines.append("Application: " + ", ".join(f"{k}={_fmt(val)}" for k, val in app.items()))
        lines.append("")
    c: dict[str, Any] = dict(report.connection)
    lines += [
        "MetaTrader 5 connection",
        f"  state: {c['state']} ({c['reason']}) {c['detail']}".rstrip(),
        f"  terminal path: {_fmt(c['terminal_path'])} | reused running terminal: {c['reused_running_terminal']} "
        f"| launched by this application: {c['launched_by_this_application']}",
    ]
    if c.get("notice"):
        lines.append(f"  NOTICE: {c['notice']}")
    terminal = c.get("terminal")
    if isinstance(terminal, Mapping):
        lines.append(
            f"  terminal: build {terminal['build']}, ping {_fmt(terminal['ping_ms'], ' ms')}, "
            f"{terminal['max_bars_in_chart']} bars per chart, connected to trade server: "
            f"{terminal['connected_to_trade_server']}"
        )
    k: dict[str, Any] = dict(report.clock)
    offset = k["server_offset_hours"]
    server_time = (
        "server time offset not measured yet"
        if offset is None
        else f"server time = UTC {offset:+.2f} h"
    )
    lines += [
        "",
        "Server clock",
        f"  {k['status']}: {server_time}, skew {_fmt(k['skew_ms'], ' ms')}, "
        f"{k['fresh_tick_samples']} fresh ticks",
    ]
    lines += [f"  warning: {w}" for w in k["warnings"]]
    lines += [
        "",
        "Pairs (UTC = the broker's server time minus the measured offset; the JSON file also holds the raw "
        "server epoch seconds)",
    ]
    header = f"  {'pair':7s} {'broker symbol':14s} {'health':9s} {'data':16s} {'bars':>5s} {'tick age':>9s} {'last closed (UTC)':26s} {'age s':>7s} {'lag min':>8s} {'spread pts':>10s}"
    lines.append(header)
    for row in report.symbols:
        lines.append(
            f"  {row['symbol']:7s} {_fmt(row['broker_symbol']):14s} {row['health']:9s} {row['data_status']:16s} "
            f"{row['bars_stored']:>5} {_fmt(row['tick_age_s'], ' s'):>9s} {_fmt(row['last_closed_open_utc']):26s} "
            f"{_fmt(row['last_closed_age_s']):>7s} {_fmt(row['forming_lag_minutes']):>8s} {_fmt(row['spread_points']):>10s}"
        )
    t: dict[str, Any] = dict(report.timing)
    lines += ["", f"Timing ({t['analyses']} analyses, {t['signals_published']} signals published)"]
    for label, key in (
        ("candle noticed after the PC-clock boundary", "scheduler_delay_ms"),
        ("candle noticed after its own open time", "data_latency_ms"),
        ("analysis processing", "processing_ms"),
        ("signal released after the target candle opened", "publication_latency_ms"),
    ):
        p = t[key]
        lines.append(
            f"  {label}: n={p['n']} p50={_fmt(p['p50'], ' ms')} p95={_fmt(p['p95'], ' ms')} max={_fmt(p['max'], ' ms')}"
        )
    calls: dict[str, Any] = dict(report.mt5_calls)
    lines += ["", f"MetaTrader 5 calls ({calls['calls']} calls, {calls['failures']} failed)"]
    by_function: dict[str, dict[str, Any]] = calls["by_function"]
    for name, stat in by_function.items():
        lines.append(
            f"  {name:22s} calls={stat['calls']:<6} failed={stat['failures']:<3} slowest={_fmt(stat['max_ms'], ' ms')}"
        )
    ui: dict[str, Any] = dict(report.ui_responsiveness)
    lines += [
        "",
        "Responsiveness of the Python threads",
        f"  {ui['explanation']}",
    ]
    lines += ["", "Checks"]
    for check in report.checks:
        lines.append(f"  [{check.status.value}] {check.name}: {check.detail}")
    events: dict[str, Any] = dict(report.events)
    for label, key in (
        ("Recent connection events", "connection"),
        ("Recent operational events", "operational"),
    ):
        rows = _rows(events.get(key))
        if rows:
            lines += ["", f"{label} (newest first; {' | '.join(rows[0])})"]
            lines += [f"  {' | '.join(_fmt(x) for x in row.values())}" for row in rows[:15]]
    if report.notes:
        lines += ["", "Notes"] + [f"  {n}" for n in report.notes]
    return "\n".join(lines) + "\n"
