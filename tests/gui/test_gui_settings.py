"""Settings page: the form validates with the real settings model, saves atomically, tracks changes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)
from pytestqt.qtbot import QtBot

from binary_bot.configuration.settings import (
    AppSettings,
    FeatureSettings,
    FilterSettings,
    SettingsStore,
    UiSettings,
    validate_settings_dict,
)
from binary_bot.core.enums import StrategyId
from binary_bot.gui.pages.settings import (
    _ALL_FIELDS,
    SAVED,
    SAVED_LIVE,
    SECTIONS,
    SettingsPage,
    get_path,
    set_path,
)

pytestmark = pytest.mark.gui


class FailingStore(SettingsStore):
    """TEST DOUBLE: a settings file that cannot be written (full disk, read-only folder)."""

    def save(self, settings: AppSettings) -> None:
        raise PermissionError("[Errno 13] Permission denied: 'config.json'")


def make_page(
    qtbot: QtBot,
    tmp_path: Path,
    current: AppSettings | None = None,
    *,
    store: SettingsStore | None = None,
    browse: object = None,
) -> tuple[SettingsPage, SettingsStore]:
    store = store or SettingsStore(tmp_path / "config.json")
    page = SettingsPage(store, current or AppSettings(), browse=browse)  # type: ignore[arg-type]
    qtbot.addWidget(page)
    page.resize(1000, 900)
    page.show()
    return page, store


def spin(page: SettingsPage, path: str) -> QSpinBox:
    editor = page.editor(path)
    assert isinstance(editor, QSpinBox)
    return editor


def dspin(page: SettingsPage, path: str) -> QDoubleSpinBox:
    editor = page.editor(path)
    assert isinstance(editor, QDoubleSpinBox)
    return editor


def check(page: SettingsPage, path: str) -> QCheckBox:
    editor = page.editor(path)
    assert isinstance(editor, QCheckBox)
    return editor


def combo(page: SettingsPage, path: str) -> QComboBox:
    editor = page.editor(path)
    assert isinstance(editor, QComboBox)
    return editor


def line(page: SettingsPage, path: str) -> QLineEdit:
    editor = page.editor(path)
    assert isinstance(editor, QLineEdit)
    return editor


def box(page: SettingsPage, symbol: str) -> QCheckBox:
    found = page.findChild(QCheckBox, f"instrument_{symbol}")
    assert found is not None
    return found


def override(page: SettingsPage, symbol: str) -> QLineEdit:
    found = page.findChild(QLineEdit, f"override_{symbol}")
    assert found is not None
    return found


def stored(store: SettingsStore) -> AppSettings:
    return store.load().settings


# ------------------------------------------------------------------------------ shows the settings


def test_the_form_shows_the_current_settings_and_starts_clean(qtbot: QtBot, tmp_path: Path) -> None:
    current = AppSettings(
        ui=UiSettings(theme="high_contrast", ui_scale_percent=130),
        filters=FilterSettings(min_quality_single=0.7, min_quality_multi=0.6),
    )
    current = current.model_copy(
        update={
            "market": current.market.model_copy(
                update={
                    "instruments": ["EURUSD", "USDJPY"],
                    "symbol_overrides": {"EURUSD": "EURUSD.a"},
                }
            )
        }
    )
    page, _ = make_page(qtbot, tmp_path, current)
    assert combo(page, "ui.theme").currentText() == "high_contrast"
    assert spin(page, "ui.ui_scale_percent").value() == 130
    assert dspin(page, "filters.min_quality_single").value() == pytest.approx(0.7)
    assert [
        s for s in ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD") if box(page, s).isChecked()
    ] == [
        "EURUSD",
        "USDJPY",
    ]
    assert override(page, "EURUSD").text() == "EURUSD.a" and override(page, "USDJPY").text() == ""
    assert (
        not page.is_dirty
        and not page.save_button.isEnabled()
        and not page.revert_button.isEnabled()
    )
    assert page.collect() == current.model_dump(mode="python")  # the form round-trips every value


def test_every_field_the_form_offers_maps_to_a_real_setting_and_can_hold_its_default(
    qtbot: QtBot, tmp_path: Path
) -> None:
    page, _ = make_page(qtbot, tmp_path)
    defaults = AppSettings().model_dump(mode="python")
    for spec in _ALL_FIELDS:
        value = get_path(defaults, spec.path)  # raises KeyError for a mistyped path
        if spec.kind in ("int", "float"):
            assert spec.minimum <= value <= spec.maximum, spec.path
        if spec.kind == "choice":
            assert value in spec.choices, spec.path
    assert len(_ALL_FIELDS) == len({s.path for s in _ALL_FIELDS})  # no field twice
    assert {s.title for s in SECTIONS} >= {
        "MetaTrader 5",
        "Strategies",
        "Signal rules",
        "Appearance",
    }
    assert not page.is_dirty


def test_the_form_never_offers_a_value_the_settings_model_would_refuse(
    qtbot: QtBot, tmp_path: Path
) -> None:
    """Each numeric field at its smallest and largest allowed value must still pass validation."""
    page, _ = make_page(qtbot, tmp_path)
    for spec in _ALL_FIELDS:
        editor = page.editor(spec.path)
        if not isinstance(editor, QSpinBox | QDoubleSpinBox):
            continue
        original = editor.value()
        for edge in (editor.minimum(), editor.maximum()):
            editor.setValue(edge)  # type: ignore[arg-type]
            settings, errors = validate_settings_dict(page.collect())
            assert settings is not None, f"{spec.path}={edge}: {errors}"
        editor.setValue(original)  # type: ignore[arg-type]
    assert not page.is_dirty


# --------------------------------------------------------------------------------- change tracking


def test_editing_marks_the_form_changed_and_undoing_the_edit_clears_it(
    qtbot: QtBot, tmp_path: Path
) -> None:
    page, _ = make_page(qtbot, tmp_path)
    scale = spin(page, "ui.ui_scale_percent")
    original = scale.value()
    scale.setValue(original + 20)
    assert page.is_dirty and page.save_button.isEnabled() and page.revert_button.isEnabled()
    scale.setValue(original)
    assert not page.is_dirty and not page.save_button.isEnabled()
    check(page, "terminal.auto_launch").toggle()
    assert page.is_dirty
    check(page, "terminal.auto_launch").toggle()
    box(page, "GBPUSD").toggle()
    assert page.is_dirty
    box(page, "GBPUSD").toggle()
    override(page, "AUDUSD").setText("AUDUSD.pro")
    assert page.is_dirty
    override(page, "AUDUSD").setText("")
    combo(page, "settlement.tie_rule").setCurrentText("loss")
    assert page.is_dirty
    combo(page, "settlement.tie_rule").setCurrentText("refund")
    line(page, "terminal.terminal_path").setText(r"C:\MT5\terminal64.exe")
    assert page.is_dirty
    line(page, "terminal.terminal_path").setText("")
    assert not page.is_dirty


# --------------------------------------------------------------------------------------- saving


def test_saving_writes_the_file_applies_what_it_can_and_asks_for_a_restart_for_the_rest(
    qtbot: QtBot, tmp_path: Path
) -> None:
    page, store = make_page(qtbot, tmp_path)
    assert not store.path.exists()
    received: list[AppSettings] = []
    page.settings_saved.connect(received.append)
    dspin(page, "filters.min_quality_single").setValue(0.7)
    check(page, "strategies.advanced_price_action.enabled").setChecked(False)
    with qtbot.waitSignal(page.settings_saved, timeout=20_000):
        page.save_button.click()
    assert (
        page.message.isVisible() and page.message.text() == SAVED
    )  # a restart-time setting changed
    assert page.message.property("tone") == "ok"
    on_disk = stored(store)
    assert on_disk.filters.min_quality_single == pytest.approx(0.7)
    assert on_disk.strategies.model_dump()["advanced_price_action"]["enabled"] is False
    assert received == [on_disk]
    assert not page.is_dirty and not page.save_button.isEnabled()
    assert not list(tmp_path.glob(".config-*.tmp"))  # the atomic write left no temp file behind


def test_a_theme_or_size_change_alone_needs_no_restart(qtbot: QtBot, tmp_path: Path) -> None:
    page, store = make_page(qtbot, tmp_path)
    combo(page, "ui.theme").setCurrentText("high_contrast")
    spin(page, "ui.ui_scale_percent").setValue(120)
    assert page.save()
    assert page.message.text() == SAVED_LIVE
    assert stored(store).ui.theme == "high_contrast" and stored(store).ui.ui_scale_percent == 120
    combo(page, "settlement.spread_mode").setCurrentText("fixed_points")  # also live-applicable
    assert page.save() and page.message.text() == SAVED_LIVE


def test_saving_keeps_the_settings_the_form_does_not_show(qtbot: QtBot, tmp_path: Path) -> None:
    current = AppSettings(features=FeatureSettings(ema_fast=7))
    page, store = make_page(qtbot, tmp_path, current)
    spin(page, "ui.ui_scale_percent").setValue(110)
    assert page.save()
    assert stored(store).features.ema_fast == 7  # an advanced value edited in the file survives


def test_a_refused_value_is_explained_and_nothing_is_written(qtbot: QtBot, tmp_path: Path) -> None:
    page, store = make_page(qtbot, tmp_path)
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD"):
        box(page, symbol).setChecked(False)
    assert page.save() is False
    assert page.message.isVisible() and page.message.property("tone") == "bad"
    assert page.message.text().startswith("Not saved - please fix:\n\u2022 market.instruments")
    assert "at least one instrument must be enabled" in page.message.text()
    assert not store.path.exists() and page.is_dirty  # nothing written, the edits are still there
    box(page, "EURUSD").setChecked(True)
    assert page.save() is True
    assert page.message.property("tone") == "ok"  # the banner changes colour with the outcome
    assert page.message.text() == SAVED
    assert stored(store).market.instruments == ["EURUSD"]


def test_an_invalid_broker_symbol_is_rejected_with_the_pair_named(
    qtbot: QtBot, tmp_path: Path
) -> None:
    page, store = make_page(qtbot, tmp_path)
    override(page, "USDJPY").setText("USD JPY!")
    assert page.save() is False
    assert "invalid broker symbol for USDJPY" in page.message.text() and not store.path.exists()
    override(page, "USDJPY").setText("  USDJPY.a  ")  # surrounding spaces are trimmed
    assert page.save()
    assert stored(store).market.symbol_overrides == {"USDJPY": "USDJPY.a"}


def test_an_unwritable_settings_file_is_reported_and_the_edits_are_kept(
    qtbot: QtBot, tmp_path: Path
) -> None:
    page, _ = make_page(qtbot, tmp_path, store=FailingStore(tmp_path / "config.json"))
    received: list[object] = []
    page.settings_saved.connect(received.append)
    spin(page, "ui.ui_scale_percent").setValue(150)
    assert page.save() is False
    assert page.message.text().startswith("Not saved - the settings file could not be written")
    assert "Permission denied" in page.message.text() and page.message.property("tone") == "bad"
    assert received == [] and page.is_dirty  # nothing is claimed as saved
    assert spin(page, "ui.ui_scale_percent").value() == 150


# ----------------------------------------------------------------------- discard, defaults, browse


def test_discard_returns_to_the_saved_values_and_hides_the_message(
    qtbot: QtBot, tmp_path: Path
) -> None:
    page, _ = make_page(qtbot, tmp_path)
    spin(page, "ui.ui_scale_percent").setValue(170)
    box(page, "AUDUSD").setChecked(False)
    for symbol in ("EURUSD", "GBPUSD", "USDJPY", "USDCHF"):
        box(page, symbol).setChecked(False)
    page.save()  # refused: shows an error
    assert page.message.isVisible()
    page.revert_button.click()
    assert spin(page, "ui.ui_scale_percent").value() == 100 and box(page, "AUDUSD").isChecked()
    assert not page.is_dirty and not page.message.isVisible()


def test_restore_defaults_fills_the_form_but_saves_nothing_until_asked(
    qtbot: QtBot, tmp_path: Path
) -> None:
    current = AppSettings(ui=UiSettings(theme="high_contrast", ui_scale_percent=160))
    store = SettingsStore(tmp_path / "config.json")
    store.save(current)
    page, _ = make_page(qtbot, tmp_path, current, store=store)
    page.defaults_button.click()
    assert (
        combo(page, "ui.theme").currentText() == "dark"
        and spin(page, "ui.ui_scale_percent").value() == 100
    )
    assert "Press Save to keep them" in page.message.text()
    assert (
        page.is_dirty and stored(store).ui.theme == "high_contrast"
    )  # the file is untouched so far
    assert page.save()
    assert stored(store) == AppSettings()
    assert json.loads(store.path.read_text(encoding="utf-8"))["ui"]["theme"] == "dark"


def test_browse_fills_the_terminal_path_and_cancelling_changes_nothing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    answers = iter([r'"C:\Program Files\MetaTrader 5\terminal64.exe"', ""])
    asked: list[QWidget] = []

    def browse(parent: QWidget) -> str:
        asked.append(parent)
        return next(answers)

    page, store = make_page(qtbot, tmp_path, browse=browse)
    buttons = [b for b in page.findChildren(QPushButton) if b.text() == "Browse..."]
    assert len(buttons) == 1
    buttons[0].click()
    path_edit = line(page, "terminal.terminal_path")
    assert path_edit.text() == r'"C:\Program Files\MetaTrader 5\terminal64.exe"' and page.is_dirty
    assert asked == [page]
    buttons[0].click()  # cancelled: the field keeps its text
    assert path_edit.text().startswith('"C:\\Program Files')
    assert page.save()
    assert (
        stored(store).terminal.terminal_path == r"C:\Program Files\MetaTrader 5\terminal64.exe"
    )  # quotes dropped


def test_changes_to_restart_only_settings_are_told_apart_from_live_ones(
    qtbot: QtBot, tmp_path: Path
) -> None:
    base = AppSettings()
    live_only = base.model_copy(
        update={"ui": base.ui.model_copy(update={"theme": "high_contrast"})}
    )
    assert SettingsPage._changed_restart_fields(base, live_only) is False
    assert SettingsPage._changed_restart_fields(base, base) is False
    fewer = base.model_copy(
        update={"market": base.market.model_copy(update={"instruments": ["EURUSD"]})}
    )
    assert SettingsPage._changed_restart_fields(base, fewer) is True
    feed = base.model_copy(update={"ui": base.ui.model_copy(update={"feed_max_rows": 400})})
    assert SettingsPage._changed_restart_fields(base, feed) is True


def test_path_helpers_read_and_write_nested_values() -> None:
    data = {"a": {"b": {"c": 1}}}
    assert get_path(data, "a.b.c") == 1
    set_path(data, "a.b.c", 5)
    set_path(data, "a.d", 7)
    assert data == {"a": {"b": {"c": 5}, "d": 7}}
    assert {f.path for f in _ALL_FIELDS if f.path.startswith("strategies.")} == {
        f"strategies.{sid.value}.enabled" for sid in StrategyId
    }  # every strategy module has its on/off switch


def test_the_browse_dialog_asks_for_terminal64_and_returns_the_chosen_file(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    asked: list[tuple[object, ...]] = []

    def fake_dialog(*args: object) -> tuple[str, str]:
        asked.append(args)
        return (r"D:\Brokers\MT5\terminal64.exe", "MetaTrader 5 terminal (terminal64.exe)")

    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(fake_dialog))
    chosen = SettingsPage._browse_dialog(parent)
    assert chosen == r"D:\Brokers\MT5\terminal64.exe"
    assert asked[0][0] is parent and "terminal64.exe" in str(asked[0][1])
    assert "terminal64.exe" in str(asked[0][3]) and "All files" in str(asked[0][3])
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *_a: ("", "")))
    assert SettingsPage._browse_dialog(parent) == ""  # cancelled
