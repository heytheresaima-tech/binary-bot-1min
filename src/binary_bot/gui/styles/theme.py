"""Dark premium theme (and a high-contrast variant) built as one Qt style sheet.

Widgets pick their look from two dynamic properties: ``role`` (what it is: card, pill, nav, ...) and
``tone`` (semantic colour). Changing a tone at runtime needs :func:`repolish`.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget


@dataclass(frozen=True, slots=True)
class Palette:
    name: str
    bg: str
    surface: str
    surface_alt: str
    border: str
    text: str
    muted: str
    accent: str
    accent_fill: str  # background of filled controls: white text on it meets WCAG AA (4.5:1)
    call: str
    put: str
    ok: str
    warn: str
    bad: str
    info: str
    neutral: str
    selection: str


DARK = Palette(
    name="dark",
    bg="#0a0e16",
    surface="#111827",
    surface_alt="#172033",
    border="#25314a",
    text="#e7ebf3",
    muted="#8793ab",
    accent="#5b8cff",
    accent_fill="#3566e8",
    call="#22c58b",
    put="#f2556b",
    ok="#22c58b",
    warn="#f5b23c",
    bad="#f2556b",
    info="#5b8cff",
    neutral="#8793ab",
    selection="#22345d",
)

HIGH_CONTRAST = Palette(
    name="high_contrast",
    bg="#000000",
    surface="#0b0b0b",
    surface_alt="#161616",
    border="#9a9a9a",
    text="#ffffff",
    muted="#cfcfcf",
    accent="#4da3ff",
    accent_fill="#1565d8",
    call="#37ff9b",
    put="#ff6b81",
    ok="#37ff9b",
    warn="#ffd23f",
    bad="#ff6b81",
    info="#4da3ff",
    neutral="#cfcfcf",
    selection="#1f3f7a",
)

PALETTES: dict[str, Palette] = {"dark": DARK, "high_contrast": HIGH_CONTRAST}
TONES: tuple[str, ...] = ("ok", "warn", "bad", "info", "neutral", "call", "put")
FONT_FAMILIES: tuple[str, ...] = ("Segoe UI", "Inter", "Roboto", "Helvetica Neue", "Arial")


_ICON_CACHE: dict[str, dict[str, str]] = {}
_ICON_ROOT: Path | None = None


def _draw_icon(kind: str, color: str, size: int = 16) -> QImage:
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color))
    pen.setWidthF(size / 8.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    k = size / 16.0
    if kind == "check":
        painter.drawPolyline(
            [QPointF(3.5 * k, 8.5 * k), QPointF(6.7 * k, 11.7 * k), QPointF(12.5 * k, 4.8 * k)]
        )
    elif kind == "up":
        painter.drawPolyline(
            [QPointF(4 * k, 10 * k), QPointF(8 * k, 6 * k), QPointF(12 * k, 10 * k)]
        )
    else:  # "down"
        painter.drawPolyline(
            [QPointF(4 * k, 6 * k), QPointF(8 * k, 10 * k), QPointF(12 * k, 6 * k)]
        )
    painter.end()
    return image


def _icon_root() -> Path:
    """A temporary folder of this process alone, removed again when the process exits (audit finding F13)."""
    global _ICON_ROOT
    if _ICON_ROOT is None:
        _ICON_ROOT = Path(tempfile.mkdtemp(prefix="binary-bot-1min-icons-"))
        atexit.register(remove_icons)
    return _ICON_ROOT


def remove_icons() -> None:
    """Delete the generated glyph files (runs at exit; harmless to call again, they are drawn anew on demand)."""
    global _ICON_ROOT
    root, _ICON_ROOT = _ICON_ROOT, None
    _ICON_CACHE.clear()
    if root is not None:
        shutil.rmtree(root, ignore_errors=True)


def icon_paths(p: Palette) -> dict[str, str]:
    """PNG glyphs (check mark, spin and drop-down arrows) drawn once per theme into a temp folder.

    Qt style sheets can only show glyphs through image files; drawing them here keeps the program
    free of bundled assets and of any optional image-format plugin. The folder belongs to this process
    and is deleted when it exits, so nothing is left behind in the user's temp folder.
    """
    cached = _ICON_CACHE.get(p.name)
    if cached is not None and all(Path(v).exists() for v in cached.values()):
        return cached
    folder = _icon_root() / p.name
    folder.mkdir(parents=True, exist_ok=True)
    paths: dict[str, str] = {}
    for kind, color in (("check", "#ffffff"), ("up", p.text), ("down", p.text)):
        target = folder / f"{kind}.png"
        if not _draw_icon(kind, color).save(str(target)):
            continue  # the style sheet then simply omits the glyph
        paths[kind] = target.as_posix()
    _ICON_CACHE[p.name] = paths
    return paths


def palette_for(theme: str) -> Palette:
    return PALETTES.get(theme, DARK)


def tone_color(palette: Palette, tone: str) -> str:
    return str(getattr(palette, tone, palette.neutral))


def _alpha(hex_color: str, alpha: float) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def repolish(widget: QWidget) -> None:
    """Re-apply the style sheet after a dynamic property changed."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_tone(widget: QWidget, tone: str) -> None:
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        repolish(widget)


