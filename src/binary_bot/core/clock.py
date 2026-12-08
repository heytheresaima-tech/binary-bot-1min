"""Clocks and MT5 server-time handling.

MetaTrader 5 reports tick and bar timestamps as the *broker server clock written as epoch seconds*
(typically GMT+2/+3 with US daylight saving), not as UTC. The server offset therefore must never be
hardcoded: :class:`ServerClock` estimates it live by comparing timestamps of freshly arrived ticks
with the Windows clock, rounding to the 15-minute grid used by time zones, and reports the residual
as a clock-skew diagnostic. If this cannot be verified the status is UNVERIFIED - never silently
assumed.

Candle *identity* always uses the raw MT5 timestamp ("server epoch"); UTC and local conversions are
for display and latency diagnostics only.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

import numpy as np

from binary_bot.core.enums import ClockStatus


class Clock(Protocol):
    """Injectable time source (tests supply a manual clock; production uses SystemClock)."""

    def now_utc(self) -> datetime: ...

    def monotonic(self) -> float: ...


class SystemClock:
    """Windows/OS clock."""

    def now_utc(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(frozen=True, slots=True)
class ClockDiagnostics:
    status: ClockStatus
    server_offset_seconds: int | None
    skew_ms: float | None
    sample_count: int
    local_utc: datetime
    local_utc_offset: timedelta
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def verified(self) -> bool:
        return self.status in (ClockStatus.VERIFIED, ClockStatus.DRIFT_WARNING)


class ServerClock:
    """Estimates MT5 server-time -> UTC offset from *freshly arrived* ticks."""

    def __init__(
        self,
        clock: Clock,
        *,
        window: int = 40,
        min_samples: int = 5,
        warn_skew_ms: float = 750.0,
        max_skew_ms: float = 2000.0,
        quantum_seconds: int = 900,
        max_sample_age_seconds: float = 900.0,
    ) -> None:
        if min_samples < 2:
            raise ValueError("min_samples must be >= 2")
        self._clock = clock
        self._min_samples = min_samples
        self._warn = warn_skew_ms
        self._max = max_skew_ms
        self._quantum = quantum_seconds
        self._max_age = max_sample_age_seconds
        self._lock = threading.Lock()
        # (server_epoch_s, local_utc_epoch_s, monotonic_at_receipt)
        self._samples: deque[tuple[float, float, float]] = deque(maxlen=window)

    def observe_tick(self, server_time_s: float, local_utc_epoch_s: float, *, fresh: bool) -> None:
        """Record a tick. Only ticks observed *arriving* (changed since the previous poll) count.

        A stale tick (market closed) would otherwise produce a bogus offset, so it is ignored.
        """
        if not fresh:
            return
        with self._lock:
            self._samples.append((server_time_s, local_utc_epoch_s, self._clock.monotonic()))

    def reset(self) -> None:
        with self._lock:
            self._samples.clear()

    def _estimate(self) -> tuple[int, float, float, int] | None:
        now = self._clock.monotonic()
        with self._lock:
            live = [s for s in self._samples if now - s[2] <= self._max_age]
        if len(live) < self._min_samples:
            return None
        diffs = np.array([s[0] - s[1] for s in live], dtype=np.float64)
        median = float(np.median(diffs))
        offset = round(median / self._quantum) * self._quantum
        residual = diffs - offset
        skew_s = -float(np.max(residual))  # freshest sample bounds latency from below
        spread_s = float(np.max(residual) - np.min(residual))
        return offset, skew_s * 1000.0, spread_s, len(live)

    @property
    def offset_seconds(self) -> int | None:
        est = self._estimate()
        return None if est is None else est[0]

    def server_to_utc(self, server_epoch_s: float) -> datetime | None:
        """True UTC for an MT5 timestamp, or None if the offset is not (yet) known."""
        offset = self.offset_seconds
        if offset is None:
            return None
        return datetime.fromtimestamp(server_epoch_s - offset, tz=UTC)

    def utc_to_server_epoch(self, moment: datetime) -> float | None:
        offset = self.offset_seconds
        if offset is None:
            return None
        return moment.timestamp() + offset

    def diagnostics(self) -> ClockDiagnostics:
        local_utc = self._clock.now_utc()
        local_offset = local_utc.astimezone().utcoffset() or timedelta(0)
        est = self._estimate()
        if est is None:
            return ClockDiagnostics(
                status=ClockStatus.UNVERIFIED,
                server_offset_seconds=None,
                skew_ms=None,
                sample_count=0 if not self._samples else len(self._samples),
                local_utc=local_utc,
                local_utc_offset=local_offset,
                warnings=(
                    "Clock synchronisation cannot be verified yet: no fresh MT5 ticks observed "
                    "(market closed, feed stalled or still warming up).",
                ),
            )
        offset, skew_ms, spread_s, count = est
        warnings: list[str] = []
        if abs(offset) > 14 * 3600:
            warnings.append(f"Estimated server offset {offset / 3600:+.2f} h is implausible.")
            status = ClockStatus.UNVERIFIED
        else:
            if offset % 1800 != 0:
                warnings.append(
                    f"Unusual server offset {offset / 3600:+.2f} h (not a multiple of 30 min); "
                    "check that the PC clock is correct."
                )
            if abs(skew_ms) <= self._warn:
                status = ClockStatus.VERIFIED
            elif abs(skew_ms) <= self._max:
                status = ClockStatus.DRIFT_WARNING
                warnings.append(
                    f"PC clock differs from MT5 tick time by about {skew_ms:+.0f} ms "
                    "(includes feed latency)."
                )
            else:
                status = ClockStatus.DRIFT_EXCESSIVE
                warnings.append(
                    f"PC clock differs from MT5 tick time by about {skew_ms:+.0f} ms; "
                    "latency measurements cannot be trusted. Enable Windows time synchronisation."
                )
            if spread_s > 5.0:
                warnings.append(f"Tick/clock samples are noisy (spread {spread_s:.1f} s).")
        return ClockDiagnostics(
            status=status,
            server_offset_seconds=offset,
            skew_ms=skew_ms,
            sample_count=count,
            local_utc=local_utc,
            local_utc_offset=local_offset,
            warnings=tuple(warnings),
        )
