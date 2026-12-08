"""Does the live application decide like the backtest does? (audit finding F10)

The backtest computes every feature once over the whole series and reads the value at each bar
(``MarketFeatures.view_at``). The live application never has the whole series: it keeps the last
``market.history_bars`` closed candles and recomputes the features on that window at every minute.
Smoothed indicators (EMA, ATR, ADX) only agree after a warm-up, percentile windows are cut at the start
of the window, higher-timeframe bars are partial at its edge and the data-quality layer sees a shorter
history. Whether any of that changes a decision can only be measured, and only on real data.

For a sample of bars this module takes the decision twice, once the backtest way and once the way the
application does it (from the last ``window`` candles only), and counts the disagreements. The sample
holds bars that produced a signal (is one lost in the live window?) and other bars (does the live window
invent one?). A difference only matters when the signal that exists in one path would have been published
at the configured thresholds, so those are counted separately ("material").
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from binary_bot.backtesting.simulator import M1, BacktestSimulator
from binary_bot.configuration.settings import FilterSettings
from binary_bot.core.models import Signal
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import LiveFeatureBuilder, MarketFeatures

MAX_EXAMPLES = 5


@dataclass(frozen=True, slots=True)
class WindowParity:
    window_bars: int
    signal_bars_checked: int
    other_bars_checked: int
    both_signal: int  # a signal in both paths, same direction
    both_none: int  # no signal in either path
    direction_flips: int
    lost_in_window: int  # a signal in the backtest path, none in the live window
    invented_in_window: int  # none in the backtest path, a signal in the live window
    material_differences: (
        int  # differences where a signal would have been published (see module doc)
    )
    max_score_difference: float | None  # largest score gap among bars with a signal in both paths
    examples: tuple[str, ...]
    note: str

    @property
    def checked(self) -> int:
        return self.signal_bars_checked + self.other_bars_checked

    @property
    def differences(self) -> int:
        return self.direction_flips + self.lost_in_window + self.invented_in_window

    @property
    def passed(self) -> bool:
        """At least one bar was compared and no difference would have changed a published signal."""
        return self.checked > 0 and self.material_differences == 0


def not_run(window: int, reason: str) -> WindowParity:
    return WindowParity(window, 0, 0, 0, 0, 0, 0, 0, 0, None, (), f"not measured: {reason}")


def publishable(signal: Signal, filters: FilterSettings) -> bool:
    """Would the configured publication thresholds let this signal through?"""
    floor = (
        filters.min_quality_multi
        if len(signal.contributing_strategies) >= 2
        else filters.min_quality_single
    )
    return signal.signal_quality_score >= floor


def sample_bars(
    signal_indices: Sequence[int], first: int, last: int, *, window: int, per_group: int, seed: int
) -> tuple[list[int], list[int]]:
    """Bars to compare: (bars with a signal, other bars), each group at most ``per_group`` long.

    Only bars from index ``window`` on qualify: before that the live window would hold exactly the
    candles the backtest has, so there is nothing to compare. Signal bars are spread evenly through the
    series; the others are drawn at random with the run's seed.
    """
    lo = max(first, window)
    if last < lo or per_group <= 0:
        return [], []
    signals = sorted({i for i in signal_indices if lo <= i <= last})
    if len(signals) > per_group:
        spread = np.linspace(0, len(signals) - 1, per_group).round().astype(int)
        signals = [signals[k] for k in spread.tolist()]
    pool = np.setdiff1d(np.arange(lo, last + 1), np.asarray(sorted(set(signal_indices)), dtype=int))
    others: list[int] = []
    if len(pool):
        rng = np.random.default_rng(seed)
        pick = rng.choice(pool, size=min(per_group, len(pool)), replace=False)
        others = sorted(int(x) for x in pick)
    return signals, others


def _describe(signal: Signal | None) -> str:
    if signal is None:
        return "no signal"
    n = len(signal.contributing_strategies)
    return (
        f"{signal.direction.value} {signal.signal_quality_score:.3f} "
        f"({n} {'strategy' if n == 1 else 'strategies'})"
    )


def _note(
    p_window: int,
    signals: int,
    others: int,
    same: int,
    diffs: int,
    material: int,
    max_gap: float | None,
) -> str:
    text = (
        f"{signals} bars with a signal and {others} other bars were decided twice: from the features "
        f"over the whole history (as the backtest does) and from the last {p_window} candles only (as the "
        f"application does). {same} decisions were identical, {diffs} differed"
    )
    if diffs:
        text += f", {material} of them where a signal would have been published at the configured thresholds"
    text += "."
    if max_gap is not None:
        text += f" Largest score difference where both paths had a signal: {max_gap:.3f}."
    return text


def verify_window_parity(
    simulator: BacktestSimulator,
    m1: CandleArrays,
    mf: MarketFeatures,
    signal_indices: Sequence[int],
    *,
    first: int,
    last: int,
    window: int,
    per_group: int,
    seed: int,
) -> WindowParity:
    if per_group <= 0:
        return not_run(window, "switched off (parity_checks = 0)")
    signals, others = sample_bars(
        signal_indices, first, last, window=window, per_group=per_group, seed=seed
    )
    if not signals and not others:
        return not_run(
            window,
            f"the evaluated series has no decision bar beyond the live window of {window} candles",
        )
    filters = simulator.settings.filters
    both_signal = both_none = flips = lost = invented = material = 0
    max_gap: float | None = None
    examples: list[str] = []
    for i in (*signals, *others):
        backtest = simulator.decide(m1, i, mf.view_at(i)).signal
        live_candles = m1.slice(i - window + 1, i + 1)
        # a new builder per bar: no cache is shared, so every bar is judged on its own window
        live_view = LiveFeatureBuilder(simulator.settings.features).build(live_candles)
        live = simulator.decide(live_candles, window - 1, live_view).signal
        if backtest is None and live is None:
            both_none += 1
            continue
        if backtest is not None and live is not None and backtest.direction is live.direction:
            both_signal += 1
            gap = abs(backtest.signal_quality_score - live.signal_quality_score)
            max_gap = gap if max_gap is None else max(max_gap, gap)
            continue
        if backtest is None:
            invented += 1
        elif live is None:
            lost += 1
        else:
            flips += 1
        present = [s for s in (backtest, live) if s is not None]
        if any(publishable(s, filters) for s in present):
            material += 1
        if len(examples) < MAX_EXAMPLES:
            when = datetime.fromtimestamp(int(m1.time[i]) + M1, tz=UTC).strftime("%Y-%m-%d %H:%M")
            examples.append(
                f"{when}: whole history {_describe(backtest)}; live window {_describe(live)}"
            )
    differences = flips + lost + invented
    return WindowParity(
        window_bars=window,
        signal_bars_checked=len(signals),
        other_bars_checked=len(others),
        both_signal=both_signal,
        both_none=both_none,
        direction_flips=flips,
        lost_in_window=lost,
        invented_in_window=invented,
        material_differences=material,
        max_score_difference=max_gap,
        examples=tuple(examples),
        note=_note(
            window,
            len(signals),
            len(others),
            both_signal + both_none,
            differences,
            material,
            max_gap,
        ),
    )
