"""Strategy 1 - market structure and liquidity.

Setups (all use *confirmed* swing pivots, i.e. a pivot is only used `swing_right` bars after it
formed, so nothing here can see the future):

* liquidity sweep: a bar wicks beyond the latest swing high/low (stops taken) but closes back inside
  with a long rejection wick -> trade the reversal;
* BOS (break of structure): a displacement bar closes beyond the latest swing in the direction of the
  prevailing structure -> continuation;
* CHOCH (change of character): the same break but against the prevailing structure -> early reversal.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from binary_bot.configuration.settings import StructureLiquiditySettings
from binary_bot.core.enums import Direction, SetupStyle, StrategyId
from binary_bot.core.models import DataRequirements
from binary_bot.market.features import structure_bias, trend_bias
from binary_bot.strategies.base import (
    BaseStrategy,
    Decision,
    ScoreBuilder,
    StrategyContext,
    finite,
    peak,
    ramp,
)


@dataclass(frozen=True, slots=True)
class _Setup:
    direction: Direction
    name: str
    score: float
    triggers: tuple[str, ...]
    features: dict[str, float]
    invalidation: str
    explanation: str


class StructureLiquidityStrategy(BaseStrategy):
    id = StrategyId.STRUCTURE_LIQUIDITY
    title = "Structure & Liquidity (BOS / CHOCH / sweeps)"
    setup_styles = MappingProxyType(
        {
            "liquidity_sweep_high": SetupStyle.REVERSAL,
            "liquidity_sweep_low": SetupStyle.REVERSAL,
            "bos_up": SetupStyle.CONTINUATION,
            "bos_down": SetupStyle.CONTINUATION,
            "choch_up": SetupStyle.REVERSAL,
            "choch_down": SetupStyle.REVERSAL,
        }
    )

    def __init__(self, cfg: StructureLiquiditySettings) -> None:
        super().__init__(cfg.enabled)
        self.cfg = cfg
        self.requirements = DataRequirements(min_m1=120, min_m5=30)

    def _htf_alignment(self, ctx: StrategyContext, direction: Direction) -> tuple[float, str]:
        bias = trend_bias(ctx.view.m5)
        if not bias.available or bias.direction == 0:
            return 0.6, "M5 bias neutral"
        if bias.direction == direction.sign:
            return 1.0, "aligned with M5 trend"
        return 0.25, "against M5 trend"

    def _evaluate(self, ctx: StrategyContext) -> Decision:
        f, cfg = ctx.view.m1, self.cfg
        t = len(f) - 1
        o, h, lo, c = f.open[t], f.high[t], f.low[t], f.close[t]
        atr = f.atr[t - 1]
        if not finite(o, h, lo, c, atr) or atr <= 0:
            return self.insufficient("ATR not yet defined")
        rng = h - lo
        range_atr = rng / atr
        body_ratio = f.body_ratio[t]
        up_wick, low_wick, close_pos = f.upper_wick_ratio[t], f.lower_wick_ratio[t], f.close_pos[t]
        sh, sh_idx, sh2 = f.sh1[t - 1], int(f.sh1_idx[t - 1]), f.sh2[t - 1]
        sl, sl_idx, sl2 = f.sl1[t - 1], int(f.sl1_idx[t - 1]), f.sl2[t - 1]
        prev_close = f.close[t - 1]
        bias_before = structure_bias(sh, sh2, sl, sl2)
        setups: list[_Setup] = []
        notes: list[str] = []

        # ---- liquidity sweeps ------------------------------------------------------
        if range_atr >= cfg.min_range_atr:
            if finite(sh) and t - 1 - sh_idx <= cfg.max_level_age_bars:
                depth = (h - sh) / atr
                if (
                    h > sh + cfg.sweep_buffer_atr * atr
                    and c < sh
                    and up_wick >= cfg.min_wick_ratio
                    and close_pos <= cfg.reversal_close_position
                ):
                    align, align_txt = self._htf_alignment(ctx, Direction.PUT)
                    age = t - 1 - sh_idx
                    sb = (
                        ScoreBuilder()
                        .add("rejection_wick", ramp(up_wick, cfg.min_wick_ratio, 0.85), 1.5)
                        .add("sweep_depth", peak(depth, 0.35, 0.8))
                        .add(
                            "close_rejection",
                            ramp(1 - close_pos, 1 - cfg.reversal_close_position, 0.95),
                        )
                        .add("bar_range", ramp(range_atr, cfg.min_range_atr, 2.0))
                        .add("level_recency", 1 - age / cfg.max_level_age_bars, 0.5)
                        .add("htf_alignment", align, 1.2)
                    )
                    setups.append(
                        _Setup(
                            Direction.PUT, "liquidity_sweep_high", sb.score,
                            (
                                f"high {h:.5f} swept swing high {sh:.5f} by {depth:.2f} ATR",
                                f"closed back below the level at {c:.5f}",
                                f"upper wick {up_wick:.0%} of range, close in lower {close_pos:.0%}",
                                align_txt,
                            ),
                            {"level": sh, "level_age_bars": age, "sweep_depth_atr": depth,
                             "wick_ratio": up_wick, "close_position": close_pos,
                             "range_atr": range_atr, "atr_prev": atr, **sb.components},
                            f"Close above {sh:.5f} (swept level) invalidates the reversal.",
                            "Buy-side liquidity above the latest swing high was taken and price "
                            "rejected back inside the range.",
                        )
                    )  # fmt: skip
            if finite(sl) and t - 1 - sl_idx <= cfg.max_level_age_bars:
                depth = (sl - lo) / atr
                if (
                    lo < sl - cfg.sweep_buffer_atr * atr
                    and c > sl
                    and low_wick >= cfg.min_wick_ratio
                    and close_pos >= 1 - cfg.reversal_close_position
                ):
                    align, align_txt = self._htf_alignment(ctx, Direction.CALL)
                    age = t - 1 - sl_idx
                    sb = (
                        ScoreBuilder()
                        .add("rejection_wick", ramp(low_wick, cfg.min_wick_ratio, 0.85), 1.5)
                        .add("sweep_depth", peak(depth, 0.35, 0.8))
                        .add(
                            "close_rejection",
                            ramp(close_pos, 1 - cfg.reversal_close_position, 0.95),
                        )
                        .add("bar_range", ramp(range_atr, cfg.min_range_atr, 2.0))
                        .add("level_recency", 1 - age / cfg.max_level_age_bars, 0.5)
                        .add("htf_alignment", align, 1.2)
                    )
                    setups.append(
                        _Setup(
                            Direction.CALL, "liquidity_sweep_low", sb.score,
                            (
                                f"low {lo:.5f} swept swing low {sl:.5f} by {depth:.2f} ATR",
                                f"closed back above the level at {c:.5f}",
                                f"lower wick {low_wick:.0%} of range, close in upper {close_pos:.0%}",
                                align_txt,
                            ),
                            {"level": sl, "level_age_bars": age, "sweep_depth_atr": depth,
                             "wick_ratio": low_wick, "close_position": close_pos,
                             "range_atr": range_atr, "atr_prev": atr, **sb.components},
                            f"Close below {sl:.5f} (swept level) invalidates the reversal.",
                            "Sell-side liquidity below the latest swing low was taken and price "
                            "rejected back inside the range.",
                        )
                    )  # fmt: skip
        else:
            notes.append(f"bar range {range_atr:.2f} ATR below {cfg.min_range_atr:g}")

        # ---- BOS / CHOCH (displacement closes through the latest swing) ---------------
        body = abs(c - o)
        displaced = body >= cfg.displacement_atr * atr and body_ratio >= cfg.displacement_body_ratio
        if displaced:
            if (
                finite(sh)
                and c > o
                and c > sh >= prev_close
                and t - 1 - sh_idx <= cfg.max_level_age_bars
            ):
                ext = (c - sh) / atr
                if ext <= cfg.max_extension_atr:
                    kind = "bos_up" if bias_before >= 0 else "choch_up"
                    setups.append(
                        self._break_setup(
                            ctx,
                            Direction.CALL,
                            kind,
                            bias_before,
                            sh,
                            ext,
                            body / atr,
                            body_ratio,
                            atr,
                            t - 1 - sh_idx,
                        )
                    )
                else:
                    notes.append(f"upside break already extended {ext:.2f} ATR")
            if (
                finite(sl)
                and c < o
                and c < sl <= prev_close
                and t - 1 - sl_idx <= cfg.max_level_age_bars
            ):
                ext = (sl - c) / atr
                if ext <= cfg.max_extension_atr:
                    kind = "bos_down" if bias_before <= 0 else "choch_down"
                    setups.append(
                        self._break_setup(
                            ctx,
                            Direction.PUT,
                            kind,
                            bias_before,
                            sl,
                            ext,
                            body / atr,
                            body_ratio,
                            atr,
                            t - 1 - sl_idx,
                        )
                    )
                else:
                    notes.append(f"downside break already extended {ext:.2f} ATR")

        if not setups:
            return self.no_setup(
                "; ".join(notes) or "no sweep or structure break on the last closed bar"
            )
        if len({s.direction for s in setups}) > 1:
            return self.no_setup("conflicting structure signals on the same bar")
        best = max(setups, key=lambda s: s.score)
        extra = [s.name for s in setups if s is not best]
        triggers = list(best.triggers) + ([f"also: {', '.join(extra)}"] if extra else [])
        return self.triggered(
            ctx, best.direction, best.name, triggers, best.features,
            (best.invalidation,), best.score, best.explanation,
        )  # fmt: skip

    def _break_setup(
        self, ctx: StrategyContext, direction: Direction, kind: str, bias_before: int,
        level: float, ext_atr: float, body_atr: float, body_ratio: float, atr: float, age: int,
    ) -> _Setup:  # fmt: skip
        cfg = self.cfg
        align, align_txt = self._htf_alignment(ctx, direction)
        with_structure = bias_before == direction.sign
        structure_factor = (
            1.0 if with_structure else (0.7 if bias_before == -direction.sign else 0.6)
        )
        sb = (
            ScoreBuilder()
            .add("displacement", ramp(body_atr, cfg.displacement_atr, 2.0), 1.5)
            .add("body_ratio", ramp(body_ratio, cfg.displacement_body_ratio, 0.95))
            .add("entry_proximity", 1 - ramp(ext_atr, 0.2, cfg.max_extension_atr))
            .add("structure_context", structure_factor, 1.2)
            .add("level_recency", 1 - age / cfg.max_level_age_bars, 0.5)
            .add("htf_alignment", align, 1.2)
        )
        label = "CHOCH" if kind.startswith("choch") else "BOS"
        side = "up" if direction is Direction.CALL else "down"
        return _Setup(
            direction, kind, sb.score,
            (
                f"closed {ext_atr:.2f} ATR beyond swing level {level:.5f} ({label} {side})",
                f"displacement body {body_atr:.2f} ATR, {body_ratio:.0%} of range",
                align_txt,
            ),
            {"level": level, "level_age_bars": age, "extension_atr": ext_atr, "body_atr": body_atr,
             "body_ratio": body_ratio, "structure_bias_before": bias_before, "atr_prev": atr,
             **sb.components},
            f"Close back through {level:.5f} invalidates the {label}.",
            f"{label}: displacement through the latest swing "
            f"{'with' if with_structure else 'against'} the prior structure.",
        )  # fmt: skip
