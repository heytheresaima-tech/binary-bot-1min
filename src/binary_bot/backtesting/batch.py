"""Five data sets, one honest answer: the batch summary and its multiple-comparison guard (audit F4).

A backtest of one instrument is one look at one data set. Looking at five and reporting the best one
invites a false discovery: with five instruments that have no edge at all, the chance that at least one
of them reaches p < 0.05 by luck alone is 1 - 0.95^5 = 22.6 %. Every instrument of a batch is therefore
judged with ``family_size`` set to the number of instruments (a CANDIDATE EDGE then needs p < 0.05 / 5,
see ``runner.derive_verdict``), and this module collects the per-instrument reports into one table that
shows the raw p-value next to the corrected one.

Nothing here runs a backtest or reads a file: it only summarises finished ``BacktestReport`` objects, so
it can be tested without any market data.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from binary_bot import __version__
from binary_bot.backtesting.metrics import ALPHA, wilson_interval
from binary_bot.backtesting.provenance import digest_of
from binary_bot.backtesting.report import PROXY_BANNER, BacktestReport, jsonable, timestamp_now

BATCH_SCHEMA = 1
CANDIDATE_PREFIX = "CANDIDATE EDGE"  # what a verdict starts with when an instrument passes


@dataclass(frozen=True, slots=True)
class PairResult:
    """What became of one instrument: a finished report or the reason it could not be run."""

    symbol: str
    source: str  # the data file's name
    report: BacktestReport | None
    error: str | None
    json_file: str | None = None  # names of the written per-instrument reports
    md_file: str | None = None


@dataclass(frozen=True, slots=True)
class PairRow:
    symbol: str
    status: str  # "ok" or "failed"
    error: str | None
    source: str
    bars: int | None = None
    span_days: float | None = None
    signals: int | None = None  # at the configured thresholds, over all the data
    oos_decided: int | None = None
    oos_win_rate: float | None = None
    oos_ci_low: float | None = None
    oos_ci_high: float | None = None
    p_value: float | None = None  # out-of-sample, one-sided exact binomial against break-even
    p_adjusted: float | None = None  # p times the family size (Bonferroni), capped at 1
    walk_forward_decided: int | None = None
    walk_forward_win_rate: float | None = None
    verdict: str | None = None
    verdict_detail: str | None = None
    parity: str | None = None
    spread_warning: bool = False
    result_sha256: str | None = None
    source_sha256: str | None = None
    json_file: str | None = None
    md_file: str | None = None


@dataclass(frozen=True, slots=True)
class PooledOos:
    """All out-of-sample decisions of the instruments that ran, added up (indicative only)."""

    instruments: int
    wins: int
    losses: int
    win_rate: float | None
    ci_low: float | None
    ci_high: float | None
    break_even: float | None
    note: str


@dataclass(frozen=True, slots=True)
class BatchSummary:
    schema: int
    generated_at_utc: str
    banner: str
    software_version: str
    family_size: int
    alpha: float
    alpha_per_test: float
    confidence: float  # level of the intervals shown
    false_candidate_chance_uncorrected: (
        float  # 1 - (1 - alpha) ** family_size, for independent nulls
    )
    rows: tuple[PairRow, ...]
    pooled: PooledOos | None
    candidates: tuple[str, ...]
    failed: tuple[str, ...]
    headline: str
    batch_sha256: str  # fingerprint of the family size and every instrument's result fingerprint


def _row(result: PairResult, family_size: int) -> PairRow:
    report = result.report
    if report is None:
        return PairRow(result.symbol, "failed", result.error, result.source)
    oos = report.partition("oos").stats
    wf = report.walk_forward.pooled_fixed if report.walk_forward is not None else None
    p = oos.p_value
    parity = report.parity
    if parity.checked == 0:
        parity_text = parity.note
    elif parity.passed:
        parity_text = f"passed ({parity.checked} bars)"
    else:
        parity_text = f"{parity.material_differences} of {parity.checked} bars differ"
    return PairRow(
        symbol=result.symbol,
        status="ok",
        error=None,
        source=result.source,
        bars=report.provenance.evaluated_bars,
        span_days=report.data.span_days,
        signals=report.overall.n_signals,
        oos_decided=oos.decided,
        oos_win_rate=oos.win_rate,
        oos_ci_low=oos.ci_low,
        oos_ci_high=oos.ci_high,
        p_value=p,
        p_adjusted=None if p is None else min(1.0, p * family_size),
        walk_forward_decided=None if wf is None else wf.decided,
        walk_forward_win_rate=None if wf is None else wf.win_rate,
        verdict=report.verdict,
        verdict_detail=report.verdict_detail,
        parity=parity_text,
        spread_warning=any(w.startswith("SPREAD") for w in report.warnings),
        result_sha256=report.provenance.result_sha256,
        source_sha256=report.provenance.source_sha256 or None,
        json_file=result.json_file,
        md_file=result.md_file,
    )


def _pooled(results: Sequence[PairResult]) -> PooledOos | None:
    reports = [r.report for r in results if r.report is not None]
    if not reports:
        return None
    wins = sum(r.partition("oos").stats.wins for r in reports)
    losses = sum(r.partition("oos").stats.losses for r in reports)
    n = wins + losses
    low = high = rate = None
    if n:
        rate = wins / n
        low, high = wilson_interval(wins, n, float(reports[0].config.get("confidence", 0.95)))
    return PooledOos(
        instruments=len(reports),
        wins=wins,
        losses=losses,
        win_rate=rate,
        ci_low=low,
        ci_high=high,
        break_even=reports[0].overall.break_even,
        note=(
            "Indicative only, and no verdict is drawn from it: every supported instrument has the US "
            "dollar as one leg, so their signals are correlated and this interval is narrower than the "
            "evidence justifies."
        ),
    )


def _headline(candidates: Sequence[str], failed: Sequence[str], ran: int, family: int) -> str:
    parts: list[str] = []
    if ran == 0:
        return "No data set could be run."
    if candidates:
        names = ", ".join(candidates)
        parts.append(
            f"{len(candidates)} of {ran} instruments ({names}) pass the threshold corrected for "
            f"{family} instruments. That is a hypothesis for independent forward testing, not evidence "
            "of profit."
        )
    else:
        parts.append(
            f"No instrument shows a candidate edge after correcting for {family} instruments "
            f"({ran} ran)."
        )
    if failed:
        parts.append(f"{len(failed)} could not be run: {', '.join(failed)}.")
    return " ".join(parts)


def summarize_batch(results: Sequence[PairResult], *, family_size: int) -> BatchSummary:
    """The table of a batch. ``family_size`` is what the reports were judged against."""
    if family_size < len(results):
        raise ValueError("the family size cannot be smaller than the number of instruments")
    rows = tuple(_row(r, family_size) for r in results)
    candidates = tuple(
        r.symbol for r in rows if r.verdict is not None and r.verdict.startswith(CANDIDATE_PREFIX)
    )
    failed = tuple(r.symbol for r in rows if r.status == "failed")
    ran = len(rows) - len(failed)
    fingerprints = {r.symbol: r.result_sha256 for r in rows if r.result_sha256}
    first = next((r.report for r in results if r.report is not None), None)
    return BatchSummary(
        schema=BATCH_SCHEMA,
        generated_at_utc=timestamp_now(),
        banner=PROXY_BANNER,
        software_version=__version__,
        family_size=family_size,
        alpha=ALPHA,
        alpha_per_test=ALPHA / family_size,
        confidence=float(first.config.get("confidence", 0.95)) if first is not None else 0.95,
        false_candidate_chance_uncorrected=1.0 - (1.0 - ALPHA) ** family_size,
        rows=rows,
        pooled=_pooled(results),
        candidates=candidates,
        failed=failed,
        headline=_headline(candidates, failed, ran, family_size),
        batch_sha256=digest_of({"family_size": family_size, "results": fingerprints}),
    )


# --------------------------------------------------------------------------- rendering


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def _p(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.4f}"


def render_batch_markdown(s: BatchSummary) -> str:
    lines = [
        f"# Backtest batch - {len(s.rows)} instrument(s)",
        "",
        f"> **{s.banner}**",
        "",
        f"Generated {s.generated_at_utc}; software {s.software_version}; "
        f"batch fingerprint `{s.batch_sha256}`.",
        "",
        "## Verdicts, corrected for the number of instruments",
        "",
        s.headline,
        "",
        f"Every instrument was judged against p < {s.alpha_per_test:.4f} ({s.alpha:g} / "
        f"{s.family_size}), not p < {s.alpha:g}. Without that correction, {s.family_size} instruments "
        f"with no edge at all would show at least one false candidate "
        f"{s.false_candidate_chance_uncorrected:.1%} of the time. Every further settings variant you try "
        "and every extra data set you look at enlarges the family: count them (`--family-size`).",
        "",
        f"| Instrument | Bars | Signals | OOS decided | OOS win rate | {s.confidence:.0%} CI | p | p x {s.family_size} "
        "| Walk-forward | Parity | Verdict |",
        "|---|---:|---:|---:|---:|---|---:|---:|---|---|---|",
    ]
    for r in s.rows:
        if r.status != "ok":
            lines.append(f"| {r.symbol} | - | - | - | - | - | - | - | - | - | **not run** |")
            continue
        ci = (
            "n/a"
            if r.oos_ci_low is None or r.oos_ci_high is None
            else f"{r.oos_ci_low:.1%}-{r.oos_ci_high:.1%}"
        )
        wf = (
            "n/a"
            if r.walk_forward_decided is None
            else f"{_pct(r.walk_forward_win_rate)} ({r.walk_forward_decided})"
        )
        spread = " (no spread)" if r.spread_warning else ""
        lines.append(
            f"| {r.symbol} | {r.bars} | {r.signals} | {r.oos_decided} | {_pct(r.oos_win_rate)} | {ci} | "
            f"{_p(r.p_value)} | {_p(r.p_adjusted)} | {wf} | {r.parity} | {r.verdict}{spread} |"
        )
    for r in s.rows:
        if r.status == "failed":
            lines += ["", f"**{r.symbol} was not run:** {r.error}"]
    if s.pooled is not None and s.pooled.win_rate is not None:
        pooled = s.pooled
        lines += [
            "",
            "## Pooled out-of-sample (indicative only)",
            "",
            f"- {pooled.instruments} instrument(s): {pooled.wins} wins and {pooled.losses} losses, win "
            f"rate {_pct(pooled.win_rate)} ({s.confidence:.0%} CI {_pct(pooled.ci_low)}-{_pct(pooled.ci_high)}) against "
            f"a break-even of {_pct(pooled.break_even)}",
            f"- {pooled.note}",
        ]
    lines += [
        "",
        "## Reports and data",
        "",
        "| Instrument | Report | Data file | Data SHA-256 | Result fingerprint |",
        "|---|---|---|---|---|",
    ]
    for r in s.rows:
        report = "-" if r.json_file is None else f"`{r.json_file}`, `{r.md_file}`"
        sha = "-" if r.source_sha256 is None else f"`{r.source_sha256}`"
        fingerprint = "-" if r.result_sha256 is None else f"`{r.result_sha256}`"
        lines.append(f"| {r.symbol} | {report} | `{r.source}` | {sha} | {fingerprint} |")
    lines += [
        "",
        "Each per-instrument report holds the full evidence: data quality, assumptions, partitions, "
        "walk-forward, sensitivity, the live-window parity check and its provenance.",
        "",
    ]
    return "\n".join(lines)


def batch_to_dict(summary: BatchSummary) -> dict[str, Any]:
    out = jsonable(summary)
    if not isinstance(out, dict):  # pragma: no cover - a dataclass always maps to a dict
        raise TypeError("batch summary did not serialise to an object")
    return out


def save_batch_json(summary: BatchSummary, path: str | Path) -> None:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(batch_to_dict(summary), indent=2, allow_nan=False), encoding="utf-8")
