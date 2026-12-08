"""Map logical instruments (EURUSD) to the symbol names a broker really uses (EURUSD.a, EURUSDm...).

Resolution is conservative and fully explained:
  * an explicit override from Settings always wins (and must exist at the broker);
  * otherwise an exact name beats any prefixed/suffixed variant;
  * a candidate is rejected when the broker's own base/quote currency fields contradict the logical
    pair, and custom symbols are never chosen;
  * if several variants remain, the choice is deterministic, flagged ``ambiguous`` and every
    alternative is listed so the user can pin one in Settings.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

_TRADE_MODE_DISABLED = 0


@dataclass(frozen=True, slots=True)
class RawSymbolInfo:
    """A broker's specification of one symbol, as the terminal reports it (plain data)."""

    name: str
    path: str
    description: str
    digits: int
    point: float
    base_currency: str
    quote_currency: str
    trade_mode: int
    visible: bool
    custom: bool = False


@dataclass(frozen=True, slots=True)
class SymbolResolution:
    logical: str
    broker_symbol: str | None
    kind: str  # override | exact | variant | missing
    verified: bool  # broker currency fields confirm the pair
    ambiguous: bool
    alternatives: tuple[str, ...]
    message: str

    @property
    def ok(self) -> bool:
        return self.broker_symbol is not None


def _pattern(logical: str) -> re.Pattern[str]:
    return re.compile(
        r"(?P<prefix>[A-Z0-9]{0,3}[._#\-]?)"
        + re.escape(logical)
        + r"(?P<suffix>[._#\-+]?[A-Z0-9]{0,6})"
    )


def _currency_verdict(info: RawSymbolInfo, logical: str) -> bool | None:
    """True = confirmed, False = contradicted, None = broker gave no currency information."""
    if not info.base_currency or not info.quote_currency:
        return None
    return info.base_currency == logical[:3] and info.quote_currency == logical[3:]


def map_symbol(
    logical: str, available: Iterable[RawSymbolInfo], override: str | None = None
) -> SymbolResolution:
    logical = logical.upper()
    infos = {s.name: s for s in available}
    if override:
        hit = infos.get(override) or next(
            (s for n, s in infos.items() if n.lower() == override.lower()), None
        )
        if hit is None:
            return SymbolResolution(
                logical, None, "missing", False, False, (),
                f"Configured symbol {override!r} for {logical} does not exist at this broker.",
            )  # fmt: skip
        verdict = _currency_verdict(hit, logical)
        if verdict is False:
            return SymbolResolution(
                logical, None, "missing", False, False, (),
                f"Configured symbol {hit.name!r} is {hit.base_currency}/{hit.quote_currency}, "
                f"not {logical[:3]}/{logical[3:]}.",
            )  # fmt: skip
        return SymbolResolution(
            logical, hit.name, "override", verdict is True, False, (),
            f"{logical} -> {hit.name} (configured in Settings)",
        )  # fmt: skip

    pattern = _pattern(logical)
    ranked: list[tuple[tuple[int, int, int, int, str], RawSymbolInfo, bool | None]] = []
    for name, info in infos.items():
        if info.custom:
            continue
        upper = name.upper()
        exact = upper == logical
        if not exact and not pattern.fullmatch(upper):
            continue
        verdict = _currency_verdict(info, logical)
        if verdict is False:
            continue
        key = (
            0 if exact else 1,
            0 if verdict is True else 1,
            0 if info.trade_mode != _TRADE_MODE_DISABLED else 1,
            0 if info.visible else 1,
            f"{len(name):03d}{name}",
        )
        ranked.append((key, info, verdict))

    if not ranked:
        return SymbolResolution(
            logical, None, "missing", False, False, (),
            f"No symbol matching {logical} found at this broker; set one manually in Settings.",
        )  # fmt: skip
    ranked.sort(key=lambda r: r[0])
    best_key, best, verdict = ranked[0]
    exact = best_key[0] == 0
    alternatives = tuple(r[1].name for r in ranked[1:])
    ambiguous = not exact and len(ranked) > 1
    message = f"{logical} -> {best.name}"
    if ambiguous:
        message += f" (ambiguous; alternatives: {', '.join(alternatives)} - pin one in Settings)"
    elif not exact:
        message += " (broker suffix/prefix detected)"
    if verdict is None:
        message += " [currency pair not confirmed by broker data]"
    return SymbolResolution(
        logical, best.name, "exact" if exact else "variant", verdict is True, ambiguous,
        alternatives, message,
    )  # fmt: skip


def map_symbols(
    logicals: Sequence[str],
    available: Sequence[RawSymbolInfo],
    overrides: Mapping[str, str] | None = None,
) -> dict[str, SymbolResolution]:
    overrides = overrides or {}
    return {s: map_symbol(s, available, overrides.get(s)) for s in logicals}
