"""Compact start-up progress strip: which of the start-up steps is running, done or has failed."""

from __future__ import annotations

from PySide6.QtWidgets import QProgressBar, QWidget

from binary_bot.core.events import StartupProgress
from binary_bot.gui.styles.theme import set_tone
from binary_bot.gui.widgets.common import Card, hbox, label


class StartupPanel(Card):
    """Visible while starting or while a step is failing; hides itself once everything is up."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, flat=True, margins=10, spacing=2)
        self._steps: dict[int, tuple[str, str, str]] = {}
        self._total = 0
        self.title = label("Starting up...", "h2")
        self.detail = label("", "small", wrap=True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedSize(180, 8)
        self.body.addLayout(hbox(self.title, 1, self.bar, spacing=12))
        self.body.addWidget(self.detail)
        self.hide()

    @property
    def steps(self) -> dict[int, tuple[str, str, str]]:
        return dict(self._steps)

    def apply(self, event: StartupProgress) -> None:
        self._total = max(self._total, event.step_total)
        self._steps[event.step_index] = (event.step_name, event.status, event.detail)
        self._refresh()

    def _refresh(self) -> None:
        done = sum(1 for _, status, _ in self._steps.values() if status in ("OK", "SKIPPED"))
        failed = [(i, s) for i, s in sorted(self._steps.items()) if s[1] == "FAILED"]
        running = [(i, s) for i, s in sorted(self._steps.items()) if s[1] == "RUNNING"]
        self.bar.setMaximum(max(1, self._total))
        self.bar.setValue(done)
        if failed:
            index, (name, _, detail) = failed[-1]
            self.title.setText(f"Start-up step {index} of {self._total} needs attention: {name}")
            self._set_detail(detail or "See Diagnostics for details.")
            set_tone(self, "bad")
            self.show()
        elif running or (self._total and done < self._total):
            index, (name, _, detail) = (
                running[-1] if running else (done + 1, ("Continuing", "", ""))
            )
            self.title.setText(f"Starting up - step {index} of {self._total}: {name}")
            self._set_detail(detail)
            set_tone(self, "info")
            self.show()
        else:
            set_tone(self, "")
            self.hide()

    def _set_detail(self, text: str) -> None:
        self.detail.setText(text)
        self.detail.setVisible(bool(text))
