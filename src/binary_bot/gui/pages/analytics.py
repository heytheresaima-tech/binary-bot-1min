"""Analytics: live forward results and stored backtests, kept strictly apart.

* Live tab - signals this app really published, settled with the PROXY rule on MT5 candles.
* Backtest tab - stored historical simulations (also a proxy). They are never added to the live figures.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from binary_bot.backtesting.metrics import PerformanceStats
from binary_bot.configuration.settings import SettlementSettings
from binary_bot.core.clock import Clock
from binary_bot.gui import formatting as fmt
from binary_bot.gui.background import BackgroundRunner
from binary_bot.gui.viewmodels.analytics import (
    BacktestView,
    GroupRow,
    LiveSummary,
    backtest_view,
    reading,
    short_reading,
    summarise_live,
)
from binary_bot.gui.viewmodels.periods import hours_of_days, span_from_data
from binary_bot.gui.widgets.common import (
    Card,
    EmptyState,
    MetricTile,
    align_headers,
    hbox,
    label,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.repositories import (
    ReportRepository,
    SignalQuery,
    SignalRepository,
)

LIVE_MIN_TRADES = 300
PERIODS: tuple[tuple[str, int | None], ...] = (  # hours; see viewmodels.periods
    ("Last 7 days", hours_of_days(7)),
    ("Last 30 days", hours_of_days(30)),
    ("Last 90 days", hours_of_days(90)),
    ("All time", None),
)
LIVE_BANNER = (
    "LIVE FORWARD RESULTS - signals this app published while running, settled one minute later with "
    "the proxy rule on MT5 candles. This is not what any broker or platform paid out."
)
BACKTEST_BANNER = (
    "STORED BACKTESTS - historical simulations on MT5 candle exports with explicit, adjustable "
    "assumptions. They are kept separate from the live results and prove nothing about future profit."
)
NO_LIVE = (
    "No signal has been settled yet.\n\nResults appear here one minute after a published signal's "
    "target candle has closed."
)
NO_BACKTESTS = (
    "No backtest has been stored yet.\n\nRun one from a terminal, for example:\n"
    "binary-bot-backtest --csv EURUSD_M1.csv --symbol EURUSD --store\n"
    "(export M1 history from MetaTrader 5 first; see docs/BACKTESTING.md)."
)
SMALL_SAMPLE_WARNING = f"Fewer than {LIVE_MIN_TRADES} decided signals: percentages below are not statistically conclusive."


@dataclass(frozen=True, slots=True)
class LiveData:
    summary: LiveSummary
    pending: int


def load_live(
    db: Database, settlement: SettlementSettings, since: Any, symbol: str | None
) -> LiveData:
    repo = SignalRepository(db)
    rows = [r for r in repo.outcome_rows(since) if symbol is None or r.symbol == symbol]
    pending = repo.count(SignalQuery(symbol=symbol, since=since, outcome="PENDING"))
    return LiveData(summarise_live(rows, settlement, min_trades=LIVE_MIN_TRADES), pending)


def load_backtests(db: Database) -> list[BacktestView]:
    return [backtest_view(r) for r in ReportRepository(db).latest("backtest", limit=50)]


def _ci(stats: PerformanceStats) -> str:
    if stats.ci_low is None or stats.ci_high is None:
        return fmt.DASH
    return f"{stats.ci_low * 100:.1f}% - {stats.ci_high * 100:.1f}%"


def _scroll(widget: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setWidget(widget)
    return area


class StatsTable(QTableWidget):
    COLUMNS = ("Group", "Signals", "Wins", "Losses", "Ties", "Win rate", "95% interval", "Reading")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, len(self.COLUMNS), parent)
        self.setHorizontalHeaderLabels(list(self.COLUMNS))
        self.verticalHeader().hide()
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.setAlternatingRowColors(True)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setSectionResizeMode(
            len(self.COLUMNS) - 1, QHeaderView.ResizeMode.Stretch
        )
        align_headers(self, right=range(1, 6))  # the counts and the win rate are right-aligned
        self.setMinimumHeight(60)

    def fill(self, rows: Sequence[GroupRow]) -> None:
        self.setRowCount(len(rows))
        for r, row in enumerate(rows):
            s = row.stats
            cells = [
                row.label, str(s.n_signals), str(s.wins), str(s.losses), str(s.ties),
                fmt.fmt_pct(s.win_rate), _ci(s), short_reading(s),
            ]  # fmt: skip
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if 1 <= c <= 5:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                item.setToolTip(text)
                self.setItem(r, c, item)
        self.setMaximumHeight(34 + 30 * max(1, len(rows)))

    def cell(self, row: int, column: int) -> str:
        item = self.item(row, column)
        return "" if item is None else item.text()


class LiveTab(QWidget):
    refreshed = Signal()  # a load finished and the figures on screen are current

    def __init__(
        self,
        db: Database,
        runner: BackgroundRunner,
        symbols: list[str],
        settlement: Callable[[], SettlementSettings],
        clock: Clock,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db, self._runner, self._settlement, self._clock = db, runner, settlement, clock
        self.data: LiveData | None = None
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(10)
        layout.addWidget(label(LIVE_BANNER, "banner", wrap=True))

        self.period_combo = QComboBox()
        for text, span in PERIODS:
            self.period_combo.addItem(text, span)
        self.period_combo.setCurrentIndex(1)
        self.symbol_combo = QComboBox()
        self.symbol_combo.addItem("All instruments", None)
        for s in symbols:
            self.symbol_combo.addItem(s, s)
        self.refresh_button = QPushButton("Refresh")
        layout.addLayout(hbox(self.period_combo, self.symbol_combo, 1, self.refresh_button))

        self.tile_signals = MetricTile("Decided signals (wins + losses)")
        self.tile_winrate = MetricTile("Win rate (proxy)")
        self.tile_breakeven = MetricTile("Break-even win rate")
        self.tile_expectancy = MetricTile("Expectancy per unit stake")
        self.tile_pending = MetricTile("Awaiting settlement")
        tiles = hbox(
            self.tile_signals,
            self.tile_winrate,
            self.tile_breakeven,
            self.tile_expectancy,
            self.tile_pending,
            spacing=10,
        )
        layout.addLayout(tiles)
        self.reading_label = label("", wrap=True)
        self.sample_warning = label(SMALL_SAMPLE_WARNING, "banner", wrap=True)
        layout.addWidget(self.reading_label)
        layout.addWidget(self.sample_warning)

        self.tables: dict[str, StatsTable] = {}
        for key, title, note in (
            ("symbol", "By instrument", ""),
            ("strategy", "By strategy", "A signal backed by several strategies counts under each of them."),
            ("regime", "By market regime", ""),
            ("quality", "By Signal Quality Score band",
             "Shows whether a higher score has gone with better results so far - the score is not a probability."),
        ):  # fmt: skip
            card = Card(margins=12, spacing=6)
            card.body.addWidget(label(title, "h2"))
            if note:
                card.body.addWidget(label(note, "small", wrap=True))
            table = StatsTable()
            self.tables[key] = table
            card.body.addWidget(table)
            layout.addWidget(card)
        self.empty = EmptyState(NO_LIVE)
        layout.addWidget(self.empty)
        layout.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(_scroll(content))

        self.refresh_button.clicked.connect(self.refresh)
        self.period_combo.currentIndexChanged.connect(lambda _i: self.refresh())
        self.symbol_combo.currentIndexChanged.connect(lambda _i: self.refresh())
        self._render(None)

    def refresh(self) -> None:
        span = span_from_data(self.period_combo.currentData())
        since = None if span is None else self._clock.now_utc() - span
        symbol: str | None = self.symbol_combo.currentData()
        db, settlement = self._db, self._settlement()
        self._runner.submit(
            "analytics-live",
            lambda: load_live(db, settlement, since, symbol),
            self._on_loaded,
            self._on_error,
        )

    def _on_loaded(self, data: object) -> None:
        self._render(data)
        self.refreshed.emit()

    def _on_error(self, exc: Exception) -> None:
        self.reading_label.setText(f"Could not read the results: {exc}")
        self.refreshed.emit()

    def _render(self, data: object) -> None:
        if not isinstance(data, LiveData):
            self.empty.show()
            self.sample_warning.hide()
            for t in (
                self.tile_signals,
                self.tile_winrate,
                self.tile_breakeven,
                self.tile_expectancy,
                self.tile_pending,
            ):
                t.set_value(fmt.DASH)
            return
        self.data = data
        s = data.summary.overall
        decided = s.wins + s.losses
        self.tile_signals.set_value(
            str(decided), hint=f"{s.ties} tie(s), {s.unresolved} unresolved"
        )
        self.tile_winrate.set_value(fmt.fmt_pct(s.win_rate), hint=f"95% interval {_ci(s)}")
        self.tile_breakeven.set_value(
            fmt.fmt_pct(data.summary.break_even), hint="from the assumed payout in Settings"
        )
        self.tile_expectancy.set_value(
            fmt.DASH if s.expectancy is None else f"{s.expectancy:+.3f}",
            hint="proxy, per 1 unit staked",
        )
        self.tile_pending.set_value(str(data.pending), hint="published, not yet settled")
        self.reading_label.setText(reading(s))
        self.sample_warning.setVisible(not s.sample_adequate)
        self.empty.setVisible(s.n_signals == 0)
        self.tables["symbol"].fill(data.summary.by_symbol)
        self.tables["strategy"].fill(data.summary.by_strategy)
        self.tables["regime"].fill(data.summary.by_regime)
        self.tables["quality"].fill(data.summary.by_quality)


class BacktestTab(QWidget):
    refreshed = Signal()  # a load finished and the list on screen is current

    def __init__(
        self, db: Database, runner: BackgroundRunner, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._db, self._runner = db, runner
        self.views: list[BacktestView] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(10)
        layout.addWidget(label(BACKTEST_BANNER, "banner", wrap=True))
        self.refresh_button = QPushButton("Refresh")
        layout.addLayout(hbox(1, self.refresh_button))

        self.list = QListWidget()
        self.list.setMinimumWidth(240)
        self.empty = EmptyState(NO_BACKTESTS)
        self.detail_title = label("", "h2", wrap=True)
        self.proxy_banner = label("", "muted", wrap=True)
        self.verdict = label("", "value", wrap=True)
        self.verdict_detail = label("", wrap=True, selectable=True)
        self.warnings = label("", "muted", wrap=True, selectable=True)
        self.assumptions = label("", "small", wrap=True, selectable=True)
        self.partitions = QTableWidget(0, 6)
        self.partitions.setHorizontalHeaderLabels(
            ["Partition", "Bars", "Signals", "Win rate", "95% interval", "Expectancy"]
        )
        self.partitions.verticalHeader().hide()
        self.partitions.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.partitions.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.partitions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        align_headers(self.partitions)
        self.partitions.setMinimumHeight(150)
        detail = Card(margins=14, spacing=8)
        for w in (self.detail_title, self.proxy_banner, self.verdict, self.verdict_detail, self.warnings,
                  label("Results by partition", "h2"), self.partitions,
                  label("Assumptions used", "h2"), self.assumptions):  # fmt: skip
            detail.body.addWidget(w)
        detail.body.addStretch(1)
        self.detail_scroll = _scroll(detail)
        self.detail_card = detail
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.list)
        splitter.addWidget(self.detail_scroll)
        splitter.setStretchFactor(1, 1)
        splitter.setChildrenCollapsible(False)
        self.splitter = splitter
        layout.addWidget(splitter, 1)
        layout.addWidget(self.empty, 1)
        self.refresh_button.clicked.connect(self.refresh)
        self.list.currentRowChanged.connect(self._show)
        self._render([])

    def refresh(self) -> None:
        db = self._db
        self._runner.submit(
            "analytics-backtests",
            lambda: load_backtests(db),
            self._on_loaded,
            self._on_error,
        )

    def _on_loaded(self, views: object) -> None:
        self._render(views)
        self.refreshed.emit()

    def _on_error(self, exc: Exception) -> None:
        self.verdict_detail.setText(f"Could not read stored backtests: {exc}")
        self.refreshed.emit()

    def _render(self, views: object) -> None:
        if not isinstance(views, list):
            return
        self.views = views
        self.list.blockSignals(True)
        self.list.clear()
        for v in self.views:
            item = QListWidgetItem(
                f"{v.symbol}  \u00b7  {v.created_at[:16].replace('T', ' ')}\n{v.verdict}"
            )
            item.setToolTip(v.label)
            self.list.addItem(item)
        self.list.blockSignals(False)
        has = bool(self.views)
        self.splitter.setVisible(has)
        self.empty.setVisible(not has)
        if has:
            self.list.setCurrentRow(0)
            self._show(0)

    def _show(self, row: int) -> None:
        if not (0 <= row < len(self.views)):
            return
        v = self.views[row]
        self.detail_title.setText(
            f"{v.symbol} \u2014 {v.label or 'backtest'}  (report #{v.report_id})"
        )
        self.proxy_banner.setText(v.banner)
        self.verdict.setText(v.verdict)
        self.verdict_detail.setText(
            v.verdict_detail
            + (f"\nWalk-forward: {v.walk_forward_note}" if v.walk_forward_note else "")
        )
        self.warnings.setText("\n".join(f"\u2022 {w}" for w in v.warnings))
        self.warnings.setVisible(bool(v.warnings))
        self.assumptions.setText("\n".join(f"{k}: {val}" for k, val in v.assumptions) or fmt.DASH)
        self.partitions.setRowCount(len(v.partitions))
        for r, p in enumerate(v.partitions):
            ci = (
                fmt.DASH
                if p.ci_low is None or p.ci_high is None
                else f"{p.ci_low * 100:.1f}% - {p.ci_high * 100:.1f}%"
            )
            for c, text in enumerate(
                [p.name, str(p.bars), str(p.signals), fmt.fmt_pct(p.win_rate), ci,
                 fmt.DASH if p.expectancy is None else f"{p.expectancy:+.3f}"]
            ):  # fmt: skip
                self.partitions.setItem(r, c, QTableWidgetItem(text))

    def partition_cell(self, row: int, column: int) -> str:
        item = self.partitions.item(row, column)
        return "" if item is None else item.text()


class AnalyticsPage(QWidget):
    def __init__(
        self,
        db: Database,
        runner: BackgroundRunner,
        symbols: list[str],
        settlement: Callable[[], SettlementSettings],
        clock: Clock,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(label("Analytics", "title"))
        self.tabs = QTabWidget()
        self.live = LiveTab(db, runner, symbols, settlement, clock)
        self.backtests = BacktestTab(db, runner)
        self.tabs.addTab(self.live, "Live results (forward, proxy)")
        self.tabs.addTab(self.backtests, "Stored backtests (historical, proxy)")
        layout.addWidget(self.tabs, 1)

    def refresh(self) -> None:
        self.live.refresh()
        self.backtests.refresh()

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        self.refresh()
