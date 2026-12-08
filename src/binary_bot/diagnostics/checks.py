"""Pure checks that judge real-terminal data: the same functions serve the live-terminal tests and the
diagnostics report, so the rules that decide "this is wrong" are unit-tested here with fake good and bad
data, and only the *data* comes from the owner's machine.

Every check returns a :class:`CheckResult` with a status:

* ``PASS``  the observation matches what the application assumes;
* ``WARN``  worth a look, not wrong (a minute boundary in progress, one quiet pair, ...);
* ``FAIL``  an assumption of the application is contradicted by the data;
* ``SKIP``  nothing can be concluded now (market closed, nothing measured yet). Never counted as a pass.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

import numpy as np

from binary_bot.core.clock import ClockDiagnostics
from binary_bot.core.enums import ClockStatus
from binary_bot.market.candles import CandleArrays, validate_candles
from binary_bot.market.data_quality import contiguity_stats
from binary_bot.market.symbols import SymbolResolution

M1 = 60
OFFSET_QUANTUM_S = 900  # time zones differ from UTC by multiples of 15 minutes
MAX_PLAUSIBLE_OFFSET_S = 14 * 3600


class CheckStatus(StrEnum):
    PASS = "PASS"  # noqa: S105 - a status name, not a credential
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str
    data: Mapping[str, object] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return self.status is CheckStatus.FAIL


def _result(name: str, status: CheckStatus, detail: str, **data: object) -> CheckResult:
    return CheckResult(name, status, detail, data)


# ----------------------------------------------------------------------------------- terminal


def check_terminal_connected(
    *,
    connected: bool,
    build: int,
    max_bars: int,
    ping_ms: float | None,
    needed_bars: int,
    min_bars: int,
) -> CheckResult:
    """Connected to the trade server, and keeping enough bars per chart for the application's history."""
    name = "Terminal connected to its trade server"
    data = {"build": build, "max_bars": max_bars, "ping_ms": ping_ms}
    if not connected:
        return _result(
            name,
            CheckStatus.FAIL,
            "the terminal is running but not connected to its trade server: log in inside MetaTrader 5",
            **data,
        )
    if max_bars and max_bars < min_bars:
        return _result(
            name,
            CheckStatus.FAIL,
            f"the terminal keeps only {max_bars} bars per chart (Tools > Options > Charts > Max bars in "
            f"chart); the application needs at least {min_bars}",
            **data,
        )
    ping = "ping unknown" if ping_ms is None else f"ping {ping_ms:.0f} ms"
    if max_bars and max_bars < needed_bars:
        return _result(
            name,
            CheckStatus.WARN,
            f"connected (build {build}, {ping}), but the terminal keeps {max_bars} bars per chart and the "
            f"application asks for {needed_bars}: it will get fewer",
            **data,
        )
    return _result(
        name,
        CheckStatus.PASS,
        f"connected (build {build}, {ping}, {max_bars} bars per chart)",
        **data,
    )


def check_configured_terminal_path(notice: str) -> CheckResult:
    """The terminal path set in Settings was not usable and another terminal is in use.

    Only called when the connection has such a notice: with no path set, or a usable one, there is nothing
    to judge (and a row saying so would turn every clean report into a "skipped" one).
    """
    return _result(
        "Terminal path set in Settings",
        CheckStatus.WARN,
        f"the path you set is not used: {notice}",
        notice=notice,
    )


# --------------------------------------------------------------------------- symbol mapping


def check_symbol_mapping(
    resolutions: Mapping[str, SymbolResolution], expected: Sequence[str]
) -> CheckResult:
    name = "Five-symbol discovery"
    missing = [s for s in expected if s not in resolutions or not resolutions[s].ok]
    ambiguous = [s for s, r in resolutions.items() if r.ok and r.ambiguous]
    unconfirmed = [s for s, r in resolutions.items() if r.ok and not r.verified]
    lines = [
        f"{s} -> {resolutions[s].broker_symbol}"
        for s in expected
        if s in resolutions and resolutions[s].ok
    ]
    mapping = "; ".join(lines) or "nothing mapped"
    if missing:
        return _result(
            name,
            CheckStatus.FAIL,
            f"not offered by this account: {', '.join(missing)} ({mapping}). Pin names under "
            "market.symbol_overrides if the broker uses another name.",
            missing=missing,
        )
    if ambiguous:
        return _result(
            name,
            CheckStatus.FAIL,
            f"ambiguous names for {', '.join(ambiguous)} ({mapping}): pin one per pair under "
            "market.symbol_overrides.",
            ambiguous=ambiguous,
        )
    if unconfirmed:
        return _result(
            name,
            CheckStatus.WARN,
            f"mapped, but the broker data does not confirm the currencies of {', '.join(unconfirmed)} "
            f"({mapping})",
            unconfirmed=unconfirmed,
        )
    return _result(name, CheckStatus.PASS, mapping, mapped=len(lines))


