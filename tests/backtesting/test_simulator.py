from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from binary_bot.backtesting.simulator import (
    BacktestSimulator,
    SimulationClock,
    SimulationParams,
    sample_indices,
    trade_pnl,
    verify_causality,
)
from binary_bot.configuration.settings import AppSettings
from binary_bot.core.enums import Direction, OutcomeResult
from binary_bot.market import indicators
from binary_bot.market.candles import CandleArrays
from binary_bot.market.features import compute_market_features
from fixtures.backtest_data import ar1_series
from fixtures.synthetic import with_gap

SETTINGS = AppSettings()
PARAMS = SimulationParams(point=1e-5, simulated_latency_ms=300, quality_floor=0.55)
SERIES = ar1_series(5000, 0.25, seed=9)


def simulator(floor: float = 0.55) -> BacktestSimulator:
    return BacktestSimulator(SETTINGS, SimulationParams(1e-5, 300, floor))


@pytest.fixture(scope="module")
def base():  # type: ignore[no-untyped-def]
    sim = simulator()
    mf = compute_market_features(SERIES, SETTINGS.features)
    return sim, mf, sim.run(SERIES, features=mf)


def replace_bar(c: CandleArrays, i: int, **cols: float) -> CandleArrays:
    arrays = {
        n: getattr(c, n).copy()
        for n in ("time", "open", "high", "low", "close", "volume", "spread")
    }
    for name, value in cols.items():
        arrays[name][i] = value
    return CandleArrays.from_columns(
        **{("open_" if k == "open" else k): v for k, v in arrays.items()}
    )


def test_run_produces_settled_trades_with_complete_provenance(base) -> None:  # type: ignore[no-untyped-def]
    sim, _mf, res = base
    assert len(res.trades) > 50
    s = res.summary
    assert s.first_index == sim.first_decision_index and s.last_index == len(SERIES) - 2
    assert (
        s.signals == len(res.trades)
        and s.bars_evaluated + s.bars_skipped_data_quality == s.last_index - s.first_index + 1
    )
    assert s.strategy_errors == 0 and s.candidates >= s.signals
    for t in res.trades[:200]:
        assert t.target_open_server == int(SERIES.time[t.index + 1])  # settled on the NEXT candle
        assert t.resolved and t.entry is not None and t.expiry is not None
        assert t.expiry == pytest.approx(float(SERIES.close[t.index + 1]))
        assert t.entry == pytest.approx(float(SERIES.open[t.index + 1]))  # default model: no costs
        assert 0.55 <= t.quality <= 1.0 and t.n_strategies == len(t.strategies) >= 1
        assert t.hour_server == (t.target_open_server % 86400) // 3600 and t.signal_id.startswith(
            "BB1M-"
        )
        sign = t.direction.sign
        expected = OutcomeResult.WIN if sign * (t.expiry - t.entry) > 1e-9 else (
            OutcomeResult.LOSS if sign * (t.expiry - t.entry) < -1e-9 else OutcomeResult.TIE
        )  # fmt: skip
        assert t.outcome is expected
    assert len({t.target_open_server for t in res.trades}) == len(
        res.trades
    )  # one signal per candle
    assert [t.index for t in res.trades] == sorted(t.index for t in res.trades)


def test_runs_are_deterministic(base) -> None:  # type: ignore[no-untyped-def]
    _sim, mf, res = base
    again = simulator().run(SERIES, features=mf)
    assert [(t.index, t.signal_id, t.outcome, t.quality) for t in again.trades] == [
        (t.index, t.signal_id, t.outcome, t.quality) for t in res.trades
    ]


def test_full_series_and_truncated_series_give_identical_decisions(base) -> None:  # type: ignore[no-untyped-def]
    sim, mf, res = base
    # include bars that actually produced a signal, not just random ones
    picks = sorted({t.index for t in res.trades[:15]} | set(sample_indices(700, 4000, 25, seed=1)))
    check = verify_causality(sim, SERIES, mf, picks)
    assert check.checked == len(picks) and check.mismatches == 0 and check.passed


