"""Builds the five strategy modules from settings (single place that knows the full set)."""

from __future__ import annotations

from binary_bot.configuration.settings import StrategiesSettings
from binary_bot.strategies.advanced_price_action import AdvancedPriceActionStrategy
from binary_bot.strategies.base import BaseStrategy, StrategyRunner
from binary_bot.strategies.statistical_reversion import StatisticalReversionStrategy
from binary_bot.strategies.structure_liquidity import StructureLiquidityStrategy
from binary_bot.strategies.trend_continuation import TrendContinuationStrategy
from binary_bot.strategies.volatility_momentum import VolatilityMomentumStrategy


def build_strategies(cfg: StrategiesSettings) -> list[BaseStrategy]:
    return [
        StructureLiquidityStrategy(cfg.structure_liquidity),
        TrendContinuationStrategy(cfg.trend_continuation),
        VolatilityMomentumStrategy(cfg.volatility_momentum),
        AdvancedPriceActionStrategy(cfg.advanced_price_action),
        StatisticalReversionStrategy(cfg.statistical_reversion),
    ]


def build_runner(cfg: StrategiesSettings) -> StrategyRunner:
    return StrategyRunner(build_strategies(cfg))
