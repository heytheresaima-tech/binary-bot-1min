"""Proxy settlement of a 1-minute signal against MT5 candles (shared by live tracking and backtests).

Entry  = open of the target candle (adversely adjusted by slippage and spread when configured)
Expiry = close of the same candle (60 s later)
CALL wins when expiry > entry, PUT when expiry < entry; a net move inside the tie band is a TIE.

This is a PROXY: MT5 candles are broker bid prices, while a trading platform uses its own feed, its own
entry latency and its own tie/refund rules. Nothing here may be presented as a platform's real result.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from binary_bot.configuration.settings import SettlementSettings
from binary_bot.core.enums import Direction, OutcomeResult

MODEL_NAME = "proxy-mt5-bid-v1"
EXPIRY_SECONDS = 60


@dataclass(frozen=True, slots=True)
class Settlement:
    result: OutcomeResult
    entry: float | None
    expiry: float | None
    net_move_points: float | None  # in the trade's favour, after modelled costs
    note: str = ""


def unresolved(note: str) -> Settlement:
    return Settlement(OutcomeResult.UNRESOLVED, None, None, None, note)


def cost_points(cfg: SettlementSettings, bar_spread_points: float | None) -> float:
    """Adverse cost applied to the entry, in points."""
    cost = cfg.entry_slippage_points
    if cfg.spread_mode == "fixed_points":
        cost += cfg.fixed_spread_points
    elif (
        cfg.spread_mode == "bar_spread"
        and bar_spread_points is not None
        and math.isfinite(bar_spread_points)
        and bar_spread_points > 0
    ):
        cost += bar_spread_points
    return cost


def settle(
    direction: Direction,
    target_open: float,
    target_close: float,
    *,
    point: float,
    cfg: SettlementSettings,
    bar_spread_points: float | None = None,
) -> Settlement:
    if not (math.isfinite(target_open) and math.isfinite(target_close)) or point <= 0:
        return unresolved("target candle prices unavailable")
    sign = direction.sign
    adverse = cost_points(cfg, bar_spread_points) * point
    entry = target_open + sign * adverse
    net_points = round(sign * (target_close - entry) / point, 6)
    if abs(net_points) <= cfg.tie_tolerance_points + 1e-9:
        result = OutcomeResult.LOSS if cfg.tie_rule == "loss" else OutcomeResult.TIE
    elif net_points > 0:
        result = OutcomeResult.WIN
    else:
        result = OutcomeResult.LOSS
    return Settlement(result, entry, target_close, net_points)


def pnl_units(result: OutcomeResult, cfg: SettlementSettings) -> float:
    """Profit in units of stake: win +payout, loss -1, tie/unresolved 0."""
    if result is OutcomeResult.WIN:
        return cfg.payout_ratio
    if result is OutcomeResult.LOSS:
        return -1.0
    return 0.0


def break_even_win_rate(cfg: SettlementSettings) -> float:
    """Win rate (ties excluded) at which expected profit is zero: 1 / (1 + payout)."""
    return 1.0 / (1.0 + cfg.payout_ratio)


def describe(cfg: SettlementSettings) -> dict[str, str]:
    spread = {
        "ignore": "ignored (candles are bid prices; no spread cost modelled)",
        "bar_spread": "the target candle's MT5 spread is added against the trader at entry",
        "fixed_points": f"a fixed {cfg.fixed_spread_points:g} points is added against the trader at entry",
    }[cfg.spread_mode]
    return {
        "model": f"{MODEL_NAME} (PROXY, not any broker's real settlement)",
        "entry": "open of the target candle (the minute after the analysed candle closed)",
        "expiry": f"close of the same candle ({EXPIRY_SECONDS} s after entry)",
        "price_feed": "MT5 M1 bid prices, not a trading platform's own quotes",
        "spread": spread,
        "entry_slippage": f"{cfg.entry_slippage_points:g} points against the trader",
        "tie": (
            f"net move within +-{cfg.tie_tolerance_points:g} points is a tie, "
            + (
                "counted as a loss"
                if cfg.tie_rule == "loss"
                else "refunded (excluded from win rate)"
            )
        ),
        "payout": (
            f"assumed {cfg.payout_ratio:.0%} net profit on a win (break-even win rate "
            f"{break_even_win_rate(cfg):.1%}); the real payout varies and must be checked"
        ),
        "missing_candle": "no candle for the target minute => unresolved (excluded, counted)",
    }