def test_the_causality_check_catches_a_look_ahead_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    original = indicators.zscore

    def leaky(x, window):  # type: ignore[no-untyped-def]
        out = original(x, window)
        global_z = (x - np.mean(x)) / (np.std(x) + 1e-12)  # uses the WHOLE series: future included
        return np.where(np.isfinite(out), 0.5 * out + 0.5 * global_z, out)

    monkeypatch.setattr(indicators, "zscore", leaky)
    short = SERIES.slice(0, 1500)
    sim = simulator()
    mf = compute_market_features(short, SETTINGS.features)
    check = verify_causality(sim, short, mf, sample_indices(700, 1400, 12, seed=2))
    assert check.mismatches > 0 and not check.passed and check.detail


def test_future_candles_cannot_change_a_past_decision_or_its_outcome(base) -> None:  # type: ignore[no-untyped-def]
    sim, _mf, res = base
    trade = res.trades[10]
    i = trade.index
    scrambled = SERIES.slice(0, i + 2)  # keeps the settlement candle i+1, drops everything later
    rng = np.random.default_rng(0)
    tail = ar1_series(
        500, 0.0, seed=99, start=int(scrambled.time[-1]) + 60, price=float(scrambled.close[-1])
    )
    tail = CandleArrays.from_columns(
        tail.time,
        tail.open + rng.normal(0, 1e-3, 500),
        tail.high + 5e-3,
        tail.low - 5e-3,
        tail.close,
        tail.volume,
        tail.spread,
    )
    mixed = CandleArrays.from_columns(
        np.concatenate([scrambled.time, tail.time]),
        np.concatenate([scrambled.open, tail.open]),
        np.concatenate([scrambled.high, tail.high]),
        np.concatenate([scrambled.low, tail.low]),
        np.concatenate([scrambled.close, tail.close]),
        np.concatenate([scrambled.volume, tail.volume]),
        np.concatenate([scrambled.spread, tail.spread]),
    )
    other = sim.run(mixed, start=i, stop=i + 1)
    assert len(other.trades) == 1
    same = other.trades[0]
    assert (same.signal_id, same.quality, same.outcome, same.entry, same.expiry) == (
        trade.signal_id, trade.quality, trade.outcome, trade.entry, trade.expiry,
    )  # fmt: skip


def test_outcome_depends_on_the_settlement_candle(base) -> None:  # type: ignore[no-untyped-def]
    sim, _mf, res = base
    trade = next(t for t in res.trades if t.outcome is OutcomeResult.WIN)
    i = trade.index
    flipped_close = float(SERIES.open[i + 1]) - trade.direction.sign * 0.0005
    changed = replace_bar(SERIES.slice(0, i + 3), i + 1, close=flipped_close,
                          high=max(float(SERIES.high[i + 1]), float(SERIES.open[i + 1]) + 0.0006),
                          low=min(float(SERIES.low[i + 1]), float(SERIES.open[i + 1]) - 0.0006))  # fmt: skip
    again = sim.run(changed, start=i, stop=i + 1)
    assert len(again.trades) == 1
    assert again.trades[0].signal_id == trade.signal_id  # the decision itself is unchanged
    assert again.trades[0].outcome is OutcomeResult.LOSS


def test_missing_settlement_candle_is_unresolved_never_guessed(base) -> None:  # type: ignore[no-untyped-def]
    sim, _mf, res = base
    i = res.trades[5].index
    gapped = with_gap(SERIES.slice(0, i + 400), i, 1)  # candle i+1 has no ticks / does not exist
    out = sim.run(gapped, start=i, stop=i + 1)
    assert len(out.trades) == 1 and out.trades[0].outcome is OutcomeResult.UNRESOLVED
    assert out.trades[0].entry is None and out.trades[0].net_move_points is None
    assert trade_pnl(out.trades[0], SETTINGS.settlement) == 0.0


