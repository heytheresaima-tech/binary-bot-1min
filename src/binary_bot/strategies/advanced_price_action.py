"""Strategy 4 - advanced price action.

Four independent, explicitly parameterised patterns on the last closed M1 bar:

* pin bar at a level - long rejection wick, small body, at a confirmed swing / range extreme after a
  move into that level (reversal);
* engulfing at a level - the bar's body engulfs the previous body in the opposite direction (reversal);
* failed breakout - the previous bar closed beyond the recent range extreme and this bar closes back
  inside with a strong opposite body (reversal);
* compression breakout - a tight cluster of bars (range << ATR) is broken by a strong bar
  (continuation).
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

import numpy as np

from binary_bot.configuration.settings import AdvancedPriceActionSettings
from binary_bot.core.enums import Direction, SetupStyle, StrategyId
from binary_bot.core.models import DataRequirements
from binary_bot.market.features import FeatureSet
from binary_bot.strategies.base import (
    BaseStrategy,
    Decision,
    ScoreBuilder,
    StrategyContext,
    finite,
    ramp,
)

_PRIOR_MOVE_BARS = 5


@dataclass(frozen=True, slots=True)
class _Pattern:
    direction: Direction
    name: str
    score: float
    triggers: tuple[str, ...]
    features: dict[str, float]
    invalidation: str
    explanation: str


class AdvancedPriceActionStrategy(BaseStrategy):
    id = StrategyId.ADVANCED_PRICE_ACTION
    title = "Advanced Price Action (pin / engulfing / failed breakout / compression)"
    setup_styles = MappingProxyType(
        {
            "pin_bar_support": SetupStyle.REVERSAL,
            "pin_bar_resistance": SetupStyle.REVERSAL,
            "engulfing_support": SetupStyle.REVERSAL,
            "engulfing_resistance": SetupStyle.REVERSAL,
            "failed_breakout_high": SetupStyle.REVERSAL,
            "failed_breakout_low": SetupStyle.REVERSAL,
            "compression_breakout_up": SetupStyle.CONTINUATION,
            "compression_breakout_down": SetupStyle.CONTINUATION,
        }
    )

    def __init__(self, cfg: AdvancedPriceActionSettings) -> None:
        super().__init__(cfg.enabled)
        self.cfg = cfg
        self.requirements = DataRequirements(min_m1=120, min_m5=30)

    # ------------------------------------------------------------------ helpers
    def _levels(self, ctx: StrategyContext) -> tuple[float, float]:
        """Nearest *support* and *resistance* known before the last bar (swing or range extreme)."""
        f = ctx.view.m1
        t = len(f) - 1
        supports = [v for v in (f.sl1[t - 1], f.ll_prev[t]) if np.isfinite(v)]
        resistances = [v for v in (f.sh1[t - 1], f.hh_prev[t]) if np.isfinite(v)]
        c = f.close[t - 1]
        sup = max((v for v in supports if v <= c), default=float("nan"))
        res = min((v for v in resistances if v >= c), default=float("nan"))
        return sup, res

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        cfg, f = self.cfg, ctx.view.m1
        t = len(f) - 1
        atr = f.atr[t - 1]
        pct = f.atr_pct[t - 1]  # volatility regime before the pattern bar
        if not finite(atr) or atr <= 0:
            return self.insufficient("ATR not yet defined")
        if np.isfinite(pct) and pct > cfg.atr_pct_max:
            return self.no_setup(
                f"ATR percentile {pct:.0f} above {cfg.atr_pct_max:g}: too volatile"
            )
        # A quiet market is the *premise* of a compression breakout, so the low-volatility gate is
        # applied to the other patterns only.
        quiet = bool(np.isfinite(pct) and pct < cfg.atr_pct_min)
        rng_atr = f.range_[t] / atr
        if rng_atr < cfg.min_range_atr and not self._compressed(f, t):
            return self.no_setup(f"bar range {rng_atr:.2f} ATR below {cfg.min_range_atr:g}")

        patterns: list[_Pattern] = []
        if not quiet:
            sup, res = self._levels(ctx)
            patterns += self._pin_bar(f, t, atr, sup, res)
            patterns += self._engulfing(f, t, atr, sup, res)
            patterns += self._failed_breakout(f, t, atr)
        patterns += self._compression_breakout(f, t, atr)
        if not patterns:
            if quiet:
                return self.no_setup(
                    f"ATR percentile {pct:.0f} below {cfg.atr_pct_min:g} and no compression breakout"
                )
            return self.no_setup("no price-action pattern on the last closed bar")
        if len({p.direction for p in patterns}) > 1:
            return self.no_setup("conflicting price-action patterns on the same bar")
        best = max(patterns, key=lambda p: p.score)
        extra = [p.name for p in patterns if p is not best]
        triggers = list(best.triggers) + ([f"also: {', '.join(extra)}"] if extra else [])
        return self.triggered(
            ctx, best.direction, best.name, triggers, {**best.features, "atr_prev": atr},
            (best.invalidation,), best.score, best.explanation,
        )  # fmt: skip

    def _compressed(self, f: FeatureSet, t: int) -> bool:
        n = self.cfg.compression_bars
        if t - n < 0:
            return False
        atr = f.atr[t - 1]
        return bool(
            np.isfinite(atr)
            and atr > 0
            and float(np.mean(f.range_[t - n : t])) / atr <= self.cfg.compression_ratio
        )

    # ------------------------------------------------------------------ patterns
    def _prior_move(self, f: FeatureSet, t: int, atr: float, sign: int) -> float:
        """ATR-normalised move *into* the level over the preceding bars, in direction `sign`."""
        if t - 1 - _PRIOR_MOVE_BARS < 0:
            return 0.0
        return float(sign * (f.close[t - 1] - f.close[t - 1 - _PRIOR_MOVE_BARS]) / atr)

    def _pin_bar(self, f: FeatureSet, t: int, atr: float, sup: float, res: float) -> list[_Pattern]:
        cfg = self.cfg
        out: list[_Pattern] = []
        body_ratio = f.body_ratio[t]
        if body_ratio > cfg.pin_max_body_ratio or f.range_[t] / atr < cfg.min_range_atr:
            return out
        lo, hi, c = f.low[t], f.high[t], f.close[t]
        low_w, up_w = f.lower_wick_ratio[t], f.upper_wick_ratio[t]
        if low_w >= cfg.pin_wick_ratio and np.isfinite(sup):
            near = (sup - lo) / atr  # >0: wick pierced the support
            prior = self._prior_move(f, t, atr, -1)
            if (
                -cfg.level_proximity_atr <= near <= cfg.level_proximity_atr * 2
                and prior >= cfg.min_prior_move_atr
                and c > sup - cfg.level_proximity_atr * atr
            ):
                sb = (
                    ScoreBuilder()
                    .add("wick", ramp(low_w, cfg.pin_wick_ratio, 0.9), 1.5)
                    .add("small_body", 1 - ramp(body_ratio, 0.0, cfg.pin_max_body_ratio))
                    .add("prior_move", ramp(prior, cfg.min_prior_move_atr, 3.0))
                    .add("level_proximity", 1 - abs(near) / (cfg.level_proximity_atr * 2 or 1))
                )
                out.append(_Pattern(
                    Direction.CALL, "pin_bar_support", sb.score,
                    (f"lower wick {low_w:.0%} of range, body {body_ratio:.0%}",
                     f"rejected support {sup:.5f} (wick reached {lo:.5f})",
                     f"{prior:.2f} ATR decline into the level over {_PRIOR_MOVE_BARS} bars"),
                    {"level": sup, "wick_ratio": low_w, "body_ratio": body_ratio, "prior_move_atr": prior,
                     "level_distance_atr": near, **sb.components},
                    f"Close below {lo:.5f} (pin low) invalidates the rejection.",
                    "Bullish pin bar rejecting a known support after a decline.",
                ))  # fmt: skip
        if up_w >= cfg.pin_wick_ratio and np.isfinite(res):
            near = (hi - res) / atr
            prior = self._prior_move(f, t, atr, 1)
            if (
                -cfg.level_proximity_atr <= near <= cfg.level_proximity_atr * 2
                and prior >= cfg.min_prior_move_atr
                and c < res + cfg.level_proximity_atr * atr
            ):
                sb = (
                    ScoreBuilder()
                    .add("wick", ramp(up_w, cfg.pin_wick_ratio, 0.9), 1.5)
                    .add("small_body", 1 - ramp(body_ratio, 0.0, cfg.pin_max_body_ratio))
                    .add("prior_move", ramp(prior, cfg.min_prior_move_atr, 3.0))
                    .add("level_proximity", 1 - abs(near) / (cfg.level_proximity_atr * 2 or 1))
                )
                out.append(_Pattern(
                    Direction.PUT, "pin_bar_resistance", sb.score,
                    (f"upper wick {up_w:.0%} of range, body {body_ratio:.0%}",
                     f"rejected resistance {res:.5f} (wick reached {hi:.5f})",
                     f"{prior:.2f} ATR advance into the level over {_PRIOR_MOVE_BARS} bars"),
                    {"level": res, "wick_ratio": up_w, "body_ratio": body_ratio, "prior_move_atr": prior,
                     "level_distance_atr": near, **sb.components},
                    f"Close above {hi:.5f} (pin high) invalidates the rejection.",
                    "Bearish pin bar rejecting a known resistance after an advance.",
                ))  # fmt: skip
        return out

    def _engulfing(
        self, f: FeatureSet, t: int, atr: float, sup: float, res: float
    ) -> list[_Pattern]:
        cfg = self.cfg
        out: list[_Pattern] = []
        o, c, po, pc = f.open[t], f.close[t], f.open[t - 1], f.close[t - 1]
        body, pbody = abs(c - o), abs(pc - po)
        if (
            body < 1.2 * pbody
            or body < cfg.min_range_atr * 0.5 * atr
            or f.body_ratio[t] < cfg.failed_breakout_body_ratio
        ):
            return out
        if c > o and pc < po and c >= po and o <= pc:  # bullish engulfing
            near = (
                np.isfinite(sup)
                and (min(f.low[t], f.low[t - 1]) - sup) / atr <= cfg.level_proximity_atr
            )
            prior = self._prior_move(f, t, atr, -1)
            if near and prior >= cfg.min_prior_move_atr:
                sb = (
                    ScoreBuilder()
                    .add("engulf_size", ramp(body / max(pbody, 1e-12), 1.2, 3.0))
                    .add("body_ratio", ramp(f.body_ratio[t], cfg.failed_breakout_body_ratio, 0.95))
                    .add("prior_move", ramp(prior, cfg.min_prior_move_atr, 3.0))
                    .add("close_location", ramp(f.close_pos[t], 0.6, 0.95))
                )
                out.append(_Pattern(
                    Direction.CALL, "engulfing_support", sb.score,
                    (f"bullish body {body / atr:.2f} ATR engulfs previous bearish body ({pbody / atr:.2f} ATR)",
                     f"at support {sup:.5f}", f"{prior:.2f} ATR decline into the level"),
                    {"level": sup, "body_atr": body / atr, "prior_body_atr": pbody / atr,
                     "prior_move_atr": prior, **sb.components},
                    f"Close below {float(min(f.low[t], f.low[t - 1])):.5f} invalidates the engulfing.",
                    "Bullish engulfing at support after a decline.",
                ))  # fmt: skip
        if c < o and pc > po and c <= po and o >= pc:  # bearish engulfing
            near = (
                np.isfinite(res)
                and (res - max(f.high[t], f.high[t - 1])) / atr >= -cfg.level_proximity_atr
            )
            prior = self._prior_move(f, t, atr, 1)
            if near and prior >= cfg.min_prior_move_atr:
                sb = (
                    ScoreBuilder()
                    .add("engulf_size", ramp(body / max(pbody, 1e-12), 1.2, 3.0))
                    .add("body_ratio", ramp(f.body_ratio[t], cfg.failed_breakout_body_ratio, 0.95))
                    .add("prior_move", ramp(prior, cfg.min_prior_move_atr, 3.0))
                    .add("close_location", ramp(1 - f.close_pos[t], 0.6, 0.95))
                )
                out.append(_Pattern(
                    Direction.PUT, "engulfing_resistance", sb.score,
                    (f"bearish body {body / atr:.2f} ATR engulfs previous bullish body ({pbody / atr:.2f} ATR)",
                     f"at resistance {res:.5f}", f"{prior:.2f} ATR advance into the level"),
                    {"level": res, "body_atr": body / atr, "prior_body_atr": pbody / atr,
                     "prior_move_atr": prior, **sb.components},
                    f"Close above {float(max(f.high[t], f.high[t - 1])):.5f} invalidates the engulfing.",
                    "Bearish engulfing at resistance after an advance.",
                ))  # fmt: skip
        return out

    def _failed_breakout(self, f: FeatureSet, t: int, atr: float) -> list[_Pattern]:
        cfg = self.cfg
        out: list[_Pattern] = []
        hh, ll = f.hh_prev[t - 1], f.ll_prev[t - 1]  # range known before the breakout bar
        pc, c, o = f.close[t - 1], f.close[t], f.open[t]
        body_ratio = f.body_ratio[t]
        if (
            finite(hh)
            and pc > hh + cfg.breakout_buffer_atr * atr
            and c < hh
            and c < o
            and body_ratio >= cfg.failed_breakout_body_ratio
        ):
            back = (hh - c) / atr
            sb = (
                ScoreBuilder()
                .add("reversal_body", ramp(body_ratio, cfg.failed_breakout_body_ratio, 0.95))
                .add("close_back_inside", ramp(back, 0.0, 1.0))
                .add("false_break_depth", ramp((pc - hh) / atr, cfg.breakout_buffer_atr, 0.8))
            )
            out.append(_Pattern(
                Direction.PUT, "failed_breakout_high", sb.score,
                (f"previous bar closed {(pc - hh) / atr:.2f} ATR above range high {hh:.5f}",
                 f"this bar closed back inside at {c:.5f} with a {body_ratio:.0%} bearish body"),
                {"range_high": hh, "break_close": pc, "close_back_atr": back, "body_ratio": body_ratio, **sb.components},
                f"Close above {float(f.high[t - 1]):.5f} (false-break high) invalidates the reversal.",
                "Breakout above the range failed: price closed back inside on the next bar.",
            ))  # fmt: skip
        if (
            finite(ll)
            and pc < ll - cfg.breakout_buffer_atr * atr
            and c > ll
            and c > o
            and body_ratio >= cfg.failed_breakout_body_ratio
        ):
            back = (c - ll) / atr
            sb = (
                ScoreBuilder()
                .add("reversal_body", ramp(body_ratio, cfg.failed_breakout_body_ratio, 0.95))
                .add("close_back_inside", ramp(back, 0.0, 1.0))
                .add("false_break_depth", ramp((ll - pc) / atr, cfg.breakout_buffer_atr, 0.8))
            )
            out.append(_Pattern(
                Direction.CALL, "failed_breakout_low", sb.score,
                (f"previous bar closed {(ll - pc) / atr:.2f} ATR below range low {ll:.5f}",
                 f"this bar closed back inside at {c:.5f} with a {body_ratio:.0%} bullish body"),
                {"range_low": ll, "break_close": pc, "close_back_atr": back, "body_ratio": body_ratio, **sb.components},
                f"Close below {float(f.low[t - 1]):.5f} (false-break low) invalidates the reversal.",
                "Breakdown below the range failed: price closed back inside on the next bar.",
            ))  # fmt: skip
        return out

    def _compression_breakout(self, f: FeatureSet, t: int, atr: float) -> list[_Pattern]:
        cfg = self.cfg
        n = cfg.compression_bars
        if t - n < 0:
            return []
        box_hi = float(np.max(f.high[t - n : t]))
        box_lo = float(np.min(f.low[t - n : t]))
        avg_range = float(np.mean(f.range_[t - n : t]))
        ratio = avg_range / atr
        if ratio > cfg.compression_ratio:
            return []
        c, o, body_ratio, rng = f.close[t], f.open[t], f.body_ratio[t], f.range_[t]
        if body_ratio < cfg.breakout_body_ratio or rng < cfg.breakout_range_mult * avg_range:
            return []
        buf = cfg.breakout_buffer_atr * atr
        out: list[_Pattern] = []
        for sign, level, direction, name in (
            (1, box_hi, Direction.CALL, "compression_breakout_up"),
            (-1, box_lo, Direction.PUT, "compression_breakout_down"),
        ):
            if sign * (c - level) > buf and sign * (c - o) > 0:
                sb = (
                    ScoreBuilder()
                    .add("compression", 1 - ramp(ratio, 0.2, cfg.compression_ratio))
                    .add("breakout_body", ramp(body_ratio, cfg.breakout_body_ratio, 0.95))
                    .add("range_expansion", ramp(rng / avg_range, cfg.breakout_range_mult, 3.0))
                    .add(
                        "break_distance",
                        ramp(sign * (c - level) / atr, cfg.breakout_buffer_atr, 0.8),
                    )
                )
                word = "above" if sign > 0 else "below"
                out.append(_Pattern(
                    direction, name, sb.score,
                    (f"{n}-bar range averaged {ratio:.2f} ATR (compressed, limit {cfg.compression_ratio:g})",
                     f"closed {sign * (c - level) / atr:.2f} ATR {word} the box {level:.5f}",
                     f"breakout bar {rng / avg_range:.1f}x the box's average range, body {body_ratio:.0%}"),
                    {"box_high": box_hi, "box_low": box_lo, "compression_ratio": ratio,
                     "range_multiple": rng / avg_range, "body_ratio": body_ratio, **sb.components},
                    f"Close back inside the box (beyond {level:.5f}) invalidates the breakout.",
                    "Break of a tight consolidation by a strong expansion bar.",
                ))  # fmt: skip
        return out
