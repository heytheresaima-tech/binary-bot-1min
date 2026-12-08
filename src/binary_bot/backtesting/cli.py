"""``binary-bot-backtest`` - proxy backtests on historical M1 candles from CSV files.

One instrument::

    binary-bot-backtest --csv EURUSD_M1.csv --symbol EURUSD --out reports

A batch (up to five instruments, one data set each, judged together)::

    binary-bot-backtest --pair EURUSD=eurusd.csv --pair GBPUSD=gbpusd.csv --out reports

Add ``--check-data`` to only read and describe the files (no backtest). Results use explicit settlement
assumptions and never prove real-world profitability.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from binary_bot.backtesting.batch import (
    PairResult,
    render_batch_markdown,
    save_batch_json,
    summarize_batch,
)
from binary_bot.backtesting.config import BacktestConfig
from binary_bot.backtesting.data import (
    BacktestDataError,
    LoadedCandles,
    describe_data,
    load_candles_csv,
    spread_note,
)
from binary_bot.backtesting.report import BacktestReport, render_markdown
from binary_bot.backtesting.runner import run_backtest
from binary_bot.configuration.defaults import SUPPORTED_INSTRUMENTS
from binary_bot.configuration.settings import (
    AppPaths,
    AppSettings,
    SettingsStore,
    resolve_data_dir,
)
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from binary_bot.infrastructure.database.repositories import ReportRepository

#: What a run can fail with before or while it runs; each one is a message and exit code 2.
_RUN_ERRORS = (BacktestDataError, ValidationError, OSError, json.JSONDecodeError, ValueError)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="binary-bot-backtest",
        description=(
            "Proxy backtest of the Binary Bot 1 Min signal engine on historical M1 candles. "
            "Results use explicit settlement assumptions and never prove real-world profitability."
        ),
    )
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--csv",
        type=Path,
        help="M1 candle CSV of ONE instrument (MT5 export, HistData or generic); name it with --symbol",
    )
    source.add_argument(
        "--pair",
        action="append",
        metavar="SYMBOL=FILE",
        help=(
            "one instrument and its M1 candle CSV, e.g. EURUSD=eurusd_m1.csv; repeat for up to five. "
            "Each runs on its own and the verdicts are corrected for the number of instruments"
        ),
    )
    p.add_argument(
        "--symbol", default=None, help="logical symbol label for the report of --csv (EURUSD)"
    )
    p.add_argument("--label", default="", help="free-text label stored with the report")
    p.add_argument(
        "--out", type=Path, default=None, help="directory for the JSON and Markdown report(s)"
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
    p.add_argument(
        "--assumed-spread-points",
        type=float,
        default=None,
        help=(
            "spread, in points, to assume on every bar that has none (data without a spread column "
            "would otherwise pass the live spread filter untouched). An assumption, and reported as one"
        ),
    )
    p.add_argument(
        "--family-size",
        type=int,
        default=None,
        help=(
            "how many hypotheses you are testing in all (instruments, settings variants, ...). A "
            "CANDIDATE verdict needs p < 0.05 / N. With --pair it is at least the number of pairs"
        ),
    )
    p.add_argument(
        "--parity-checks",
        type=int,
        default=None,
        help="bars per group compared between this backtest and the live window (0 = off; default 50)",
    )
    p.add_argument(
        "--check-data",
        action="store_true",
        help="only read the file(s) and describe what was found (periods, gaps, spread); run nothing",
    )
    p.add_argument("--store", action="store_true", help="also store the report in the app database")
    p.add_argument("--quiet", action="store_true", help="print only the verdict line(s)")
    return p


def parse_pairs(specs: Sequence[str]) -> list[tuple[str, Path]]:
    """``SYMBOL=FILE`` options as (symbol, path); raises ValueError with a message for the user."""
    pairs: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for spec in specs:
        symbol, sep, file = spec.partition("=")
        symbol = symbol.strip().upper()
        if not sep or not symbol or not file.strip():
            raise ValueError(f"--pair expects SYMBOL=FILE, got {spec!r}")
        if symbol not in SUPPORTED_INSTRUMENTS:
            raise ValueError(
                f"--pair {symbol}: not a supported instrument; use one of "
                f"{', '.join(SUPPORTED_INSTRUMENTS)}"
            )
        if symbol in seen:
            raise ValueError(f"--pair {symbol} is given twice")
        seen.add(symbol)
        pairs.append((symbol, Path(file.strip())))
    return pairs


def _load_config(args: argparse.Namespace, *, symbol: str, family_size: int) -> BacktestConfig:
    raw: dict[str, object] = {}
    if args.config is not None:
        raw = json.loads(args.config.read_text(encoding="utf-8"))
    raw["symbol"] = symbol
    if args.label:
        raw["label"] = args.label
    for field, value in (
        ("max_bars", args.max_bars),
        ("surrogates", args.surrogates),
        ("seed", args.seed),
        ("simulated_latency_ms", args.latency_ms),
        ("assumed_spread_points", args.assumed_spread_points),
        ("parity_checks", args.parity_checks),
    ):
        if value is not None:
            raw[field] = value
    declared = raw.get("family_size", 1)
    raw["family_size"] = max(family_size, declared if isinstance(declared, int) else 1)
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


def _store(report: BacktestReport, cfg: BacktestConfig, symbol: str = "") -> bool:
    """Store a finished report; a storage problem is reported but never discards the report."""
    tag = f"{symbol} " if symbol else ""
    try:
        number = store_report(report, cfg)
    except (sqlite3.Error, OSError) as exc:
        print(f"error: could not store the {tag}report in the app database: {exc}", file=sys.stderr)
        return False
    print(f"stored {tag}in the app database as report #{number}", file=sys.stderr)
    return True


def _file_stem(symbol: str, stamp: str) -> str:
    return f"backtest_{re.sub(r'[^A-Za-z0-9_.-]', '_', symbol)}_{stamp}"


def _write_report(report: BacktestReport, out_dir: Path, stamp: str) -> tuple[Path, Path]:
    stem = _file_stem(report.symbol, stamp)
    json_path, md_path = out_dir / f"{stem}.json", out_dir / f"{stem}.md"
    report.save_json(json_path)
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def _progress(args: argparse.Namespace, prefix: str = "") -> Callable[[str, float], None]:
    def progress(stage: str, fraction: float) -> None:
        if not args.quiet:
            print(f"\r{prefix}[{stage:<11}] {fraction:6.1%}", end="", file=sys.stderr, flush=True)

    return progress


def _announce_data(loaded: LoadedCandles, args: argparse.Namespace, label: str = "") -> None:
    tag = f" ({label})" if label else ""
    for warning in loaded.warnings:
        print(f"data warning{tag}: {warning}", file=sys.stderr)
    note = spread_note(loaded.summary, args.assumed_spread_points)
    if note is not None:
        print(f"data warning{tag}: {note}", file=sys.stderr)


def _run_single(args: argparse.Namespace, symbol: str, path: Path) -> int:
    try:
        family = 1 if args.family_size is None else args.family_size
        cfg = _load_config(args, symbol=symbol, family_size=family)
        settings = _load_settings(args)
        loaded = load_candles_csv(path)
    except _RUN_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _announce_data(loaded, args)
    if args.check_data:
        print("\n".join(describe_data(symbol, loaded, args.assumed_spread_points)))
        return 0
    try:
        report = run_backtest(
            loaded.candles, settings, cfg, data=loaded.summary, progress=_progress(args)
        )
    except BacktestDataError as exc:
        print(f"\nerror: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print(file=sys.stderr)
    if args.out is not None:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        json_path, _ = _write_report(report, args.out, stamp)
        print(f"report written to {json_path} / .md", file=sys.stderr)
    stored = _store(report, cfg) if args.store else True
    if args.quiet:
        print(f"{report.verdict} | {report.verdict_detail}")
    else:
        print(render_markdown(report))
    return 0 if stored else 2


def _run_batch(args: argparse.Namespace, pairs: list[tuple[str, Path]]) -> int:
    if args.family_size is not None and args.family_size < len(pairs):
        print(
            f"error: --family-size {args.family_size} is smaller than the {len(pairs)} instruments "
            "given; the correction must count every instrument",
            file=sys.stderr,
        )
        return 2
    family = max(len(pairs), args.family_size or 0)
    try:
        settings = _load_settings(args)
        out_dir = args.out if args.out is not None else AppPaths(resolve_data_dir()).reports_dir
        out_dir.mkdir(parents=True, exist_ok=True)
    except _RUN_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results: list[PairResult] = []
    store_failures: list[str] = []
    for number, (symbol, path) in enumerate(pairs, start=1):
        print(f"[{number}/{len(pairs)}] {symbol}: {path.name}", file=sys.stderr)
        result = _run_pair(args, settings, symbol, path, family, out_dir, stamp, store_failures)
        if result.error is not None:
            print(f"error ({symbol}): {result.error}", file=sys.stderr)
        results.append(result)
    if args.check_data:
        return 0 if all(r.error is None for r in results) else 2
    summary = summarize_batch(results, family_size=family)
    batch_stem = f"backtest_batch_{stamp}"
    save_batch_json(summary, out_dir / f"{batch_stem}.json")
    markdown = render_batch_markdown(summary)
    (out_dir / f"{batch_stem}.md").write_text(markdown, encoding="utf-8")
    print(f"batch summary written to {out_dir / batch_stem}.json / .md", file=sys.stderr)
    if args.quiet:
        for row in summary.rows:
            print(f"{row.symbol}: {row.verdict or 'not run'}")
        print(summary.headline)
    else:
        print(markdown)
    return 2 if summary.failed or store_failures else 0


def _run_pair(
    args: argparse.Namespace,
    settings: AppSettings,
    symbol: str,
    path: Path,
    family: int,
    out_dir: Path,
    stamp: str,
    store_failures: list[str],
) -> PairResult:
    """One instrument of a batch; a failure here never stops the others."""
    try:
        cfg = _load_config(args, symbol=symbol, family_size=family)
        loaded = load_candles_csv(path)
        _announce_data(loaded, args, symbol)
        if args.check_data:
            print("\n".join(describe_data(symbol, loaded, args.assumed_spread_points)))
            return PairResult(symbol, path.name, None, None)
        report = run_backtest(
            loaded.candles,
            settings,
            cfg,
            data=loaded.summary,
            progress=_progress(args, f"{symbol} "),
        )
        if not args.quiet:
            print(file=sys.stderr)
        json_path, md_path = _write_report(report, out_dir, stamp)
        if args.store and not _store(report, cfg, symbol):
            store_failures.append(symbol)
    except _RUN_ERRORS as exc:
        if not args.quiet:
            print(file=sys.stderr)
        return PairResult(symbol, path.name, None, str(exc))
    return PairResult(symbol, path.name, report, None, json_path.name, md_path.name)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.family_size is not None and args.family_size < 1:
        parser.error("--family-size must be at least 1")
    if args.pair is not None:
        if args.symbol is not None:
            parser.error("--symbol names the instrument of --csv; with --pair write SYMBOL=FILE")
        try:
            pairs = parse_pairs(args.pair)
        except ValueError as exc:
            parser.error(str(exc))
        return _run_batch(args, pairs)
    return _run_single(args, args.symbol or "EURUSD", args.csv)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