# ------------------------------------------------------------------------------------ history


def check_history(closed: CandleArrays, forming_open: int, *, min_bars: int) -> CheckResult:
    name = "Closed candles"
    n = len(closed)
    if n < min_bars:
        return _result(
            name, CheckStatus.FAIL, f"only {n} closed candles returned ({min_bars} wanted)", bars=n
        )
    times = closed.time
    steps = np.diff(times)
    if not (steps > 0).all():
        return _result(name, CheckStatus.FAIL, "bar times are not strictly increasing", bars=n)
    if (times % M1 != 0).any() or (steps % M1 != 0).any():
        return _result(name, CheckStatus.FAIL, "bar times are not on whole minutes", bars=n)
    if forming_open <= int(times[-1]):
        return _result(
            name,
            CheckStatus.FAIL,
            "the forming candle is not newer than the last closed one: it leaked into the closed "
            "series, or MT5 returned the bars in another order",
            bars=n,
        )
    if forming_open % M1 != 0:
        return _result(
            name, CheckStatus.FAIL, "the forming candle is not on a whole minute", bars=n
        )
    issues = validate_candles(closed, max_issues=5)
    if issues:
        kinds = ", ".join(sorted({i.kind.value for i in issues}))
        return _result(
            name,
            CheckStatus.FAIL,
            f"invalid OHLC data in the closed candles ({kinds}), first at index {issues[0].index}",
            bars=n,
        )
    missing, longest = contiguity_stats(times, 120)
    return _result(
        name,
        CheckStatus.PASS,
        f"{n} closed candles, ordered, on the minute grid; {missing} of the last 120 minutes have no "
        f"candle (longest gap {longest} min)",
        bars=n,
        missing_in_last_120=missing,
        longest_gap_minutes=longest,
        last_closed_open=int(times[-1]),
        forming_open=int(forming_open),
    )


# ----------------------------------------------------------------- forming candle = this minute


def check_forming_candle_is_current_minute(
    forming_open: int,
    now_utc: datetime,
    offset_s: int | None,
    *,
    tick_age_s: float | None,
    tick_limit_s: float,
) -> CheckResult:
    """Does the forming candle's timestamp mean "the current minute on the broker's clock"?

    This is the proof of the time convention the whole application rests on: bar times are the broker's
    server clock written as epoch seconds, and the server offset measured from ticks agrees with it.
    """
    name = "Forming candle = current server minute"
    if offset_s is None:
        return _result(
            name, CheckStatus.SKIP, "the server offset is not measured yet (needs fresh ticks)"
        )
    expected = math.floor((now_utc.timestamp() + offset_s) / M1) * M1
    lag_minutes = (expected - forming_open) // M1
    silent = tick_age_s is None or tick_age_s > tick_limit_s
    data = {"expected_open": expected, "forming_open": forming_open, "lag_minutes": lag_minutes}
    if lag_minutes == 0:
        return _result(
            name, CheckStatus.PASS, "the forming candle opens at the current server minute", **data
        )
    if lag_minutes == -1:
        # The broker's minute already changed while the PC clock (allowed to be a second or two slow) did not.
        return _result(
            name,
            CheckStatus.WARN,
            "the forming candle is one minute ahead of the PC clock: the PC clock may run slightly behind "
            "the broker's; retry in a few seconds",
            **data,
        )
    if lag_minutes < -1:
        return _result(
            name,
            CheckStatus.FAIL,
            f"the forming candle opens {-lag_minutes} minute(s) in the FUTURE of the measured server "
            "time: the offset or the bar-time convention is wrong",
            **data,
        )
    if silent:
        return _result(
            name,
            CheckStatus.SKIP,
            f"the forming candle is {lag_minutes} minute(s) old but no fresh ticks arrive: the market "
            "is probably closed",
            **data,
        )
    if lag_minutes == 1:
        return _result(
            name,
            CheckStatus.WARN,
            "the minute has just changed and MT5 has not opened the new candle yet: retry in a few seconds",
            **data,
        )
    return _result(
        name,
        CheckStatus.FAIL,
        f"the forming candle is {lag_minutes} minutes old although ticks are flowing: the history is "
        "stale, or bar times do not follow the assumed convention",
        **data,
    )


