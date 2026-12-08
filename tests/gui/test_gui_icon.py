"""The application icon is drawn in code; the build turns the same drawing into the executable's icon."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor

from binary_bot.gui.icon import ICON_SIZES, app_icon, render_icon

pytestmark = pytest.mark.gui

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "make_icon.py"


@pytest.mark.parametrize("size", ICON_SIZES)
def test_the_icon_is_drawn_at_every_requested_size(qapp: object, size: int) -> None:
    image = render_icon(size)
    assert (image.width(), image.height()) == (size, size)
    assert (
        QColor.fromRgba(image.pixel(0, 0)).alpha() == 0
    )  # the corner is outside the rounded square
    assert (
        QColor.fromRgba(image.pixel(size // 2, size // 2)).alpha() == 255
    )  # the middle is painted


def test_the_icon_shows_a_rising_and_a_falling_candle(qapp: object) -> None:
    image = render_icon(256)
    colours = {QColor.fromRgba(image.pixel(x, y)).name() for x in range(256) for y in range(256)}
    assert "#2fd6a1" in colours  # a rising candle
    assert "#ff5d73" in colours  # a falling candle


def test_the_application_icon_offers_every_size(qapp: object) -> None:
    icon = app_icon()
    assert not icon.isNull()
    sizes = {(s.width(), s.height()) for s in icon.availableSizes()}
    assert {(s, s) for s in ICON_SIZES} <= sizes
    assert icon.pixmap(QSize(32, 32)).width() > 0


def test_the_build_script_writes_a_valid_windows_icon_file(qapp: object, tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("make_icon", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    target = tmp_path / "nested" / "binary_bot.ico"
    assert module.main(["make_icon", str(target)]) == 0
    data = target.read_bytes()
    assert data[:4] == bytes([0, 0, 1, 0])  # the ICO signature
    assert int.from_bytes(data[4:6], "little") == 1  # one image
    assert data[6] == 0 and data[7] == 0  # 0 means 256 pixels wide and high
    assert len(data) > 10_000  # a real image, not just a header
