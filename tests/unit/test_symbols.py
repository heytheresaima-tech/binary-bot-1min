from __future__ import annotations

import pytest

from binary_bot.market.symbols import map_symbol, map_symbols
from fixtures.fake_mt5 import make_symbol


def test_exact_name_wins_over_variants() -> None:
    avail = [make_symbol("EURUSD.a"), make_symbol("EURUSD"), make_symbol("EURUSDm")]
    res = map_symbol("EURUSD", avail)
    assert (
        res.broker_symbol == "EURUSD" and res.kind == "exact" and not res.ambiguous and res.verified
    )


@pytest.mark.parametrize("suffix", [".a", "m", ".pro", "_i", "#", "+", ".raw", "micro"[:4], ".ecn"])
def test_common_broker_suffixes_are_detected(suffix: str) -> None:
    res = map_symbol(
        "EURUSD", [make_symbol("EURUSD" + suffix), make_symbol("GBPUSD" + suffix, base="GBP")]
    )
    assert res.broker_symbol == "EURUSD" + suffix
    assert res.kind == "variant" and not res.ambiguous and "suffix/prefix" in res.message


def test_prefix_variant_is_detected() -> None:
    assert map_symbol("EURUSD", [make_symbol("FX.EURUSD")]).broker_symbol == "FX.EURUSD"


def test_ambiguity_is_deterministic_flagged_and_lists_alternatives() -> None:
    avail = [
        make_symbol("EURUSD.b"),
        make_symbol("EURUSD.a", visible=False),
        make_symbol("EURUSDm"),
    ]
    res = map_symbol("EURUSD", avail)
    # ranking: confirmed currencies, tradeable, visible in Market Watch, shortest name, alphabetical
    assert res.ambiguous and res.broker_symbol == "EURUSDm"
    assert set(res.alternatives) == {"EURUSD.a", "EURUSD.b"}
    assert "ambiguous" in res.message
    assert map_symbol("EURUSD", list(reversed(avail))).broker_symbol == res.broker_symbol
    tie = map_symbol("EURUSD", [make_symbol("EURUSD.b"), make_symbol("EURUSD.a")])
    assert tie.broker_symbol == "EURUSD.a" and tie.ambiguous  # alphabetical tie-break
    hidden_loses = map_symbol(
        "EURUSD", [make_symbol("EURUSD.a", visible=False), make_symbol("EURUSD.bb")]
    )
    assert hidden_loses.broker_symbol == "EURUSD.bb"


def test_trade_disabled_symbols_rank_last() -> None:
    avail = [make_symbol("EURUSD.a", trade_mode=0), make_symbol("EURUSD.zz", trade_mode=4)]
    assert map_symbol("EURUSD", avail).broker_symbol == "EURUSD.zz"


def test_currency_mismatch_and_custom_symbols_are_rejected() -> None:
    assert not map_symbol("EURUSD", [make_symbol("EURUSDx", base="XAU")]).ok
    assert not map_symbol("EURUSD", [make_symbol("EURUSD.c", custom=True)]).ok
    unknown = make_symbol("EURUSD.u", base="", quote="")
    res = map_symbol("EURUSD", [unknown])
    assert res.ok and not res.verified and "not confirmed" in res.message


def test_unrelated_names_never_match() -> None:
    avail = [
        make_symbol("EURUSDOLLAR_FUTURE_2027"),
        make_symbol("NZDUSD", base="NZD"),
        make_symbol("XAUUSD", base="XAU"),
    ]
    res = map_symbol("EURUSD", avail)
    assert not res.ok and res.kind == "missing" and "Settings" in res.message


def test_override_is_authoritative_and_validated() -> None:
    avail = [make_symbol("EURUSD"), make_symbol("EURUSD.special")]
    assert map_symbol("EURUSD", avail, "EURUSD.special").broker_symbol == "EURUSD.special"
    assert map_symbol("EURUSD", avail, "eurusd.SPECIAL").kind == "override"
    gone = map_symbol("EURUSD", avail, "EURUSD.gone")
    assert not gone.ok and "does not exist" in gone.message
    wrong = map_symbol("EURUSD", [make_symbol("GBPUSD", base="GBP")], "GBPUSD")
    assert not wrong.ok and "not EUR/USD" in wrong.message


def test_map_symbols_handles_all_five_instruments() -> None:
    avail = [
        make_symbol("EURUSD.a"),
        make_symbol("GBPUSD.a", base="GBP"),
        make_symbol("USDJPY.a", base="USD", quote="JPY"),
        make_symbol("USDCHF.a", base="USD", quote="CHF"),
        make_symbol("AUDUSD.a", base="AUD"),
    ]
    out = map_symbols(
        ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD"], avail, {"USDJPY": "USDJPY.a"}
    )
    assert {k: v.broker_symbol for k, v in out.items()} == {
        "EURUSD": "EURUSD.a",
        "GBPUSD": "GBPUSD.a",
        "USDJPY": "USDJPY.a",
        "USDCHF": "USDCHF.a",
        "AUDUSD": "AUDUSD.a",
    }
    assert out["USDJPY"].kind == "override"
