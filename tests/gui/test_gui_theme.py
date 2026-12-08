"""Theme: palettes are readable (measured, not assumed), the style sheet is valid and follows the scale."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest
from PySide6.QtCore import QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QFontDatabase, QImage
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from pytestqt.qtbot import QtBot

from binary_bot.core.enums import Direction
from binary_bot.gui import formatting as fmt
from binary_bot.gui.styles import theme
from binary_bot.gui.styles.theme import (
    DARK,
    HIGH_CONTRAST,
    PALETTES,
    TONES,
    Palette,
    apply_appearance,
    build_stylesheet,
    icon_paths,
    palette_for,
    repolish,
    set_tone,
    tone_color,
)

pytestmark = pytest.mark.gui

WCAG_AA_TEXT = 4.5


def _linear(channel: int) -> float:
    c = channel / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast(a: str, b: str) -> float:
    """WCAG 2.x contrast ratio between two ``#rrggbb`` colours."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("palette", [DARK, HIGH_CONTRAST], ids=lambda p: p.name)
def test_text_is_readable_on_every_surface_it_is_drawn_on(palette: Palette) -> None:
    surfaces = {"bg": palette.bg, "surface": palette.surface, "surface_alt": palette.surface_alt}
    for fg_name in ("text", "muted", "accent", *TONES):
        for bg_name, bg in surfaces.items():
            ratio = contrast(tone_color(palette, fg_name), bg)
            assert ratio >= WCAG_AA_TEXT, (
                f"{palette.name}: {fg_name} on {bg_name} is only {ratio:.2f}:1"
            )


@pytest.mark.parametrize("palette", [DARK, HIGH_CONTRAST], ids=lambda p: p.name)
def test_white_text_on_filled_controls_and_selections_is_readable(palette: Palette) -> None:
    assert (
        contrast("#ffffff", palette.accent_fill) >= WCAG_AA_TEXT
    )  # primary button, text selection
    assert (
        contrast(palette.text, palette.selection) >= WCAG_AA_TEXT
    )  # the selected row / checked nav item
    assert (
        contrast(palette.accent_fill, palette.surface) >= 3.0
    )  # a filled control stands out from its card


def test_high_contrast_is_at_least_as_readable_as_dark_everywhere_that_matters() -> None:
    for name in ("text", "muted", "call", "put"):
        assert contrast(tone_color(HIGH_CONTRAST, name), HIGH_CONTRAST.surface) >= contrast(
            tone_color(DARK, name), DARK.surface
        ), name
    assert (
        contrast(HIGH_CONTRAST.text, HIGH_CONTRAST.bg) >= 15
    )  # near-maximum contrast for body text


def test_call_and_put_never_depend_on_colour_alone() -> None:
    assert DARK.call != DARK.put and HIGH_CONTRAST.call != HIGH_CONTRAST.put

    assert fmt.direction_text(Direction.CALL) != fmt.direction_text(
        Direction.PUT
    )  # words, not just hues


def test_palettes_are_complete_and_looked_up_safely() -> None:
    assert set(PALETTES) == {"dark", "high_contrast"}
    assert palette_for("dark") is DARK and palette_for("high_contrast") is HIGH_CONTRAST
    assert palette_for("solarized") is DARK  # an unknown name in a hand-edited file falls back
    for palette in (DARK, HIGH_CONTRAST):
        for tone in TONES:
            assert re.fullmatch(r"#[0-9a-f]{6}", tone_color(palette, tone)), (palette.name, tone)
    assert tone_color(DARK, "no_such_tone") == DARK.neutral


# ---------------------------------------------------------------------------------- style sheet


class _QtMessages:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def __call__(self, kind: QtMsgType, _context: object, message: str) -> None:
        if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            self.warnings.append(message)