# ------------------------------------------------------------------------------ server offset


def check_server_offset(diag: ClockDiagnostics) -> CheckResult:
    name = "Server-time offset"
    offset = diag.server_offset_seconds
    if offset is None:
        if diag.sample_count == 0:
            return _result(
                name, CheckStatus.SKIP, "no fresh ticks arrived: the offset cannot be measured now"
            )
        return _result(name, CheckStatus.FAIL, f"not verified: {'; '.join(diag.warnings)}")
    data = {
        "offset_seconds": offset,
        "offset_hours": round(offset / 3600.0, 2),
        "skew_ms": diag.skew_ms,
        "samples": diag.sample_count,
    }
    if offset % OFFSET_QUANTUM_S != 0 or abs(offset) > MAX_PLAUSIBLE_OFFSET_S:
        return _result(
            name,
            CheckStatus.FAIL,
            f"the measured offset {offset / 3600:+.2f} h is not a plausible time-zone offset: check the "
            "PC clock",
            **data,
        )
    text = f"server time = UTC {offset / 3600:+.2f} h, PC-clock skew {diag.skew_ms:+.0f} ms from {diag.sample_count} ticks"
    if diag.status is ClockStatus.VERIFIED:
        return _result(name, CheckStatus.PASS, text, **data)
    if diag.status is ClockStatus.DRIFT_WARNING:
        return _result(name, CheckStatus.WARN, f"{text} (drift warning)", **data)
    return _result(name, CheckStatus.FAIL, f"{text} ({diag.status.value})", **data)


# ----------------------------------------------------------------------------- tick freshness


def check_tick_freshness(
    ages_s: Mapping[str, float | None], *, limit_s: float, weekly_closure: bool
) -> CheckResult:
    name = "Tick freshness"
    if weekly_closure:
        return _result(name, CheckStatus.SKIP, "the market is closed for the weekend")
    stale = sorted(s for s, age in ages_s.items() if age is None or age > limit_s)
    summary = ", ".join(
        f"{s} {'none' if a is None else f'{a:.1f} s'}" for s, a in sorted(ages_s.items())
    )
    if not ages_s:
        return _result(name, CheckStatus.SKIP, "no pair was observed")
    if len(stale) == len(ages_s):
        return _result(
            name, CheckStatus.FAIL, f"no fresh tick on any pair ({summary})", stale=stale
        )
    if stale:
        return _result(
            name,
            CheckStatus.WARN,
            f"no fresh tick (limit {limit_s:.0f} s) on {', '.join(stale)} ({summary})",
            stale=stale,
        )
    return _result(name, CheckStatus.PASS, f"ticks are fresh on every pair ({summary})")


# --------------------------------------------------------------------------- synchronisation