def test_data_gap_suppresses_decisions_through_the_data_quality_layer() -> None:
    gapped = with_gap(SERIES, 2500, 40)
    sim = simulator()
    out = sim.run(gapped)
    assert out.summary.bars_skipped_data_quality > 100  # the gap stays in the contiguity window
    assert "GAP_DETECTED" in out.summary.skip_reasons
    gap_time = int(SERIES.time[2500])
    window_end = gap_time + 40 * 60 + SETTINGS.filters.min_contiguous_bars * 60
    assert not [
        t for t in out.trades if gap_time < int(gapped.time[t.index]) < window_end - 60 * 20
    ]


def test_quality_floor_controls_the_publication_threshold(base) -> None:  # type: ignore[no-untyped-def]
    _sim, mf, res = base
    strict = simulator(0.80).run(SERIES, features=mf)
    assert len(strict.trades) < len(res.trades) / 3
    assert all(t.quality >= 0.80 for t in strict.trades)
    kept = {t.signal_id for t in strict.trades}
    assert kept <= {t.signal_id for t in res.trades}  # raising the floor only removes signals


def test_range_progress_and_cancellation(base) -> None:  # type: ignore[no-untyped-def]
    sim, mf, res = base
    window = sim.run(SERIES, start=1500, stop=2500, features=mf)
    assert window.trades and all(1500 <= t.index < 2500 for t in window.trades)
    assert [t.signal_id for t in window.trades] == [
        t.signal_id for t in res.trades if 1500 <= t.index < 2500
    ]
    seen: list[tuple[int, int]] = []
    sim.run(SERIES, start=1000, stop=1600, features=mf, progress=lambda d, t: seen.append((d, t)))
    assert seen[0] == (0, 600) and seen[-1] == (600, 600)
    calls = {"n": 0}

    def stop_after_ten() -> bool:
        calls["n"] += 1
        return calls["n"] > 10

    cut = sim.run(SERIES, features=mf, cancelled=stop_after_ten)
    assert cut.summary.bars_evaluated + cut.summary.bars_skipped_data_quality <= 10


def test_short_series_has_no_decisions() -> None:
    out = simulator().run(ar1_series(300))
    assert out.trades == () and out.summary.bars_evaluated == 0


def test_simulation_clock_moves_only_when_told() -> None:
    clock = SimulationClock()
    t0 = clock.now_utc()
    assert t0.tzinfo is UTC and clock.monotonic() == 0.0
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    clock.set(moment)
    clock.set(moment + timedelta(seconds=2.5))
    assert clock.now_utc() == moment + timedelta(seconds=2.5)
    assert clock.monotonic() == pytest.approx((moment - t0).total_seconds() + 2.5)


def test_directions_are_never_forced(base) -> None:  # type: ignore[no-untyped-def]
    _sim, _mf, res = base
    calls = sum(1 for t in res.trades if t.direction is Direction.CALL)
    assert (
        0 < calls < len(res.trades)
    )  # both directions occur; the engine is not biased to one side
    assert (
        len(res.trades) / res.summary.bars_evaluated < 0.15
    )  # selective: nowhere near one per minute


# ---------------------------------------------------------------------------- what "latency" does


def _run_with_latency(latency_ms: int) -> tuple[tuple[object, ...], int]:
    sim = BacktestSimulator(SETTINGS, SimulationParams(1e-5, latency_ms, 0.55))
    result = sim.run(SERIES)
    trades = tuple(
        (t.index, t.direction, t.outcome, t.entry, t.expiry, t.net_move_points)
        for t in result.trades
    )
    return trades, len(result.trades)


def test_simulated_latency_only_feeds_the_lateness_gate_and_never_moves_the_entry_price() -> None:
    """The docs once said entry latency could be expressed with --latency-ms. It cannot: the proxy
    enters at the target candle's open whatever the latency is; the latency only decides whether the
    engine's publication gate (default limit 3000 ms) would have rejected the signal as late."""
    fast, n_fast = _run_with_latency(0)
    slow_but_in_time, n_slow = _run_with_latency(2500)
    assert n_fast > 0, "the series must produce signals for this test to mean anything"
    assert n_slow == n_fast and fast == slow_but_in_time  # same signals, entries and outcomes
    too_late, n_late = _run_with_latency(3500)  # past the 3000 ms limit: every signal is rejected
    assert n_late == 0 and too_late == ()