def _style_warnings(app: QApplication, sheet: str) -> list[str]:
    """Qt parses a style sheet lazily, so apply it, then build, polish and paint typical widgets."""
    messages = _QtMessages()
    previous = qInstallMessageHandler(messages)
    holder = QWidget()
    try:
        app.setStyleSheet(sheet)
        layout = QVBoxLayout(holder)
        widgets: list[QWidget] = []
        for role, tone in (("pill", "ok"), ("chip", "call"), ("value", "bad"), ("banner", "")):
            text = QLabel(role)
            text.setProperty("role", role)
            text.setProperty("tone", tone)
            widgets.append(text)
        primary = QPushButton("Save")
        primary.setProperty("role", "primary")
        nav = QPushButton("Dashboard")
        nav.setProperty("role", "nav")
        nav.setCheckable(True)
        nav.setChecked(True)
        box = QCheckBox("x")
        box.setChecked(True)
        combo = QComboBox()
        combo.addItems(["a", "b"])
        table = QTableWidget(2, 2)
        table.setHorizontalHeaderLabels(["a", "b"])
        tabs = QTabWidget()
        tabs.addTab(QLabel("t"), "tab")
        widgets += [
            primary, nav, box, combo, QSpinBox(), QDoubleSpinBox(), QLineEdit("e"), table, tabs,
            QProgressBar(), QListWidget(), QScrollArea(),
        ]  # fmt: skip
        for widget in widgets:
            layout.addWidget(widget)
        holder.resize(500, 700)
        holder.show()
        for widget in (holder, *widgets):
            widget.ensurePolished()
        holder.grab()  # paint once so every sub-control rule is evaluated
    finally:
        holder.close()
        holder.deleteLater()
        qInstallMessageHandler(previous)
        app.setStyleSheet("")
    return [m for m in messages.warnings if "propagateSizeHints" not in m]


def test_the_style_sheet_parses_and_styles_every_widget_type_without_qt_warnings(
    qapp: QApplication,
) -> None:
    for palette in (DARK, HIGH_CONTRAST):
        for scale in (1.0, 1.6):
            assert _style_warnings(qapp, build_stylesheet(palette, scale)) == [], (
                palette.name,
                scale,
            )


def test_the_warning_detector_itself_catches_a_broken_style_sheet(qapp: QApplication) -> None:
    assert any("Unknown property" in m for m in _style_warnings(qapp, "QLabel { colr: red }"))
    assert any(
        "Could not parse" in m for m in _style_warnings(qapp, 'QLabel[role="pill"] { color: ')
    )


def test_the_style_sheet_has_a_rule_for_every_tone_of_every_semantic_widget() -> None:
    sheet = build_stylesheet(DARK)
    for tone in TONES:
        for role in ("pill", "value", "chip"):
            assert f'QLabel[role="{role}"][tone="{tone}"]' in sheet, (role, tone)
        assert f'QFrame[role="card"][tone="{tone}"]' in sheet
    assert "{p." not in sheet and "{{" not in sheet  # every placeholder was substituted
    assert DARK.bg in sheet and DARK.accent_fill in sheet and HIGH_CONTRAST.bg not in sheet
    assert HIGH_CONTRAST.bg in build_stylesheet(HIGH_CONTRAST)


def test_font_sizes_follow_the_interface_scale() -> None:
    def title_size(scale: float) -> float:
        match = re.search(
            r'QLabel\[role="title"\] \{ font-size: ([\d.]+)pt', build_stylesheet(DARK, scale)
        )
        assert match is not None
        return float(match.group(1))

    assert title_size(1.0) == pytest.approx(15.0)
    assert title_size(1.5) == pytest.approx(22.5)
    assert title_size(0.8) == pytest.approx(12.0)


def test_glyph_icons_are_real_images_cached_per_theme_and_recreated_when_lost() -> None:
    paths = icon_paths(DARK)
    assert set(paths) == {"check", "up", "down"}
    for path in paths.values():
        image = QImage(path)
        assert not image.isNull() and image.width() == 16 and image.height() == 16
    assert icon_paths(DARK) is icon_paths(DARK)  # cached
    assert paths["up"] != icon_paths(HIGH_CONTRAST)["up"]  # one set per theme
    Path(paths["check"]).unlink()
    refreshed = icon_paths(DARK)
    assert Path(
        refreshed["check"]
    ).exists()  # drawn again instead of leaving a dead url() in the sheet
    for url in re.findall(r'url\("([^"]+)"\)', build_stylesheet(DARK)):
        assert Path(url).exists(), url


