"""Strategy 3 - volatility expansion with momentum confirmation.

Fires only inside a volatility window (neither dead nor extreme), when short-term volatility is
expanding and the last bar is a strong, well-closed impulse with accelerating rate of change.
Exhaustion, climax and abnormal bars veto the setup, as does an opposing M5 trend.
"""

from __future__ import annotations

from types import MappingProxyType

from binary_bot.configuration.settings import VolatilityMomentumSettings
from binary_bot.core.enums import Direction, SetupStyle, StrategyId
from binary_bot.core.models import DataRequirements
from binary_bot.market.features import trend_bias
from binary_bot.strategies.base import (
    BaseStrategy,
    Decision,
    ScoreBuilder,
    StrategyContext,
    finite,
    ramp,
)

STRONG_HTF_ADX = 25.0


class VolatilityMomentumStrategy(BaseStrategy):
    id = StrategyId.VOLATILITY_MOMENTUM
    title = "Volatility & Momentum"
    setup_styles = MappingProxyType(
        {
            "momentum_impulse_up": SetupStyle.CONTINUATION,
            "momentum_impulse_down": SetupStyle.CONTINUATION,
        }
    )

    def __init__(self, cfg: VolatilityMomentumSettings) -> None:
        super().__init__(cfg.enabled)
        self.cfg = cfg
        self.requirements = DataRequirements(min_m1=120, min_m5=30)

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        cfg, f = self.cfg, ctx.view.m1
        t = len(f) - 1
        atr = f.atr[t - 1]
        roc, roc_slow, accel = f.roc_fast[t], f.roc_slow[t], f.accel[t]
        # percentile of the volatility regime *before* the trigger bar (the bar itself is judged by
        # the abnormal-range / climax vetoes below, not by lifting its own regime percentile)
        pct, vol_ratio = f.atr_pct[t - 1], f.vol_ratio[t]
        if not finite(atr, roc, roc_slow, accel, pct, vol_ratio) or atr <= 0:
            return self.insufficient("momentum/volatility features undefined")
        if not cfg.atr_pct_min <= pct <= cfg.atr_pct_max:
            return self.no_setup(
                f"ATR percentile {pct:.0f} outside {cfg.atr_pct_min:g}-{cfg.atr_pct_max:g} window"
            )
        if vol_ratio < cfg.min_vol_ratio:
            return self.no_setup(
                f"volatility not expanding (short/long ATR {vol_ratio:.2f} < {cfg.min_vol_ratio:g})"
            )
        if abs(roc) < cfg.min_roc_fast_atr:
            return self.no_setup(f"momentum {abs(roc):.2f} ATR below {cfg.min_roc_fast_atr:g}")
        sign = 1 if roc > 0 else -1
        direction = Direction.CALL if sign > 0 else Direction.PUT
        o, c = f.open[t], f.close[t]
        body = sign * (c - o)
        body_atr = body / atr
        body_ratio = f.body_ratio[t]
        close_pos = f.close_pos[t]
        close_ok = (
            close_pos >= cfg.min_close_position
            if sign > 0
            else close_pos <= 1 - cfg.min_close_position
        )
        if (
            body <= 0
            or body_atr < cfg.min_body_atr
            or body_ratio < cfg.min_body_ratio
            or not close_ok
        ):
            return self.no_setup(
                f"last bar is not a clean impulse (body {body_atr:.2f} ATR, {body_ratio:.0%} of range, "
                f"close position {close_pos:.0%})"
            )
        if sign * accel <= 0:
            return self.no_setup("momentum is decelerating")

        # ---- vetoes ---------------------------------------------------------------------
        range_exp = f.range_exp[t]
        if range_exp > cfg.abnormal_range_atr:
            return self.vetoed(
                f"abnormal bar range {range_exp:.1f} ATR (limit {cfg.abnormal_range_atr:g})"
            )
        if sign * roc_slow >= cfg.exhaustion_atr:
            return self.vetoed(
                f"exhaustion: {sign * roc_slow:.1f} ATR move over the slow window "
                f"(limit {cfg.exhaustion_atr:g})"
            )
        vol_rel = f.vol_rel[t]
        if (
            range_exp >= cfg.climax_range_atr
            and finite(vol_rel)
            and vol_rel >= cfg.climax_volume_mult
        ):
            return self.vetoed(
                f"climax bar: range {range_exp:.1f} ATR on {vol_rel:.1f}x average tick volume"
            )
        b5 = trend_bias(ctx.view.m5)
        adx5 = ctx.view.m5.last("adx")
        if b5.available and b5.direction == -sign and finite(adx5) and adx5 >= STRONG_HTF_ADX:
            return self.vetoed(f"M5 trend opposes the move (ADX {adx5:.1f})")

        htf = 1.0 if (b5.available and b5.direction == sign) else 0.6
        sb = (
            ScoreBuilder()
            .add("momentum", ramp(sign * roc, cfg.min_roc_fast_atr, 2.5), 1.5)
            .add("body_vs_atr", ramp(body_atr, cfg.min_body_atr, 1.5))
            .add("body_ratio", ramp(body_ratio, cfg.min_body_ratio, 0.95))
            .add(
                "close_location",
                ramp(close_pos if sign > 0 else 1 - close_pos, cfg.min_close_position, 0.98),
            )
            .add("volatility_expansion", ramp(vol_ratio, cfg.min_vol_ratio, 1.5))
            .add("acceleration", ramp(sign * accel, 0.0, 0.5))
            .add("htf_alignment", htf)
        )
        word = "up" if sign > 0 else "down"
        return self.triggered(
            ctx, direction, f"momentum_impulse_{word}",
            (
                f"3-bar momentum {sign * roc:.2f} ATR, accelerating",
                f"impulse bar body {body_atr:.2f} ATR ({body_ratio:.0%} of range), close at {close_pos:.0%} of range",
                f"short/long ATR {vol_ratio:.2f} (expanding), ATR percentile {pct:.0f}",
            ),
            {"roc_fast_atr": roc, "roc_slow_atr": roc_slow, "accel": accel, "body_atr": body_atr,
             "body_ratio": body_ratio, "close_position": close_pos, "vol_ratio": vol_ratio,
             "atr_percentile": pct, "range_atr": range_exp, "atr_prev": atr, **sb.components},
            (f"A close back inside the impulse bar ({o:.5f}) invalidates the momentum.",),
            sb.score,
            "Volatility expansion with confirmed directional momentum and no exhaustion signs.",
        )  # fmt: skip
