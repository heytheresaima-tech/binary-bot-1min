"""``binary-bot-backtest`` - run a proxy backtest on historical M1 candles from a CSV file."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from binary_bot.backtesting.config import BacktestConfig
from binary_bot.backtesting.data import BacktestDataError, load_candles_csv
from binary_bot.backtesting.report import BacktestReport, render_markdown
from binary_bot.backtesting.runner import run_backtest
from binary_bot.configuration.settings import (
    AppPaths,
    AppSettings,
    SettingsStore,
    resolve_data_dir,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from binary_bot.infrastructure.database.repositories import ReportRepository


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="binary-bot-backtest",
        description=(
            "Proxy backtest of the Binary Bot 1 Min signal engine on historical M1 candles. "
            "Results use explicit settlement assumptions and never prove real-world profitability."
        ),
    )
    p.add_argument(
        "--csv", required=True, type=Path, help="M1 candle CSV (MT5 export, HistData or generic)"
    )
    p.add_argument("--symbol", default="EURUSD", help="logical symbol label for the report")
    p.add_argument("--label", default="", help="free-text label stored with the report")
    p.add_argument(
        "--out", type=Path, default=None, help="directory for the JSON and Markdown report"
    )
    p.add_argument("--config", type=Path, default=None, help="JSON file with BacktestConfig fields")
    p.add_argument(
        "--settings", type=Path, default=None, help="app config.json to use (default: the user's)"
    )
    p.add_argument(
        "--max-bars", type=int, default=None, help="evaluate only the most recent N bars"
    )
    p.add_argument(
        "--surrogates", type=int, default=None, help="structure-destroyed control runs (slow)"
    )
    p.add_argument("--seed", type=int, default=None)
    p.add_argument(
        "--latency-ms",
        type=int,
        default=None,
        help=(
            "simulated decision latency; it only decides whether the engine's lateness gate (default "
            "3000 ms) would reject the signal and does NOT move the entry price (see --slippage-points)"
        ),
    )
    p.add_argument(
        "--payout", type=float, default=None, help="assumed net payout on a win, e.g. 0.8"
    )
    p.add_argument("--spread-mode", choices=["ignore", "bar_spread", "fixed_points"], default=None)
    p.add_argument("--fixed-spread-points", type=float, default=None)
    p.add_argument("--slippage-points", type=float, default=None)
    p.add_argument("--tie-rule", choices=["refund", "loss"], default=None)
    p.add_argument("--store", action="store_true", help="also store the report in the app database")
    p.add_argument("--quiet", action="store_true", help="print only the verdict line")
    return p


def _load_config(args: argparse.Namespace) -> BacktestConfig:
    raw: dict[str, object] = {}
    if args.config is not None:
        raw = json.loads(args.config.read_text(encoding="utf-8"))
    raw["symbol"] = args.symbol
    if args.label:
        raw["label"] = args.label
    for field, value in (
        ("max_bars", args.max_bars),
        ("surrogates", args.surrogates),
        ("seed", args.seed),
        ("simulated_latency_ms", args.latency_ms),
    ):
        if value is not None:
            raw[field] = value
    return BacktestConfig.model_validate(raw)


def _load_settings(args: argparse.Namespace) -> AppSettings:
    path = args.settings or AppPaths(resolve_data_dir()).config_file
    settings = SettingsStore(Path(path)).load().settings
    updates: dict[str, object] = {}
    for field, value in (
        ("payout_ratio", args.payout),
        ("spread_mode", args.spread_mode),
        ("fixed_spread_points", args.fixed_spread_points),
        ("entry_slippage_points", args.slippage_points),
        ("tie_rule", args.tie_rule),
    ):
        if value is not None:
            updates[field] = value
    if updates:
        settlement = type(settings.settlement).model_validate(
            {**settings.settlement.model_dump(), **updates}
        )
        settings = settings.model_copy(update={"settlement": settlement})
    return settings


def store_report(report: BacktestReport, cfg: BacktestConfig) -> int:
    """Save the report in the app database (migrating it if needed); returns the report id."""
    paths = AppPaths(resolve_data_dir())
    paths.ensure()
    db = Database(paths.database_file)
    try:
        apply_migrations(db)
        return ReportRepository(db).save(
            "backtest",
            report.label or f"{report.symbol} {report.generated_at_utc}",
            [report.symbol],
            cfg.model_dump(mode="json"),
            dict(report.assumptions),
            report.to_dict(),
        )
    finally:
        db.close()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = _load_config(args)
        settings = _load_settings(args)
        loaded = load_candles_csv(args.csv)
    except (BacktestDataError, ValidationError, OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for warning in loaded.warnings:
        print(f"data warning: {warning}", file=sys.stderr)

    def progress(stage: str, fraction: float) -> None:
        if not args.quiet:
            print(f"\r[{stage:<11}] {fraction:6.1%}", end="", file=sys.stderr, flush=True)

    try:
        report = run_backtest(loaded.candles, settings, cfg, data=loaded.summary, progress=progress)
    except BacktestDataError as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print(file=sys.stderr)
    if args.out is not None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        base = args.out / f"backtest_{cfg.symbol}_{stamp}"
        report.save_json(base.with_suffix(".json"))
        base.with_suffix(".md").write_text(render_markdown(report), encoding="utf-8")
        print(f"report written to {base}.json / .md", file=sys.stderr)
    if args.store:
        print(f"stored in the app database as report #{store_report(report, cfg)}", file=sys.stderr)
    if args.quiet:
        print(f"{report.verdict} | {report.verdict_detail}")
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