def test_the_glyph_files_live_in_a_folder_of_this_process_that_is_removed_at_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Audit finding F13: nothing is left behind in the user's temp folder."""
    import atexit
    import tempfile

    registered: list[object] = []
    monkeypatch.setattr(atexit, "register", lambda fn, *a, **k: registered.append(fn))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(theme, "_ICON_ROOT", None)
    monkeypatch.setattr(theme, "_ICON_CACHE", {})
    paths = icon_paths(DARK)
    (root,) = tmp_path.iterdir()
    assert root.name.startswith("binary-bot-1min-icons-") and root.is_dir()
    assert {Path(v).parent.parent for v in paths.values()} == {root}  # <root>/<theme>/<glyph>.png
    assert all(Path(v).exists() for v in paths.values())
    icon_paths(HIGH_CONTRAST)
    assert len(list(tmp_path.iterdir())) == 1  # one folder for the whole process, not one per theme
    assert registered == [theme.remove_icons]  # the clean-up was scheduled, once
    theme.remove_icons()
    assert list(tmp_path.iterdir()) == [] and theme._ICON_CACHE == {}  # nothing is left behind
    theme.remove_icons()  # calling it again is harmless
    again = icon_paths(DARK)  # and a later style change simply draws the glyphs anew
    assert all(Path(v).exists() for v in again.values()) and len(list(tmp_path.iterdir())) == 1
    theme.remove_icons()
    assert registered == [theme.remove_icons] * 2


def test_a_glyph_that_cannot_be_saved_is_left_out_of_the_style_sheet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Unsavable:
        """TEST DOUBLE: an image that cannot be written (read-only or full temp folder)."""

        def save(self, _path: str) -> bool:
            return False

    monkeypatch.setattr(theme, "_ICON_CACHE", {})
    monkeypatch.setattr(theme, "_draw_icon", lambda *_a, **_k: Unsavable())
    palette = dataclasses.replace(DARK, name="no_icons")
    assert icon_paths(palette) == {}
    sheet = build_stylesheet(palette)
    assert (
        "image: url(" not in sheet and "QCheckBox::indicator:checked" in sheet
    )  # degrades, not breaks


# ------------------------------------------------------------------------------ applying it live


def test_apply_appearance_sets_the_sheet_the_palette_and_a_scaled_font(qapp: QApplication) -> None:
    base = apply_appearance(qapp, "dark", 100)
    assert base is DARK and DARK.bg in qapp.styleSheet()
    size_100 = qapp.font().pointSizeF()
    assert size_100 == pytest.approx(theme.BASE_POINT_SIZE)
    palette = apply_appearance(qapp, "high_contrast", 150)
    assert palette is HIGH_CONTRAST and HIGH_CONTRAST.bg in qapp.styleSheet()
    assert qapp.font().pointSizeF() == pytest.approx(size_100 * 1.5)
    apply_appearance(
        qapp, "dark", 10
    )  # an absurd value in a hand-edited file is clamped, not applied
    assert qapp.font().pointSizeF() == pytest.approx(size_100 * 0.5)
    apply_appearance(qapp, "dark", 100)
    assert qapp.font().pointSizeF() == pytest.approx(size_100)


def test_changing_a_tone_repolishes_only_when_it_really_changes(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    label = QLabel("x")
    qtbot.addWidget(label)
    label.setProperty("role", "pill")
    set_tone(label, "ok")
    assert label.property("tone") == "ok"
    calls: list[QWidget] = []
    monkeypatch.setattr(theme, "repolish", calls.append)
    set_tone(label, "ok")  # unchanged: no repolish
    assert calls == []
    set_tone(label, "bad")
    assert calls == [label] and label.property("tone") == "bad"
    monkeypatch.undo()
    repolish(label)  # the real thing must not raise


def test_the_first_installed_preferred_font_family_is_used(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Segoe UI on Windows; on a machine without any preferred family Qt's default is kept."""
    original = qapp.font()
    try:
        monkeypatch.setattr(QFontDatabase, "families", staticmethod(lambda *_a: ["Arial", "Inter"]))
        apply_appearance(qapp, "dark", 100)
        assert qapp.font().family() == "Inter"  # earlier in the preference list than Arial
        monkeypatch.setattr(
            QFontDatabase, "families", staticmethod(lambda *_a: ["Segoe UI", "Inter"])
        )
        apply_appearance(qapp, "dark", 100)
        assert qapp.font().family() == "Segoe UI"
        monkeypatch.setattr(
            QFontDatabase, "families", staticmethod(lambda *_a: ["Only Something Else"])
        )
        qapp.setFont(original)
        apply_appearance(qapp, "dark", 100)
        assert qapp.font().family() == original.family()
    finally:
        monkeypatch.undo()
        qapp.setFont(original)
