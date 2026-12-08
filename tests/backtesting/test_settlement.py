from __future__ import annotations

import math

import pytest

from binary_bot.configuration.settings import SettlementSettings
from binary_bot.core.enums import Direction, OutcomeResult
from binary_bot.signal_engine.settlement import (
    EXPIRY_SECONDS,
    MODEL_NAME,
    break_even_win_rate,
    cost_points,
    describe,
    pnl_units,
    settle,
)

P = 1e-5
CALL, PUT = Direction.CALL, Direction.PUT
DEFAULT = SettlementSettings()


def go(
    direction: Direction,
    o: float,
    c: float,
    cfg: SettlementSettings = DEFAULT,
    spread: float | None = None,
):  # type: ignore[no-untyped-def]
    return settle(direction, o, c, point=P, cfg=cfg, bar_spread_points=spread)


def test_call_wins_when_price_rises_and_put_wins_when_it_falls() -> None:
    up = go(CALL, 1.10000, 1.10010)
    assert up.result is OutcomeResult.WIN and up.net_move_points == pytest.approx(10.0)
    assert up.entry == pytest.approx(1.10000) and up.expiry == pytest.approx(1.10010)
    assert go(PUT, 1.10000, 1.10010).result is OutcomeResult.LOSS
    assert go(PUT, 1.10000, 1.09990).result is OutcomeResult.WIN
    assert go(CALL, 1.10000, 1.09990).result is OutcomeResult.LOSS


def test_equal_prices_are_a_tie_that_can_be_configured_as_a_loss() -> None:
    assert go(CALL, 1.10000, 1.10000).result is OutcomeResult.TIE
    loss = SettlementSettings(tie_rule="loss")
    assert go(CALL, 1.10000, 1.10000, loss).result is OutcomeResult.LOSS


def test_tie_band_covers_small_moves_in_both_directions() -> None:
    cfg = SettlementSettings(tie_tolerance_points=2.0)
    assert go(CALL, 1.10000, 1.10002, cfg).result is OutcomeResult.TIE
    assert go(PUT, 1.10000, 1.09998, cfg).result is OutcomeResult.TIE
    assert go(CALL, 1.10000, 1.10003, cfg).result is OutcomeResult.WIN


def test_bar_spread_is_charged_against_the_trader_on_both_sides() -> None:
    cfg = SettlementSettings(spread_mode="bar_spread")
    # a 10-point move does not pay for a 12-point spread
    assert go(CALL, 1.10000, 1.10010, cfg, spread=12).result is OutcomeResult.LOSS
    assert go(PUT, 1.10000, 1.09990, cfg, spread=12).result is OutcomeResult.LOSS
    assert go(CALL, 1.10000, 1.10020, cfg, spread=12).result is OutcomeResult.WIN
    # the spread column is ignored in "ignore" mode
    assert go(CALL, 1.10000, 1.10010, DEFAULT, spread=12).result is OutcomeResult.WIN


def test_fixed_spread_and_slippage_add_up() -> None:
    cfg = SettlementSettings(
        spread_mode="fixed_points", fixed_spread_points=3.0, entry_slippage_points=2.0
    )
    assert cost_points(cfg, 99.0) == 5.0
    res = go(CALL, 1.10000, 1.10008, cfg)
    assert res.result is OutcomeResult.WIN and res.net_move_points == pytest.approx(3.0)
    assert go(CALL, 1.10000, 1.10004, cfg).result is OutcomeResult.LOSS


@pytest.mark.parametrize("spread", [None, math.nan, -3.0, 0.0])
def test_unusable_bar_spread_adds_no_cost(spread: float | None) -> None:
    assert cost_points(SettlementSettings(spread_mode="bar_spread"), spread) == 0.0


def test_missing_prices_are_unresolved_not_guessed() -> None:
    assert go(CALL, math.nan, 1.1).result is OutcomeResult.UNRESOLVED
    assert go(CALL, 1.1, math.inf).result is OutcomeResult.UNRESOLVED
    bad = settle(CALL, 1.1, 1.1, point=0.0, cfg=DEFAULT)
    assert bad.result is OutcomeResult.UNRESOLVED and bad.entry is None and bad.note


def test_floating_point_noise_does_not_turn_a_tie_into_a_win() -> None:
    # 1.1 + 0.00001 - 1.1 is not exactly 1e-5 in binary floating point
    assert go(CALL, 1.10001, 1.10001).result is OutcomeResult.TIE
    assert go(CALL, 0.1 + 0.2, 0.3).result is OutcomeResult.TIE


def test_profit_units_and_break_even() -> None:
    cfg = SettlementSettings(payout_ratio=0.8)
    assert pnl_units(OutcomeResult.WIN, cfg) == 0.8
    assert pnl_units(OutcomeResult.LOSS, cfg) == -1.0
    assert pnl_units(OutcomeResult.TIE, cfg) == 0.0
    assert pnl_units(OutcomeResult.UNRESOLVED, cfg) == 0.0
    assert break_even_win_rate(cfg) == pytest.approx(1 / 1.8)
    assert break_even_win_rate(SettlementSettings(payout_ratio=1.0)) == 0.5
    # at the break-even win rate the expectancy is zero
    be = break_even_win_rate(cfg)
    assert be * 0.8 - (1 - be) == pytest.approx(0.0)


def test_description_labels_the_model_as_a_proxy_and_states_every_assumption() -> None:
    text = describe(DEFAULT)
    assert "PROXY" in text["model"] and MODEL_NAME in text["model"]
    for key in ("entry", "expiry", "price_feed", "spread", "tie", "payout", "missing_candle"):
        assert text.get(key)
    assert str(EXPIRY_SECONDS) in text["expiry"]
    assert "ignored" in describe(DEFAULT)["spread"]
    assert (
        "fixed 3 points"
        in describe(SettlementSettings(spread_mode="fixed_points", fixed_spread_points=3))["spread"]
    )
    assert "counted as a loss" in describe(SettlementSettings(tie_rule="loss"))["tie"]
