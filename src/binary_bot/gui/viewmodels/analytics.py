"""Pure (Qt-free) analytics view-models: live proxy results and stored backtest reports.

Live results come from signals the app really published and settled with the PROXY rule against MT5
candles. Backtest results come from stored reports. The two are never mixed in one figure.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from binary_bot.backtesting.metrics import PerformanceStats, compute_stats
from binary_bot.configuration.settings import SettlementSettings
from binary_bot.gui.formatting import humanize, strategy_name
from binary_bot.infrastructure.database.repositories import OutcomeRow
from binary_bot.signal_engine.settlement import break_even_win_rate, pnl_units

QUALITY_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("below 0.65", 0.0, 0.65),
    ("0.65 - 0.75", 0.65, 0.75),
    ("0.75 - 0.85", 0.75, 0.85),
    ("0.85 and above", 0.85, 1.01),
)


@dataclass(frozen=True, slots=True)
class GroupRow:
    label: str
    stats: PerformanceStats


@dataclass(frozen=True, slots=True)
class LiveSummary:
    overall: PerformanceStats
    by_symbol: tuple[GroupRow, ...]
    by_strategy: tuple[GroupRow, ...]
    by_regime: tuple[GroupRow, ...]
    by_quality: tuple[GroupRow, ...]
    break_even: float
    pending_note: str = ""


def _stats(
    rows: Sequence[OutcomeRow], settlement: SettlementSettings, min_trades: int
) -> PerformanceStats:
    return compute_stats(
        [r.result for r in rows],
        [pnl_units(r.result, settlement) for r in rows],
        [r.quality for r in rows],
        break_even=break_even_win_rate(settlement),
        payout=settlement.payout_ratio,
        min_trades=min_trades,
        seed=0,
    )


def _grouped(
    rows: Sequence[OutcomeRow],
    keys: Mapping[str, Sequence[OutcomeRow]],
    settlement: SettlementSettings,
    min_trades: int,
    order: Sequence[str] | None = None,
) -> tuple[GroupRow, ...]:
    labels = list(order) if order is not None else sorted(keys)
    return tuple(
        GroupRow(label, _stats(keys[label], settlement, min_trades))
        for label in labels
        if keys.get(label)
    )


def _relabel(rows: tuple[GroupRow, ...], rename: Callable[[str], str]) -> tuple[GroupRow, ...]:
    return tuple(GroupRow(rename(r.label), r.stats) for r in rows)


def summarise_live(
    rows: Sequence[OutcomeRow], settlement: SettlementSettings, *, min_trades: int = 300
) -> LiveSummary:
    by_symbol: dict[str, list[OutcomeRow]] = defaultdict(list)
    by_strategy: dict[str, list[OutcomeRow]] = defaultdict(list)
    by_regime: dict[str, list[OutcomeRow]] = defaultdict(list)
    by_quality: dict[str, list[OutcomeRow]] = defaultdict(list)
    for r in rows:
        by_symbol[r.symbol].append(r)
        for strategy in r.strategies:  # a multi-strategy signal counts under each contributor
            by_strategy[strategy].append(r)
        by_regime[r.regime.split("|")[0].strip() or "unknown"].append(r)
        for name, low, high in QUALITY_BUCKETS:
            if low <= r.quality < high:
                by_quality[name].append(r)
                break
    return LiveSummary(
        overall=_stats(rows, settlement, min_trades),
        by_symbol=_grouped(rows, by_symbol, settlement, min_trades),
        by_strategy=_relabel(_grouped(rows, by_strategy, settlement, min_trades), strategy_name),
        by_regime=_relabel(_grouped(rows, by_regime, settlement, min_trades), humanize),
        by_quality=_grouped(
            rows, by_quality, settlement, min_trades, [b[0] for b in QUALITY_BUCKETS]
        ),
        break_even=break_even_win_rate(settlement),
    )


def reading(stats: PerformanceStats) -> str:
    """One plain sentence on what a result does - and does not - show."""
    decided = stats.wins + stats.losses
    if stats.n_signals == 0:
        return "No settled signals yet."
    if not stats.sample_adequate:
        return (
            f"Only {decided} decided signal(s): far too few to conclude anything. "
            "Treat every percentage here as noise."
        )
    return {
        "BELOW BREAK-EVEN": "Below break-even under the proxy assumptions.",
        "NO DETECTABLE EDGE": "Not distinguishable from break-even under the proxy assumptions.",
    }.get(
        stats.verdict.split(" (")[0],
        "Above break-even in this sample under the proxy assumptions; it needs independent validation.",
    )


def short_reading(stats: PerformanceStats) -> str:
    """The same judgement in a few words, for table rows."""
    if stats.n_signals == 0:
        return "no settled signals"
    if not stats.sample_adequate:
        return f"too few ({stats.wins + stats.losses} decided)"
    return {
        "BELOW BREAK-EVEN": "below break-even",
        "NO DETECTABLE EDGE": "not distinguishable from break-even",
    }.get(stats.verdict.split(" (")[0], "above break-even (proxy, unvalidated)")


# ----------------------------------------------------------------------------- stored backtests


@dataclass(frozen=True, slots=True)
class BacktestPartitionView:
    name: str
    bars: int
    signals: int
    win_rate: float | None
    ci_low: float | None
    ci_high: float | None
    expectancy: float | None
    verdict: str


@dataclass(frozen=True, slots=True)
class BacktestView:
    report_id: int
    created_at: str
    label: str
    symbol: str
    verdict: str
    verdict_detail: str
    banner: str
    break_even: float | None
    partitions: tuple[BacktestPartitionView, ...]
    warnings: tuple[str, ...]
    assumptions: tuple[tuple[str, str], ...]
    walk_forward_note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _num(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def backtest_view(record: Mapping[str, Any]) -> BacktestView:
    """Turn one stored ``performance_reports`` row into display data (defensive about missing keys)."""
    report: Mapping[str, Any] = record.get("report") or {}
    partitions: list[BacktestPartitionView] = []
    for p in report.get("partitions") or []:
        st = p.get("stats") or {}
        partitions.append(
            BacktestPartitionView(
                name=str(p.get("name", "?")),
                bars=int(p.get("bars", 0) or 0),
                signals=int(st.get("n_signals", 0) or 0),
                win_rate=_num(st.get("win_rate")),
                ci_low=_num(st.get("ci_low")),
                ci_high=_num(st.get("ci_high")),
                expectancy=_num(st.get("expectancy")),
                verdict=str(st.get("verdict", "")),
            )
        )
    overall = report.get("overall") or {}
    wf = report.get("walk_forward") or {}
    return BacktestView(
        report_id=int(record.get("id", 0)),
        created_at=str(record.get("created_at_utc", "")),
        label=str(record.get("label", "")),
        symbol=", ".join(record.get("symbols") or []) or str(report.get("symbol", "")),
        verdict=str(report.get("verdict", "UNKNOWN")),
        verdict_detail=str(report.get("verdict_detail", "")),
        banner=str(report.get("banner", "")),
        break_even=_num(overall.get("break_even")),
        partitions=tuple(partitions),
        warnings=tuple(str(w) for w in report.get("warnings") or []),
        assumptions=tuple((str(k), str(v)) for k, v in (report.get("assumptions") or {}).items()),
        walk_forward_note=str(wf.get("note", "")) if isinstance(wf, Mapping) else "",
    )
