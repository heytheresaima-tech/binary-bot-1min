"""Strategy 2 - trend continuation.

The trend is read on M5 (and must not be opposed by M15) using only *completed* higher-timeframe
bars. Entry is a pullback-and-resume pattern on M1: after an impulse leg, price retraces between
`min_retrace` and `max_retrace` of the leg, reaches the vicinity of the 21-EMA and then closes back
in the trend direction above/below the previous bar's extreme.
"""

from __future__ import annotations

from types import MappingProxyType

import numpy as np

from binary_bot.configuration.settings import TrendContinuationSettings
from binary_bot.core.enums import Direction, SetupStyle, StrategyId
from binary_bot.core.models import DataRequirements
from binary_bot.market.features import trend_bias
from binary_bot.strategies.base import (
    BaseStrategy,
    Decision,
    ScoreBuilder,
    StrategyContext,
    finite,
    peak,
    ramp,
)


class TrendContinuationStrategy(BaseStrategy):
    id = StrategyId.TREND_CONTINUATION
    title = "Trend Continuation (M5/M15 bias, M1 pullback)"
    setup_styles = MappingProxyType(
        {
            "pullback_resume_up": SetupStyle.CONTINUATION,
            "pullback_resume_down": SetupStyle.CONTINUATION,
        }
    )

    def __init__(self, cfg: TrendContinuationSettings) -> None:
        super().__init__(cfg.enabled)
        self.cfg = cfg
        self.requirements = DataRequirements(
            min_m1=max(120, 2 * cfg.pullback_lookback + 5), min_m5=cfg.min_htf_bars, min_m15=20
        )

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        cfg, v = self.cfg, ctx.view
        b5 = trend_bias(v.m5, min_bars=cfg.min_htf_bars)
        if not b5.available or b5.direction == 0:
            return self.no_setup("M5 trend not established (EMA stack not aligned)")
        direction = Direction.CALL if b5.direction > 0 else Direction.PUT
        adx5, er5 = v.m5.last("adx"), v.m5.last("er")
        if not finite(adx5, er5):
            return self.insufficient("M5 ADX/ER undefined")
        if adx5 < cfg.min_adx_m5 or er5 < cfg.min_er_m5:
            return self.no_setup(
                f"M5 trend too weak (ADX {adx5:.1f} < {cfg.min_adx_m5:g} or ER {er5:.2f} < {cfg.min_er_m5:g})"
            )

        f = v.m1
        t = len(f) - 1
        sign = direction.sign
        lookback = cfg.pullback_lookback
        atr = f.atr[t - 1]
        o, c = f.open[t], f.close[t]
        if not finite(atr, o, c, f.ema_fast[t], f.ema_mid[t]) or atr <= 0:
            return self.insufficient("M1 EMA/ATR undefined")

        # impulse leg and pullback measured in the trend direction ("favourable" price series)
        fav_high = f.high if sign > 0 else -f.low
        fav_low = f.low if sign > 0 else -f.high
        window = fav_high[t - lookback + 1 : t + 1]
        i_peak = t - lookback + 1 + int(np.flatnonzero(window == window.max())[-1])
        if i_peak >= t:
            return self.no_setup("no pullback: the last bar made the extreme")
        leg_start = float(fav_low[t - 2 * lookback + 1 : i_peak + 1].min())
        peak_px = float(fav_high[i_peak])
        pullback_slice = fav_low[i_peak + 1 : t + 1]
        pullback_px = float(pullback_slice.min())
        i_pull = i_peak + 1 + int(np.argmin(pullback_slice))
        leg = peak_px - leg_start
        if leg <= 0:
            return self.no_setup("no impulse leg before the pullback")
        retrace = (peak_px - pullback_px) / leg
        if not cfg.min_retrace <= retrace <= cfg.max_retrace:
            return self.no_setup(
                f"retracement {retrace:.0%} outside {cfg.min_retrace:.0%}-{cfg.max_retrace:.0%} of the impulse leg"
            )

        ema_at_pull = float(f.ema_mid[i_pull])
        pull_actual = pullback_px if sign > 0 else -pullback_px
        touch_gap = sign * (pull_actual - ema_at_pull) / atr  # >0: low stayed above EMA (long case)
        if touch_gap > cfg.pullback_touch_atr:
            return self.no_setup(
                f"pullback stopped {touch_gap:.2f} ATR away from the 21-EMA (limit {cfg.pullback_touch_atr:g})"
            )

        body_ratio = f.body_ratio[t]
        resumed = sign * (c - o) > 0 and body_ratio >= cfg.min_body_ratio
        prev_extreme = f.high[t - 1] if sign > 0 else f.low[t - 1]
        broke_prev = sign * (c - prev_extreme) > 0
        above_ema = sign * (c - f.ema_mid[t]) > 0 and sign * (f.ema_fast[t] - f.ema_mid[t]) > 0
        if not (resumed and broke_prev and above_ema):
            return self.no_setup(
                "pullback present but no resumption bar "
                f"(trend-direction body={resumed}, beyond prior extreme={broke_prev}, EMA side={above_ema})"
            )

        b15 = trend_bias(v.m15, min_bars=20)
        if b15.available and b15.direction == -sign:
            return self.vetoed("M15 trend opposes the M5 trend direction")

        m15_align = 1.0 if (b15.available and b15.direction == sign) else 0.6
        sb = (
            ScoreBuilder()
            .add("m5_trend_strength", ramp(adx5, cfg.min_adx_m5, 40.0), 1.5)
            .add("m5_efficiency", ramp(er5, cfg.min_er_m5, 0.5))
            .add("m15_alignment", m15_align)
            .add("retracement_quality", peak(retrace, 0.45, 0.35))
            .add("resumption_body", ramp(body_ratio, cfg.min_body_ratio, 0.9))
            .add("resumption_strength", ramp(sign * (c - prev_extreme) / atr, 0.0, 0.5))
        )
        word = "up" if sign > 0 else "down"
        return self.triggered(
            ctx, direction, f"pullback_resume_{word}",
            (
                f"M5 trend {word} (ADX {adx5:.1f}, ER {er5:.2f}); M15 {'aligned' if m15_align == 1.0 else 'neutral'}",
                f"pullback of {retrace:.0%} of the impulse leg reached the 21-EMA zone",
                f"resumption bar body {body_ratio:.0%} closing beyond the previous bar's extreme",
            ),
            {"adx_m5": adx5, "er_m5": er5, "retrace": retrace, "touch_gap_atr": touch_gap,
             "body_ratio": body_ratio, "atr_prev": atr, "m15_direction": float(b15.direction),
             **sb.components},
            (f"Close back {'below' if sign > 0 else 'above'} the 21-EMA ({float(f.ema_mid[t]):.5f}) invalidates the pullback.",),
            sb.score,
            f"Trend-continuation entry: established M5 trend, shallow M1 pullback, bar resumes {word}.",
        )  # fmt: skip
