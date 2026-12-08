"""Settings: edit the user-facing options, validate them with the real settings model, save atomically.

Every value is checked by :class:`AppSettings` (the same Pydantic model that loads the file), so the
form can never write something the application would refuse to start with. The theme and size apply
immediately; everything else is read once at start-up and applies after a restart.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from binary_bot.configuration.defaults import SUPPORTED_INSTRUMENTS
from binary_bot.configuration.settings import (
    AppSettings,
    SettingsStore,
    validate_settings_dict,
)
from binary_bot.core.enums import StrategyId
from binary_bot.gui import formatting as fmt
from binary_bot.gui.styles.theme import set_tone
from binary_bot.gui.widgets.common import Card, hbox, label

Kind = Literal["bool", "int", "float", "text", "choice", "path"]
RESTART_MARK = " \u21bb"
SAVED = "Saved. Settings marked \u21bb are read when Binary Bot starts - restart to apply them."
SAVED_LIVE = "Saved and applied."


@dataclass(frozen=True, slots=True)
class FieldSpec:
    path: str
    caption: str
    kind: Kind
    help: str = ""
    choices: tuple[str, ...] = ()
    minimum: float = 0.0
    maximum: float = 0.0
    step: float = 1.0
    decimals: int = 2
    restart: bool = True


@dataclass(frozen=True, slots=True)
class SectionSpec:
    title: str
    note: str
    fields: tuple[FieldSpec, ...]


def get_path(data: dict[str, Any], path: str) -> Any:
    node: Any = data
    for part in path.split("."):
        node = node[part]
    return node


def set_path(data: dict[str, Any], path: str, value: Any) -> None:
    *parents, leaf = path.split(".")
    node = data
    for part in parents:
        node = node[part]
    node[leaf] = value


STRATEGY_FIELDS = tuple(
    FieldSpec(
        f"strategies.{sid.value}.enabled",
        fmt.strategy_name(sid),
        "bool",
        "Switch this strategy module on or off. A disabled module never proposes a candidate.",
    )
    for sid in StrategyId
)

# fmt: off
SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec(
        "MetaTrader 5",
        "Binary Bot talks to your local MetaTrader 5 terminal. It never needs your account password: "
        "the terminal keeps its own saved login.",
        (
            FieldSpec(
                "terminal.terminal_path",
                "Terminal path (optional)",
                "path",
                "Full path to terminal64.exe. Leave empty to find the terminal automatically.",
            ),
            FieldSpec(
                "terminal.auto_launch",
                "Start MetaTrader 5 when needed",
                "bool",
                "If no terminal is running, launch the installed one. A running terminal is always reused.",
            ),
            FieldSpec(
                "terminal.close_terminal_on_exit",
                "Close MetaTrader 5 on exit",
                "bool",
                "Only ever closes a terminal that Binary Bot itself started. A terminal you opened stays open.",
            ),
            FieldSpec(
                "terminal.connect_timeout_seconds",
                "Connect timeout (seconds)",
                "int",
                "How long to wait for the terminal to become ready.",
                minimum=5,
                maximum=300,
            ),
        ),
    ),
    SectionSpec("Strategies", "Each module judges the market independently.", STRATEGY_FIELDS),
    SectionSpec(
        "Signal rules",
        "Stricter values publish fewer signals. Defaults are conservative on purpose.",
        (
            FieldSpec(
                "filters.min_quality_single",
                "Minimum quality score, one strategy",
                "float",
                "A signal backed by a single strategy must reach this Signal Quality Score.",
                minimum=0.0,
                maximum=1.0,
                step=0.01,
            ),
            FieldSpec(
                "filters.min_quality_multi",
                "Minimum quality score, several strategies",
                "float",
                "Threshold when at least two independent strategies agree.",
                minimum=0.0,
                maximum=1.0,
                step=0.01,
            ),
            FieldSpec(
                "filters.min_independent_strategies",
                "Minimum agreeing strategies",
                "int",
                "How many independent strategies must propose the same direction.",
                minimum=1,
                maximum=5,
            ),
            FieldSpec(
                "filters.min_conflict_margin",
                "Minimum conflict margin",
                "float",
                "When strategies disagree, the winning side must lead by at least this much or nothing is published.",
                minimum=0.0,
                maximum=1.0,
                step=0.01,
            ),
            FieldSpec(
                "filters.max_publication_latency_ms",
                "Maximum publication delay (ms)",
                "int",
                "A signal that would reach you later than this after the target candle opened is dropped.",
                minimum=500,
                maximum=30000,
                step=100,
            ),
            FieldSpec(
                "filters.require_verified_clock",
                "Require a verified server clock",
                "bool",
                "Do not publish while the MT5 server-time offset has not been measured.",
            ),
        ),
    ),
    SectionSpec(
        "Proxy settlement assumptions",
        "How the app scores its own signals. These are assumptions, not your broker's rules, so every "
        "result stays a proxy.",
        (
            FieldSpec(
                "settlement.payout_ratio",
                "Assumed payout per unit staked",
                "float",
                "Used only for break-even and expectancy figures.",
                minimum=0.05,
                maximum=1.0,
                step=0.01,
            ),
            FieldSpec(
                "settlement.spread_mode",
                "Spread handling",
                "choice",
                "How the bid/ask spread is charged against the entry price.",
                choices=("ignore", "bar_spread", "fixed_points"),
                restart=False,
            ),
            FieldSpec(
                "settlement.fixed_spread_points",
                "Fixed spread (points)",
                "float",
                "Used when spread handling is 'fixed_points'.",
                minimum=0,
                maximum=500,
                step=0.5,
                decimals=1,
            ),
            FieldSpec(
                "settlement.entry_slippage_points",
                "Entry slippage (points)",
                "float",
                "Adverse move assumed between the signal and your entry.",
                minimum=0,
                maximum=500,
                step=0.5,
                decimals=1,
            ),
            FieldSpec(
                "settlement.tie_tolerance_points",
                "Tie tolerance (points)",
                "float",
                "A net move this small or smaller counts as a tie.",
                minimum=0,
                maximum=100,
                step=0.5,
                decimals=1,
            ),
            FieldSpec(
                "settlement.tie_rule",
                "A tie counts as",
                "choice",
                "Whether a tied trade is refunded or lost.",
                choices=("refund", "loss"),
            ),
        ),
    ),
    SectionSpec(
        "Appearance",
        "",
        (
            FieldSpec(
                "ui.theme",
                "Theme",
                "choice",
                "Dark, or a high-contrast variant.",
                choices=("dark", "high_contrast"),
                restart=False,
            ),
            FieldSpec(
                "ui.ui_scale_percent",
                "Interface size (%)",
                "int",
                "Scales text and controls.",
                minimum=80,
                maximum=200,
                step=10,
                restart=False,
            ),
            FieldSpec(
                "ui.feed_max_rows",
                "Rows kept in the live feed",
                "int",
                "",
                minimum=20,
                maximum=5000,
                step=20,
            ),
        ),
    ),
    SectionSpec(
        "Data and logs",
        "Older records are deleted automatically once they pass these limits.",
        (
            FieldSpec(
                "data.signal_retention_days",
                "Keep signals (days)",
                "int",
                "",
                minimum=1,
                maximum=3650,
            ),
            FieldSpec(
                "data.candidate_retention_days",
                "Keep rejected candidates (days)",
                "int",
                "Needed to explain why a candle produced no signal.",
                minimum=1,
                maximum=3650,
            ),
            FieldSpec(
                "data.diagnostics_retention_days",
                "Keep diagnostic events (days)",
                "int",
                "",
                minimum=1,
                maximum=3650,
            ),
            FieldSpec(
                "logging.level",
                "Log level",
                "choice",
                "",
                choices=("DEBUG", "INFO", "WARNING", "ERROR"),
            ),
            FieldSpec(
                "logging.retention_days", "Keep log files (days)", "int", "", minimum=1, maximum=365
            ),
        ),
    ),
)
# fmt: on

_ALL_FIELDS: tuple[FieldSpec, ...] = tuple(f for section in SECTIONS for f in section.fields)


class SettingsPage(QWidget):
    settings_saved = Signal(object)  # AppSettings

    def __init__(
        self,
        store: SettingsStore,
        current: AppSettings,
        *,
        browse: Callable[[QWidget], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._saved = current
        self._browse = browse or self._browse_dialog
        self._editors: dict[str, QWidget] = {}
        self._instrument_boxes: dict[str, QCheckBox] = {}
        self._override_edits: dict[str, QLineEdit] = {}

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        for section in SECTIONS:
            layout.addWidget(self._build_section(section))
            if section.title == "MetaTrader 5":
                layout.addWidget(self._build_instruments())
        layout.addStretch(1)

        self.message = label("", "banner", wrap=True)
        self.message.hide()
        self.save_button = QPushButton("Save settings")
        self.save_button.setProperty("role", "primary")
        self.revert_button = QPushButton("Discard changes")
        self.defaults_button = QPushButton("Restore defaults")
        self.defaults_button.setToolTip(
            "Fill the form with the default values. Nothing is saved until you press Save."
        )
        self.save_button.clicked.connect(self.save)
        self.revert_button.clicked.connect(self.revert)
        self.defaults_button.clicked.connect(self.restore_defaults)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(content)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        outer.addWidget(label("Settings", "title"))
        outer.addWidget(self.message)
        outer.addWidget(area, 1)
        outer.addLayout(hbox(self.defaults_button, 1, self.revert_button, self.save_button))
        self._load(current)

    # ------------------------------------------------------------------ construction
    def _build_section(self, section: SectionSpec) -> Card:
        card = Card(margins=14, spacing=8)
        card.body.addWidget(label(section.title, "h2"))
        if section.note:
            card.body.addWidget(label(section.note, "small", wrap=True))
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(8)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for spec in section.fields:
            editor = self._make_editor(spec)
            self._editors[spec.path] = editor
            caption = label(spec.caption + (RESTART_MARK if spec.restart else ""))
            caption.setMinimumWidth(280)
            if spec.help:
                caption.setToolTip(spec.help)
                editor.setToolTip(spec.help)
            form.addRow(caption, self._with_browse(editor) if spec.kind == "path" else editor)
        card.body.addLayout(form)
        return card

    def _with_browse(self, editor: QWidget) -> QWidget:
        holder = QWidget()
        row = hbox(editor, spacing=8)
        button = QPushButton("Browse...")
        button.clicked.connect(lambda: self._choose_path(editor))
        row.addWidget(button)
        holder.setLayout(row)
        return holder

    def _make_editor(self, spec: FieldSpec) -> QWidget:
        if spec.kind == "bool":
            return QCheckBox()
        if spec.kind == "int":
            spin = QSpinBox()
            spin.setRange(int(spec.minimum), int(spec.maximum))
            spin.setSingleStep(int(spec.step))
            spin.setMaximumWidth(150)
            return spin
        if spec.kind == "float":
            dspin = QDoubleSpinBox()
            dspin.setDecimals(spec.decimals)
            dspin.setRange(spec.minimum, spec.maximum)
            dspin.setSingleStep(spec.step)
            dspin.setMaximumWidth(150)
            return dspin
        if spec.kind == "choice":
            combo = QComboBox()
            combo.addItems(spec.choices)
            combo.setMaximumWidth(220)
            return combo
        edit = QLineEdit()
        if spec.kind == "path":
            edit.setPlaceholderText("Detected automatically")
        return edit

    def _build_instruments(self) -> Card:
        card = Card(margins=14, spacing=8)
        card.body.addWidget(label("Instruments" + RESTART_MARK, "h2"))
        card.body.addWidget(
            label(
                "Tick the pairs to monitor. If your broker names a pair unusually (EURUSD.a, EURUSDm are "
                "found automatically), type its exact name as a symbol override.",
                "small",
                wrap=True,
            )
        )
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        for symbol in SUPPORTED_INSTRUMENTS:
            box = QCheckBox(symbol)
            edit = QLineEdit()
            edit.setPlaceholderText("Broker symbol override (optional)")
            edit.setObjectName(f"override_{symbol}")
            box.setObjectName(f"instrument_{symbol}")
            self._instrument_boxes[symbol] = box
            self._override_edits[symbol] = edit
            form.addRow(box, edit)
        card.body.addLayout(form)
        return card

    # ------------------------------------------------------------------ values <-> widgets
    def _load(self, settings: AppSettings) -> None:
        data = settings.model_dump(mode="python")
        for spec in _ALL_FIELDS:
            self._write_editor(spec, get_path(data, spec.path))
        enabled = set(settings.market.instruments)
        for symbol, box in self._instrument_boxes.items():
            box.setChecked(symbol in enabled)
            self._override_edits[symbol].setText(settings.market.symbol_overrides.get(symbol, ""))
        self._connect_dirty_tracking()
        self._refresh_buttons()

    def _write_editor(self, spec: FieldSpec, value: Any) -> None:
        editor = self._editors[spec.path]
        if isinstance(editor, QCheckBox):
            editor.setChecked(bool(value))
        elif isinstance(editor, QSpinBox):
            editor.setValue(int(value))
        elif isinstance(editor, QDoubleSpinBox):
            editor.setValue(float(value))
        elif isinstance(editor, QComboBox):
            editor.setCurrentText(str(value))
        elif isinstance(editor, QLineEdit):
            editor.setText("" if value is None else str(value))

    def _read_editor(self, spec: FieldSpec) -> Any:
        editor = self._editors[spec.path]
        if isinstance(editor, QCheckBox):
            return editor.isChecked()
        if isinstance(editor, QSpinBox):
            return editor.value()
        if isinstance(editor, QDoubleSpinBox):
            return round(editor.value(), spec.decimals)
        if isinstance(editor, QComboBox):
            return editor.currentText()
        if isinstance(editor, QLineEdit):
            return editor.text().strip() or None
        raise TypeError(f"unsupported editor for {spec.path}")  # pragma: no cover

    def collect(self) -> dict[str, Any]:
        """The form as a settings dictionary (not yet validated)."""
        data = copy.deepcopy(self._saved.model_dump(mode="python"))
        for spec in _ALL_FIELDS:
            set_path(data, spec.path, self._read_editor(spec))
        data["market"]["instruments"] = [
            s for s, b in self._instrument_boxes.items() if b.isChecked()
        ]
        data["market"]["symbol_overrides"] = {
            s: e.text().strip() for s, e in self._override_edits.items() if e.text().strip()
        }
        return data

    # ------------------------------------------------------------------ dirty tracking
    def _connect_dirty_tracking(self) -> None:
        if getattr(self, "_tracking", False):
            return
        self._tracking = True
        for editor in (*self._editors.values(), *self._override_edits.values()):
            for name in ("toggled", "valueChanged", "currentTextChanged", "textChanged"):
                signal = getattr(editor, name, None)
                if signal is not None:
                    signal.connect(lambda *_a: self._refresh_buttons())
                    break
        for box in self._instrument_boxes.values():
            box.toggled.connect(lambda *_a: self._refresh_buttons())

    @property
    def is_dirty(self) -> bool:
        return self.collect() != self._saved.model_dump(mode="python")

    def _refresh_buttons(self) -> None:
        dirty = self.is_dirty
        self.save_button.setEnabled(dirty)
        self.revert_button.setEnabled(dirty)

    # ------------------------------------------------------------------ actions
    def save(self) -> bool:
        settings, errors = validate_settings_dict(self.collect())
        if settings is None:
            self._show_message(
                "Not saved - please fix:\n" + "\n".join(f"\u2022 {e}" for e in errors), error=True
            )
            return False
        try:
            self._store.save(settings)
        except OSError as exc:
            self._show_message(
                f"Not saved - the settings file could not be written: {exc}", error=True
            )
            return False
        previous, self._saved = self._saved, settings
        self._load(settings)
        needs_restart = self._changed_restart_fields(previous, settings)
        self._show_message(SAVED if needs_restart else SAVED_LIVE, error=False)
        self.settings_saved.emit(settings)
        return True

    @staticmethod
    def _changed_restart_fields(old: AppSettings, new: AppSettings) -> bool:
        before, after = old.model_dump(mode="python"), new.model_dump(mode="python")
        live = {spec.path for spec in _ALL_FIELDS if not spec.restart}
        changed = {
            spec.path
            for spec in _ALL_FIELDS
            if get_path(before, spec.path) != get_path(after, spec.path)
        }
        if before["market"] != after["market"]:
            changed.add("market")
        return bool(changed - live)

    def revert(self) -> None:
        self._load(self._saved)
        self.message.hide()

    def restore_defaults(self) -> None:
        self._load(AppSettings())
        self._show_message("Defaults loaded into the form. Press Save to keep them.", error=False)

    def _show_message(self, text: str, *, error: bool) -> None:
        self.message.setText(text)
        set_tone(self.message, "bad" if error else "ok")  # re-polished: the colour must follow
        self.message.show()

    def _choose_path(self, editor: QWidget) -> None:
        chosen = self._browse(self)
        if chosen and isinstance(editor, QLineEdit):
            editor.setText(chosen)

    @staticmethod
    def _browse_dialog(parent: QWidget) -> str:
        name, _ = QFileDialog.getOpenFileName(
            parent,
            "Select terminal64.exe",
            "",
            "MetaTrader 5 terminal (terminal64.exe);;All files (*)",
        )
        return name

    def editor(self, path: str) -> QWidget:
        return self._editors[path]
