"""Signal Quality Score - a transparent weighted mean of named components in [0, 1].

It is *not* a probability of winning and is never presented as one. Components that cannot be measured
(e.g. historical reliability when no out-of-sample evidence exists) are left out and the remaining
weights are renormalised, so a missing input can neither inflate nor deflate the score silently.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence

from binary_bot.configuration.settings import QualityWeights
from binary_bot.core.enums import Direction, Timeframe
from binary_bot.core.models import StrategyCandidate

ENGINE_VERSION = "1"

COMPONENT_ORDER = (
    "strategy_validation",
    "structural_alignment",
    "momentum_strength",
    "regime_compatibility",
    "volatility_suitability",
    "candle_quality",
    "independent_confirmation",
    "historical_reliability",
)


def quality_score(
    components: Mapping[str, float | None], weights: QualityWeights
) -> tuple[float, dict[str, float]]:
    """(score, effective weights actually used). Raises if no component is measurable."""
    weight_map = weights.model_dump()
    used: dict[str, float] = {}
    total = 0.0
    acc = 0.0
    for name in COMPONENT_ORDER:
        value = components.get(name)
        w = float(weight_map[name])
        if value is None or w <= 0.0:
            continue
        value = min(1.0, max(0.0, float(value)))
        used[name] = w
        total += w
        acc += w * value
    if total <= 0.0:
        raise ValueError("no quality component available")
    return acc / total, {k: v / total for k, v in used.items()}


def confirmation_component(n_agree: int, n_oppose: int) -> float:
    """0 for a lone strategy, 0.5 for two, 0.75 for three ...; halved when a validated opposing
    candidate exists (it was outscored, but the market is not unanimous)."""
    base = 1.0 - 0.5 ** max(0, n_agree - 1)
    return base * (0.5 if n_oppose > 0 else 1.0)


def signal_id(symbol: str, target_open_server: int, direction: Direction) -> str:
    """Deterministic: the same symbol, target candle and direction always give the same id."""
    raw = f"{symbol.upper()}|{target_open_server}|{direction.value}|{Timeframe.M1.label}|60|v{ENGINE_VERSION}"
    return "BB1M-" + hashlib.sha256(raw.encode()).hexdigest()[:20].upper()


def evidence_fingerprint(candidates: Sequence[StrategyCandidate]) -> str:
    """Hash of the exact evidence behind a signal (strategies, setups, rounded features)."""
    payload = [
        {
            "s": c.strategy_id.value,
            "setup": c.setup,
            "d": c.direction.value,
            "f": {k: round(v, 6) for k, v in sorted(c.supporting_features.items())},
        }
        for c in sorted(candidates, key=lambda c: c.strategy_id.value)
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]