def build_stylesheet(p: Palette, scale: float = 1.0) -> str:
    def fs(points: float) -> str:
        return f"{points * scale:.1f}pt"

    icons = icon_paths(p)

    def image(kind: str) -> str:
        return f'image: url("{icons[kind]}");' if kind in icons else ""

    pill_rules = "\n".join(
        f"""
QLabel[role="pill"][tone="{t}"] {{
    color: {tone_color(p, t)};
    background: {_alpha(tone_color(p, t), 0.14)};
    border: 1px solid {_alpha(tone_color(p, t), 0.55)};
}}
QLabel[role="value"][tone="{t}"] {{ color: {tone_color(p, t)}; }}
QLabel[role="chip"][tone="{t}"] {{
    color: {tone_color(p, t)};
    background: {_alpha(tone_color(p, t), 0.12)};
    border: 1px solid {_alpha(tone_color(p, t), 0.6)};
}}
QFrame[role="card"][tone="{t}"] {{ border: 1px solid {_alpha(tone_color(p, t), 0.65)}; }}"""
        for t in TONES
    )
    return f"""
* {{ color: {p.text}; outline: none; }}
QWidget {{ background: transparent; }}
QMainWindow, QDialog, QWidget#root {{ background: {p.bg}; }}
QToolTip {{
    color: {p.text}; background: {p.surface_alt}; border: 1px solid {p.border}; padding: 4px 6px;
}}

QFrame[role="card"] {{
    background: {p.surface}; border: 1px solid {p.border}; border-radius: 12px;
}}
QFrame[role="card"][flat="true"] {{ background: {p.surface_alt}; }}
QFrame[role="card"][selected="true"] {{ border: 1px solid {p.accent}; background: {p.selection}; }}
QFrame#header {{ background: {p.surface}; border-bottom: 1px solid {p.border}; }}
QFrame#sidebar {{ background: {p.surface}; border-right: 1px solid {p.border}; }}
QFrame#footer {{ background: {p.surface}; border-top: 1px solid {p.border}; }}

QLabel {{ background: transparent; }}
QLabel[role="title"] {{ font-size: {fs(15)}; font-weight: 600; }}
QLabel[role="h2"] {{ font-size: {fs(11.5)}; font-weight: 600; }}
QLabel[role="symbol"] {{ font-size: {fs(15)}; font-weight: 700; letter-spacing: 1px; }}
QLabel[role="price"] {{ font-size: {fs(11.5)}; font-weight: 600; }}
QLabel[role="muted"] {{ color: {p.muted}; }}
QLabel[role="small"] {{ color: {p.muted}; font-size: {fs(8.5)}; }}
QLabel[role="mono"] {{ font-family: Consolas, "Cascadia Mono", monospace; }}
QLabel[role="banner"] {{
    color: {p.warn}; background: {_alpha(p.warn, 0.10)}; border: 1px solid {_alpha(p.warn, 0.45)};
    border-radius: 8px; padding: 6px 10px;
}}
QLabel[role="pill"] {{
    border-radius: 10px; padding: 2px 10px; font-size: {fs(8.5)}; font-weight: 600;
    color: {p.neutral}; background: {_alpha(p.neutral, 0.14)}; border: 1px solid {_alpha(p.neutral, 0.5)};
}}
QLabel[role="chip"] {{
    border-radius: 10px; padding: 8px 14px; font-size: {fs(14)}; font-weight: 700; letter-spacing: 1px;
    color: {p.neutral}; background: {_alpha(p.neutral, 0.10)}; border: 1px solid {_alpha(p.neutral, 0.45)};
}}
QLabel[role="value"] {{ font-size: {fs(13)}; font-weight: 600; }}
{pill_rules}

QPushButton {{
    background: {p.surface_alt}; border: 1px solid {p.border}; border-radius: 8px; padding: 6px 14px;
}}
QPushButton:hover {{ border-color: {p.accent}; }}
QPushButton:pressed {{ background: {p.selection}; }}
QPushButton:disabled {{ color: {p.muted}; border-color: {p.border}; background: {p.surface}; }}
QPushButton:focus {{ border-color: {p.accent}; }}
QPushButton[role="primary"] {{
    background: {p.accent_fill}; border-color: {p.accent_fill}; color: #ffffff; font-weight: 600;
}}
QPushButton[role="primary"]:disabled {{ background: {p.selection}; color: {p.muted}; }}
QPushButton[role="danger"] {{ border-color: {_alpha(p.bad, 0.7)}; color: {p.bad}; }}
QPushButton[role="nav"] {{
    text-align: left; padding: 10px 16px; border: none; border-radius: 8px;
    background: transparent; color: {p.muted}; font-size: {fs(10.5)};
}}
QPushButton[role="nav"]:hover {{ background: {p.surface_alt}; color: {p.text}; }}
QPushButton[role="nav"]:checked {{ background: {p.selection}; color: {p.text}; font-weight: 600; }}
QPushButton[role="link"] {{
    border: none; background: transparent; color: {p.accent}; padding: 2px 4px; text-align: left;
}}
QPushButton[role="link"]:hover {{ text-decoration: underline; }}
QPushButton[role="segment"] {{
    border-radius: 8px; padding: 6px 12px; background: {p.surface}; color: {p.muted};
}}
QPushButton[role="segment"]:checked {{
    background: {p.selection}; color: {p.text}; border-color: {p.accent}; font-weight: 600;
}}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QPlainTextEdit, QTextBrowser, QTextEdit {{
    background: {p.surface_alt}; border: 1px solid {p.border}; border-radius: 8px; padding: 5px 8px;
    selection-background-color: {p.accent_fill}; selection-color: #ffffff;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus {{
    border-color: {p.accent};
}}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color: {p.muted}; }}
QLineEdit[invalid="true"] {{ border-color: {p.bad}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox::down-arrow {{ {image("down")} width: 12px; height: 12px; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 24px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border; subcontrol-position: top right; width: 22px; border: none;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; border: none;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ {image("up")} width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ {image("down")} width: 10px; height: 10px; }}
QComboBox QAbstractItemView {{
    background: {p.surface_alt}; border: 1px solid {p.border}; selection-background-color: {p.selection};
}}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border: 1px solid {p.border}; border-radius: 4px; background: {p.surface_alt};
}}
QCheckBox::indicator:checked {{ background: {p.accent_fill}; border-color: {p.accent_fill}; {image("check")} }}
QCheckBox::indicator:hover {{ border-color: {p.accent}; }}

QTableView, QTreeView, QListView {{
    background: {p.surface}; alternate-background-color: {p.surface_alt}; border: 1px solid {p.border};
    border-radius: 10px; gridline-color: transparent; selection-background-color: {p.selection};
    selection-color: {p.text};
}}
QTableView::item {{ padding: 4px 8px; border: none; }}
QHeaderView::section {{
    background: {p.surface_alt}; color: {p.muted}; border: none; border-bottom: 1px solid {p.border};
    padding: 6px 8px; font-weight: 600; text-align: left;
}}
QTableCornerButton::section {{ background: {p.surface_alt}; border: none; }}

QTabWidget::pane {{ border: none; top: -1px; }}
QTabBar::tab {{
    background: transparent; color: {p.muted}; padding: 8px 16px; border: none;
    border-bottom: 2px solid transparent; font-weight: 600;
}}
QTabBar::tab:selected {{ color: {p.text}; border-bottom: 2px solid {p.accent}; }}
QTabBar::tab:hover {{ color: {p.text}; }}
QListWidget {{
    background: {p.surface}; border: 1px solid {p.border}; border-radius: 10px; padding: 4px;
}}
QListWidget::item {{ padding: 8px; border-radius: 6px; }}
QListWidget::item:selected {{ background: {p.selection}; color: {p.text}; }}
QSplitter::handle {{ background: transparent; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {p.border}; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {p.muted}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {p.border}; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QProgressBar {{
    background: {p.surface_alt}; border: 1px solid {p.border}; border-radius: 6px; height: 10px;
    text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {p.accent}; border-radius: 5px; }}
QMessageBox {{ background: {p.surface}; }}
QStatusBar {{ background: {p.surface}; color: {p.muted}; }}
"""


BASE_POINT_SIZE = 10.0


def apply_appearance(app: QApplication, theme: str, scale_percent: int) -> Palette:
    """Apply palette, font and style sheet to the whole application; returns the palette in use."""
    palette = palette_for(theme)
    scale = max(0.5, scale_percent / 100.0)
    font = QFont(app.font())
    for family in FONT_FAMILIES:
        if family in QFontDatabase.families():
            font.setFamily(family)
            break
    font.setPointSizeF(BASE_POINT_SIZE * scale)
    app.setFont(font)
    app.setStyleSheet(build_stylesheet(palette, scale))
    return palette
