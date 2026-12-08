from __future__ import annotations

import json
from pathlib import Path

import pytest

from binary_bot.configuration.defaults import SUPPORTED_INSTRUMENTS
from binary_bot.configuration.settings import (
    AppSettings,
    FeatureSettings,
    MarketSettings,
    SettingsStore,
    TerminalSettings,
    resolve_data_dir,
    validate_settings_dict,
)


def test_defaults_are_valid_and_cover_five_instruments() -> None:
    settings = AppSettings()
    assert tuple(settings.market.instruments) == SUPPORTED_INSTRUMENTS
    assert settings.terminal.close_terminal_on_exit is False
    assert settings.filters.require_verified_clock is True


def test_unknown_keys_are_rejected() -> None:
    settings, errors = validate_settings_dict({"terminal": {"terminl_path": "x"}})
    assert settings is None
    assert any("terminl_path" in e for e in errors)


@pytest.mark.parametrize(
    ("payload", "needle"),
    [
        ({"market": {"instruments": []}}, "at least one"),
        ({"market": {"instruments": ["EURUSD", "EURUSD"]}}, "unique"),
        ({"market": {"instruments": ["BTCUSD"]}}, "unsupported"),
        ({"market": {"history_bars": 10}}, "history_bars"),
        ({"market": {"symbol_overrides": {"EURUSD": "bad symbol!"}}}, "invalid broker symbol"),
        ({"market": {"symbol_overrides": {"XAUUSD": "XAUUSD"}}}, "unsupported instrument"),
        (
            {"terminal": {"reconnect_initial_seconds": 30, "reconnect_max_seconds": 5}},
            "reconnect_max",
        ),
        ({"features": {"ema_fast": 30, "ema_mid": 21}}, "fast < mid < slow"),
        ({"regime": {"weak_adx": 30, "strong_adx": 25}}, "weak_adx"),
        ({"filters": {"max_publication_latency_ms": 1}}, "max_publication_latency_ms"),
        ({"market": {"history_bars": 700}, "filters": {"min_history_bars": 900}}, "history_bars"),
    ],
)
def test_invalid_settings_are_rejected_with_readable_errors(payload: dict, needle: str) -> None:
    settings, errors = validate_settings_dict(payload)
    assert settings is None
    assert any(needle in e for e in errors), errors


def test_instrument_normalisation_and_overrides() -> None:
    market = MarketSettings(
        instruments=[" eurusd ", "GBPUSD"], symbol_overrides={"eurusd": "EURUSD.a"}
    )
    assert market.instruments == ["EURUSD", "GBPUSD"]
    assert market.symbol_overrides == {"EURUSD": "EURUSD.a"}


def test_terminal_path_blank_becomes_none() -> None:
    assert TerminalSettings(terminal_path='  "  ').terminal_path is None
    assert (
        TerminalSettings(terminal_path=' "C:\\MT5\\terminal64.exe" ').terminal_path
        == "C:\\MT5\\terminal64.exe"
    )


def test_feature_warmup_is_derived_from_periods() -> None:
    assert FeatureSettings().warmup_bars == 214  # atr_pct_min_periods (200) + atr_period (14)
    assert FeatureSettings(ema_slow=100, ema_mid=50).warmup_bars == 300  # 3 x slow EMA


def test_store_roundtrip_and_atomic_write(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "cfg" / "config.json")
    assert store.load().settings == AppSettings()
    custom = AppSettings(market=MarketSettings(instruments=["EURUSD"], history_bars=3000))
    store.save(custom)
    loaded = store.load()
    assert loaded.settings == custom
    assert not loaded.warnings
    assert [p.name for p in (tmp_path / "cfg").iterdir()] == ["config.json"]  # no temp files left


def test_corrupt_file_is_preserved_and_defaults_loaded(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    result = SettingsStore(path).load()
    assert result.recovered_from_corruption
    assert result.settings == AppSettings()
    backups = list(tmp_path.glob("config.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{not json"


def test_semantically_invalid_file_is_recovered(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"market": {"instruments": ["NOPE"]}}), encoding="utf-8")
    result = SettingsStore(path).load()
    assert result.recovered_from_corruption
    assert "settings invalid" in result.warnings[0]


def test_data_dir_resolution_prefers_override_then_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BINARY_BOT_DATA_DIR", str(tmp_path / "env"))
    assert resolve_data_dir() == tmp_path / "env"
    assert resolve_data_dir(tmp_path / "explicit") == tmp_path / "explicit"
    monkeypatch.delenv("BINARY_BOT_DATA_DIR")
    assert resolve_data_dir().name == "BinaryBot1Min"


# ------------------------------------------------------------------- read-only loading (diagnostics)


def test_load_readonly_returns_the_saved_settings_and_touches_nothing(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    saved = AppSettings(terminal=TerminalSettings(auto_launch=False))
    SettingsStore(path).save(saved)
    before = path.read_bytes()
    result = SettingsStore(path).load_readonly()
    assert (
        result.settings == saved and result.warnings == [] and not result.recovered_from_corruption
    )
    assert path.read_bytes() == before and sorted(p.name for p in tmp_path.iterdir()) == [
        "config.json"
    ]


def test_load_readonly_of_a_missing_file_gives_defaults_and_creates_nothing(tmp_path: Path) -> None:
    folder = tmp_path / "never-created"
    result = SettingsStore(folder / "config.json").load_readonly()
    assert result.settings == AppSettings() and not folder.exists()
    assert (
        result.warnings == [] and not result.recovered_from_corruption
    )  # nothing to complain about


def test_load_readonly_of_a_corrupt_file_does_not_rename_it(tmp_path: Path) -> None:
    """`load()` preserves a damaged file under another name; a diagnostic must never touch user data."""
    path = tmp_path / "config.json"
    path.write_text("{ this is not json", encoding="utf-8")
    result = SettingsStore(path).load_readonly()
    assert result.settings == AppSettings() and result.recovered_from_corruption
    assert "untouched" in result.warnings[0]
    assert path.read_text(encoding="utf-8") == "{ this is not json"
    assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


def test_load_readonly_of_invalid_settings_names_the_problem_and_leaves_the_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"market": {"history_bars": 5}}), encoding="utf-8")
    result = SettingsStore(path).load_readonly()
    assert result.settings == AppSettings() and "history_bars" in result.warnings[0]
    assert "untouched" in result.warnings[0] and [p.name for p in tmp_path.iterdir()] == [
        "config.json"
    ]
