"""The application icon, drawn in code: no binary asset to ship or to keep in sync with the theme."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPixmap

ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
_CANDLES = (  # x centre, wick top, body top, body bottom, wick bottom (fractions of the icon), up?
    (0.27, 0.30, 0.42, 0.66, 0.78, True),
    (0.50, 0.20, 0.28, 0.50, 0.70, False),
    (0.73, 0.16, 0.24, 0.58, 0.66, True),
)
_UP, _DOWN = QColor("#2fd6a1"), QColor("#ff5d73")


def render_icon(size: int) -> QImage:
    """Three candlesticks on a dark rounded square, sharp from 16 to 256 pixels."""
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0.0, QColor("#1b2a4a"))
    gradient.setColorAt(1.0, QColor("#0b1220"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gradient)
    radius = size * 0.22
    painter.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
    body_width = size * 0.15
    wick_width = max(1.0, size * 0.035)
    for x, wick_top, body_top, body_bottom, wick_bottom, up in _CANDLES:
        painter.setBrush(_UP if up else _DOWN)
        centre = x * size
        painter.drawRect(
            QRectF(
                centre - wick_width / 2,
                wick_top * size,
                wick_width,
                (wick_bottom - wick_top) * size,
            )
        )
        painter.drawRoundedRect(
            QRectF(
                centre - body_width / 2,
                body_top * size,
                body_width,
                (body_bottom - body_top) * size,
            ),
            size * 0.02,
            size * 0.02,
        )
    painter.end()
    return image


def app_icon() -> QIcon:
    icon = QIcon()
    for size in ICON_SIZES:
        icon.addPixmap(QPixmap.fromImage(render_icon(size)))
    return icon
