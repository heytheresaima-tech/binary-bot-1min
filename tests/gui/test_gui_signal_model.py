"""SignalTableModel: the data behind the live feed and the history table."""

from __future__ import annotations

from datetime import timedelta

import pytest
from PySide6.QtCore import QModelIndex, Qt

from binary_bot.core.enums import Direction, OutcomeResult, StrategyId
from binary_bot.core.models import SignalOutcome
from binary_bot.gui.styles.theme import DARK, HIGH_CONTRAST
from binary_bot.gui.viewmodels.signal_table_model import (
    ALL_COLUMNS,
    FEED_COLUMNS,
    HISTORY_COLUMNS,
    SignalRow,
    SignalTableModel,
)
from fixtures.factories import make_signal
from fixtures.gui_support import NOW

pytestmark = pytest.mark.gui


def row(
    symbol: str = "EURUSD", direction: Direction = Direction.CALL, n: int = 1, **kw: object
) -> SignalRow:
    return SignalRow(
        make_signal(
            symbol=symbol,
            direction=direction,
            target_server=1_800_000_000 + 60 * n,
            generated_at=NOW + timedelta(minutes=n),
            **kw,  # type: ignore[arg-type]
        )
    )


def text(
    model: SignalTableModel, r: int, key: str, role: int = Qt.ItemDataRole.DisplayRole
) -> object:
    return model.data(
        model.index(r, [model.column_key(c) for c in range(model.columnCount())].index(key)), role
    )


def test_new_signals_go_on_top_and_a_redelivered_signal_is_ignored() -> None:
    model = SignalTableModel(FEED_COLUMNS)
    first, second = row(n=1), row("GBPUSD", n=2)
    model.add_signal(first)
    model.add_signal(second)
    model.add_signal(second)  # the same signal id again
    assert [r.signal.symbol for r in model.rows] == ["GBPUSD", "EURUSD"]
    assert model.rowCount() == 2 and model.columnCount() == len(FEED_COLUMNS)
    assert model.row_of(first.signal.signal_id) == 1 and model.row_of("nope") is None
    assert model.row_at(5) is None and model.row_at(-1) is None


def test_the_model_never_holds_more_rows_than_configured() -> None:
    model = SignalTableModel(FEED_COLUMNS, max_rows=3)
    for n in range(1, 8):
        model.add_signal(row(n=n))
    assert model.rowCount() == 3
    assert text(model, 0, "quality") == "0.70"
    model.set_rows([row(n=n) for n in range(10, 20)])
    assert model.rowCount() == 3  # set_rows honours the limit too


def test_cells_show_what_the_signal_says() -> None:
    model = SignalTableModel(HISTORY_COLUMNS, utc=True)
    model.add_signal(
        row(
            direction=Direction.PUT,
            quality=0.6849,
            strategies=(StrategyId.STRUCTURE_LIQUIDITY, StrategyId.TREND_CONTINUATION),
        )
    )
    assert text(model, 0, "symbol") == "EURUSD"
    assert "PUT" in str(text(model, 0, "direction"))
    assert text(model, 0, "quality") == "0.68"
    assert text(model, 0, "strategies") == "Structure & Liquidity, Trend Continuation"
    assert text(model, 0, "time") == "2026-12-07 10:01:00"  # UTC mode
    assert text(model, 0, "outcome") == "PENDING"


def test_an_outcome_updates_the_row_and_is_always_labelled_proxy() -> None:
    model = SignalTableModel(FEED_COLUMNS)
    r = row(n=1)
    model.add_signal(r)
    changed: list[object] = []
    model.dataChanged.connect(lambda *a: changed.append(a))
    outcome = SignalOutcome(
        r.signal.signal_id, OutcomeResult.WIN, 1.1, 1.2, NOW, "proxy-v1", "note"
    )
    assert model.set_outcome(outcome) is True
    assert changed and text(model, 0, "outcome") == "WIN (proxy)"
    assert "not a broker result" in str(text(model, 0, "outcome", Qt.ItemDataRole.ToolTipRole))
    assert "note" in str(text(model, 0, "outcome", Qt.ItemDataRole.ToolTipRole))
    stray = SignalOutcome("unknown-id", OutcomeResult.LOSS, None, None, NOW, "proxy-v1")
    assert model.set_outcome(stray) is False  # an outcome for a signal not shown here is ignored