def check_candle_synchronisation(forming_opens: Mapping[str, int]) -> CheckResult:
    name = "Candle synchronisation across pairs"
    if len(forming_opens) < 2:
        return _result(name, CheckStatus.SKIP, "needs at least two pairs")
    newest = max(forming_opens.values())
    behind = {s: (newest - t) // M1 for s, t in forming_opens.items() if t != newest}
    if not behind:
        return _result(
            name, CheckStatus.PASS, f"all {len(forming_opens)} pairs show the same forming candle"
        )
    text = ", ".join(f"{s} {m} min behind" for s, m in sorted(behind.items()))
    if max(behind.values()) <= 1:
        return _result(
            name,
            CheckStatus.WARN,
            f"{text}: a minute boundary was probably in progress; repeat the observation",
            behind=behind,
        )
    return _result(
        name,
        CheckStatus.FAIL,
        f"the pairs disagree about the current minute: {text}",
        behind=behind,
    )


# ---------------------------------------------------------------------------- terminal reuse


def check_terminal_reuse(
    pids_before: Collection[int],
    pids_after: Collection[int],
    *,
    reused_running_terminal: bool,
    launched_by_us: bool,
) -> CheckResult:
    name = "Existing terminal reuse (no duplicate launch)"
    if not pids_before:
        return _result(name, CheckStatus.SKIP, "no terminal was running before: nothing to reuse")
    new = sorted(set(pids_after) - set(pids_before))
    if new:
        return _result(
            name, CheckStatus.FAIL, f"a new terminal process appeared: {new}", new_pids=new
        )
    if launched_by_us:
        return _result(
            name, CheckStatus.FAIL, "the application launched a terminal although one was running"
        )
    if not reused_running_terminal:
        return _result(
            name, CheckStatus.FAIL, "the application did not attach to the running terminal"
        )
    return _result(
        name,
        CheckStatus.PASS,
        f"attached to the running terminal; {len(pids_after)} process(es) before and after",
    )


# ------------------------------------------------------------------------------ responsiveness


def check_ui_responsiveness(
    *, max_ms: float, count: int, explanation: str, warn_ms: float = 250.0, fail_ms: float = 1000.0
) -> CheckResult:
    """How long all Python threads (the window included) were frozen at most."""
    name = "Responsiveness of the Python threads"
    data = {"max_stall_ms": round(max_ms, 1), "stalls": count}
    if max_ms < warn_ms:
        return _result(name, CheckStatus.PASS, f"{explanation} (longest {max_ms:.0f} ms)", **data)
    status = CheckStatus.WARN if max_ms < fail_ms else CheckStatus.FAIL
    return _result(
        name,
        status,
        f"the application was frozen for {max_ms / 1000:.1f} s at most: {explanation}",
        **data,
    )


def check_mt5_call_latency(
    slowest_ms: Mapping[str, float],
    *,
    limits_ms: Mapping[str, float],
    default_limit_ms: float = 2000.0,
) -> CheckResult:
    """The slowest observed call of each MetaTrader 5 function against its own limit.

    ``initialize`` legitimately takes long when a terminal has to start, so limits are per function.
    """
    name = "MetaTrader 5 call latency"
    if not slowest_ms:
        return _result(name, CheckStatus.SKIP, "no call was made")
    slow = {
        function: ms
        for function, ms in slowest_ms.items()
        if ms > limits_ms.get(function, default_limit_ms)
    }
    summary = ", ".join(f"{f} {ms:.0f} ms" for f, ms in sorted(slowest_ms.items()))
    if slow:
        text = ", ".join(f"{f} {ms:.0f} ms" for f, ms in sorted(slow.items()))
        return _result(
            name,
            CheckStatus.WARN,
            f"slower than expected: {text} (all: {summary})",
            slow=sorted(slow),
        )
    return _result(name, CheckStatus.PASS, f"slowest call of each function: {summary}")


# --------------------------------------------------------------------------- boundary timing


def check_boundary_detection(
    delays_s: Mapping[str, float], *, limit_s: float, missed: Mapping[str, int] | None = None
) -> CheckResult:
    """How long after the PC-clock minute boundary each pair's new candle was seen.

    ``delays_s`` holds the **slowest** detection of each pair over the whole observation (not the latest:
    a late candle at an early boundary must still count). ``missed`` counts, per pair, the minutes that
    passed without any new candle at all (a quiet market, or a feed problem).
    """
    name = "New-candle detection after the boundary"
    gaps = {symbol: n for symbol, n in sorted((missed or {}).items()) if n > 0}
    if not delays_s and not gaps:
        return _result(name, CheckStatus.SKIP, "no boundary was observed")
    status = CheckStatus.PASS
    parts: list[str] = []
    data: dict[str, object] = {"limit_seconds": limit_s, "missed_minutes": gaps}
    if delays_s:
        text = ", ".join(f"{s} {d:.2f} s" for s, d in sorted(delays_s.items()))
        worst = max(delays_s.values())
        data["worst_seconds"] = round(worst, 3)
        if worst <= limit_s:
            parts.append(
                f"the slowest new candle of each pair was seen within {limit_s:.1f} s ({text})"
            )
        else:
            slow = sorted(s for s, d in delays_s.items() if d > limit_s)
            data["slow"] = slow
            status = CheckStatus.WARN if worst <= 3 * limit_s else CheckStatus.FAIL
            parts.append(f"slow on {', '.join(slow)} ({text}); limit {limit_s:.1f} s")
    if gaps:
        if status is CheckStatus.PASS:
            status = CheckStatus.WARN
        counts = ", ".join(f"{symbol} {n}x" for symbol, n in gaps.items())
        parts.append(
            f"a whole minute passed without a new candle: {counts} (a quiet market, or a feed problem)"
        )
    return _result(name, status, "; ".join(parts), **data)
