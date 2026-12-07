"""Strategy 5 - statistical mean reversion with a hard trend veto.

Looks for a statistically stretched close (|z| >= z_entry against the rolling mean) that has
*started to retreat* (reversal candle toward the mean, z pulled back). Fades are the riskiest idea in
a trending market, so the veto layer is strict: trend strength (ADX/ER/slope), a strong higher-timeframe
trend, or a deviation that persists for many bars each turn the setup into VETOED - never a signal.
"""

from __future__ import annotations

from types import MappingProxyType

import numpy as np

from binary_bot.configuration.settings import StatisticalReversionSettings
from binary_bot.core.enums import Direction, SetupStyle, StrategyId
from binary_bot.core.models import DataRequirements
from binary_bot.strategies.base import (
    BaseStrategy,
    Decision,
    ScoreBuilder,
    StrategyContext,
    finite,
    peak,
    ramp,
)


class StatisticalReversionStrategy(BaseStrategy):
    id = StrategyId.STATISTICAL_REVERSION
    title = "Statistical Mean Reversion (trend veto)"
    setup_styles = MappingProxyType(
        {
            "mean_reversion_up": SetupStyle.REVERSAL,
            "mean_reversion_down": SetupStyle.REVERSAL,
        }
    )

    def __init__(self, cfg: StatisticalReversionSettings) -> None:
        super().__init__(cfg.enabled)
        self.cfg = cfg
        self.requirements = DataRequirements(min_m1=150, min_m5=30)

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        cfg, f = self.cfg, ctx.view.m1
        t = len(f) - 1
        z_now, atr = f.z[t], f.atr[t - 1]
        dist = f.dist_ema_atr[t]
        if not finite(z_now, atr, dist) or atr <= 0:
            return self.insufficient("z-score/ATR not yet defined")

        # extreme of the last few bars (including the current one)
        lb = cfg.lookback_extreme_bars
        window = f.z[t - lb + 1 : t + 1]
        if not np.all(np.isfinite(window)):
            return self.insufficient("z-score window undefined")
        j = int(np.argmax(np.abs(window)))
        z_ext = float(window[j])
        if abs(z_ext) < cfg.z_entry:
            return self.no_setup(f"|z| {abs(z_ext):.2f} below entry threshold {cfg.z_entry:g}")
        side = 1 if z_ext > 0 else -1  # +1: price stretched ABOVE the mean -> fade with PUT
        direction = Direction.PUT if side > 0 else Direction.CALL

        # ---- trend veto (a stretched price in a trend is continuation, not reversion) ----------
        adx, er, slope = f.adx[t], f.er[t], f.slope_norm[t]
        vetoes: list[str] = []
        if finite(adx) and adx >= cfg.max_adx:
            vetoes.append(f"ADX {adx:.1f} >= {cfg.max_adx:g}")
        if finite(er) and er >= cfg.max_er:
            vetoes.append(f"efficiency ratio {er:.2f} >= {cfg.max_er:g}")
        if finite(slope) and abs(slope) >= cfg.max_abs_slope:
            vetoes.append(f"trend slope {slope:+.3f} ATR/bar beyond +-{cfg.max_abs_slope:g}")
        adx5 = ctx.view.m5.last("adx")
        if finite(adx5) and adx5 >= cfg.max_adx_m5:
            vetoes.append(f"M5 ADX {adx5:.1f} >= {cfg.max_adx_m5:g}")
        persist = 0
        for k in range(t, max(-1, t - 60), -1):
            zk = f.z[k]
            if np.isfinite(zk) and side * zk >= cfg.z_persist_level:
                persist += 1
            else:
                break
        if persist > cfg.max_persistence_bars:
            vetoes.append(
                f"deviation persisted {persist} bars beyond |z| {cfg.z_persist_level:g} "
                f"(limit {cfg.max_persistence_bars}) - behaves like a trend"
            )
        if abs(z_ext) > cfg.z_max:
            vetoes.append(
                f"|z| {abs(z_ext):.2f} beyond {cfg.z_max:g}: extreme move, likely regime break"
            )
        if vetoes:
            return self.vetoed("trend veto: " + "; ".join(vetoes))

        # ---- stretch and retreat confirmation -----------------------------------------------
        ext_idx = t - lb + 1 + j
        dist_ext = f.dist_ema_atr[ext_idx]
        if not finite(dist_ext) or not cfg.min_dist_atr <= side * dist_ext <= cfg.max_dist_atr:
            return self.no_setup(
                f"stretch from the 21-EMA {side * dist_ext:.2f} ATR outside "
                f"{cfg.min_dist_atr:g}-{cfg.max_dist_atr:g}"
            )
        retreat = abs(z_ext) - side * z_now
        o, c = f.open[t], f.close[t]
        reversal_bar = side * (c - o) < 0
        if side * z_now <= 0 or retreat < cfg.min_z_retreat:
            return self.no_setup(
                f"no retreat yet (z {z_now:+.2f} vs extreme {z_ext:+.2f}, need {cfg.min_z_retreat:g})"
            )
        if not reversal_bar:
            return self.no_setup("last bar did not close toward the mean")
        sb = (
            ScoreBuilder()
            .add("stretch", ramp(abs(z_ext), cfg.z_entry, cfg.z_max * 0.85), 1.5)
            .add("retreat", ramp(retreat, cfg.min_z_retreat, 1.0))
            .add("range_regime", 1 - ramp(adx if finite(adx) else cfg.max_adx, 8.0, cfg.max_adx))
            .add("efficiency_low", 1 - ramp(er if finite(er) else cfg.max_er, 0.1, cfg.max_er))
            .add("reversal_body", ramp(f.body_ratio[t], 0.3, 0.8))
            .add("fresh_extreme", peak(float(persist), 1.0, float(cfg.max_persistence_bars)))
        )
        word = "above" if side > 0 else "below"
        return self.triggered(
            ctx, direction, f"mean_reversion_{'down' if side > 0 else 'up'}",
            (
                f"close stretched {abs(z_ext):.2f} sigma {word} the rolling mean, {side * dist_ext:.2f} ATR from the 21-EMA",
                f"retreating: z {z_ext:+.2f} -> {z_now:+.2f}, last bar closed toward the mean",
                f"trend veto clear: ADX {adx:.1f}, ER {er:.2f}, slope {slope:+.3f}, M5 ADX {adx5:.1f}",
            ),
            {"z_extreme": z_ext, "z_now": z_now, "retreat": retreat, "dist_ema_atr": side * dist_ext,
             "adx": adx, "er": er, "slope": slope, "adx_m5": adx5, "persistence_bars": float(persist),
             "atr_prev": atr, **sb.components},
            (f"A new extreme beyond |z| {abs(z_ext):.2f} invalidates the fade.",),
            sb.score,
            "Statistically stretched price starting to revert in a non-trending regime.",
        )  # fmt: skip