def test_colours_follow_direction_and_outcome_and_the_theme() -> None:
    model = SignalTableModel(FEED_COLUMNS, palette=DARK)
    model.add_signal(row(direction=Direction.CALL))
    call_dark = text(model, 0, "direction", Qt.ItemDataRole.ForegroundRole)
    model.add_signal(row(direction=Direction.PUT, n=2))
    put_dark = text(model, 0, "direction", Qt.ItemDataRole.ForegroundRole)
    assert call_dark.color().name() == DARK.call and put_dark.color().name() == DARK.put  # type: ignore[attr-defined]
    assert text(model, 0, "symbol", Qt.ItemDataRole.ForegroundRole) is None
    model.set_palette(HIGH_CONTRAST)
    assert (
        text(model, 0, "direction", Qt.ItemDataRole.ForegroundRole).color().name()
        == HIGH_CONTRAST.put
    )  # type: ignore[attr-defined]
    empty = SignalTableModel(FEED_COLUMNS)
    empty.set_palette(HIGH_CONTRAST)  # no rows: nothing to repaint, must not fail


def test_headers_tooltips_alignment_and_invalid_indexes() -> None:
    model = SignalTableModel(HISTORY_COLUMNS)
    model.add_signal(row())
    titles = [model.headerData(c, Qt.Orientation.Horizontal) for c in range(model.columnCount())]
    assert titles == [ALL_COLUMNS[k].title for k in HISTORY_COLUMNS]
    assert model.headerData(0, Qt.Orientation.Vertical) is None
    quality_col = list(HISTORY_COLUMNS).index("quality")
    assert "Not Win Probability" in str(
        model.headerData(quality_col, Qt.Orientation.Horizontal, Qt.ItemDataRole.ToolTipRole)
    )
    assert "proxy" in str(
        model.headerData(
            len(HISTORY_COLUMNS) - 1, Qt.Orientation.Horizontal, Qt.ItemDataRole.ToolTipRole
        )
    )
    assert model.headerData(0, Qt.Orientation.Horizontal, Qt.ItemDataRole.ToolTipRole) is None
    align = model.data(model.index(0, quality_col), Qt.ItemDataRole.TextAlignmentRole)
    assert align & Qt.AlignmentFlag.AlignRight
    assert model.data(QModelIndex()) is None
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DecorationRole) is None
    assert model.rowCount(model.index(0, 0)) == 0  # a flat table has no child rows
    assert (
        model.sort_key(0) == "generated_at_utc"
        and model.sort_key(list(HISTORY_COLUMNS).index("strategies")) is None
    )


def test_cell_tooltips_explain_the_score_the_proxy_outcome_and_the_full_strategy_list() -> None:
    model = SignalTableModel(FEED_COLUMNS)
    model.add_signal(
        row(
            strategies=(
                StrategyId.TREND_CONTINUATION,
                StrategyId.STRUCTURE_LIQUIDITY,
                StrategyId.STATISTICAL_REVERSION,
            )
        )
    )
    tip = Qt.ItemDataRole.ToolTipRole
    assert "Not Win Probability" in str(text(model, 0, "quality", tip))  # also on the cells
    assert "proxy" in str(text(model, 0, "outcome", tip)).lower()
    strategies = str(text(model, 0, "strategies", tip))
    assert strategies == text(model, 0, "strategies")  # the cell may be elided: the tip has it all
    assert strategies.count(",") == 2
    for plain in ("time", "symbol", "direction"):
        assert text(model, 0, plain, tip) is None  # nothing to explain
    assert text(model, 0, "quality", Qt.ItemDataRole.EditRole) is None  # roles it does not serve
    quality = model.index(0, list(FEED_COLUMNS).index("quality"))
    alignment = model.data(quality, Qt.ItemDataRole.TextAlignmentRole)
    assert alignment & int(Qt.AlignmentFlag.AlignRight)  # numbers line up on the right
