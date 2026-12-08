"""Bounds of the backtest options added for the audit (spread assumption, hypothesis count, parity)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from binary_bot.backtesting.config import BacktestConfig


def test_the_new_options_default_to_no_assumption_one_hypothesis_and_fifty_parity_bars() -> None:
    cfg = BacktestConfig()
    assert cfg.assumed_spread_points is None
    assert cfg.family_size == 1
    assert cfg.parity_checks == 50


@pytest.mark.parametrize(
    ("field", "good", "bad"),
    [
        ("assumed_spread_points", (0.1, 12.5, 500.0), (0.0, -1.0, 500.1)),
        ("family_size", (1, 5, 100), (0, -2, 101)),
        ("parity_checks", (0, 50, 1000), (-1, 1001)),
    ],
)
def test_option_bounds(field: str, good: tuple[float, ...], bad: tuple[float, ...]) -> None:
    for value in good:
        assert getattr(BacktestConfig(**{field: value}), field) == value
    for value in bad:
        with pytest.raises(ValidationError):
            BacktestConfig(**{field: value})


def test_an_assumed_spread_of_zero_is_not_a_way_to_say_none() -> None:
    with pytest.raises(ValidationError, match="greater than 0"):
        BacktestConfig(assumed_spread_points=0.0)
