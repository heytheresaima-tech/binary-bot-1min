"""What a report says about its own inputs (audit findings F4, F5 and F10 as seen from the report).

Runs a handful of small backtests once (module scope) and checks provenance and fingerprints, the
spread handling end to end, the parity section and the rendered text. The pure functions behind them
are unit-tested at the top.
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import scipy

import binary_bot
from binary_bot.backtesting.analysis import NO_SPREAD_LABEL
from binary_bot.backtesting.config import BacktestConfig, WalkForwardConfig
from binary_bot.backtesting.data import (
    candles_digest,
    file_digest,
    load_candles_csv,
    save_candles_csv,
)
from binary_bot.backtesting.provenance import (
    FINGERPRINT_KEYS,
    SETTINGS_SECTIONS,
    SIGNIFICANT_DIGITS,
    Provenance,
    build_provenance,
    canonical,
    config_snapshot,
    digest_of,
    result_fingerprint,
    settings_snapshot,
)
from binary_bot.backtesting.report import REPORT_SCHEMA, render_markdown
from binary_bot.backtesting.runner import run_backtest
from binary_bot.backtesting.types import DataSummary
from binary_bot.configuration.settings import AppSettings
from fixtures.backtest_data import ar1_series

SETTINGS = AppSettings()


def config(**kw) -> BacktestConfig:  # type: ignore[no-untyped-def]
    base = {
        "walk_forward": WalkForwardConfig(train_bars=2500, test_bars=1000),
        "min_trades_conclusive": 100,
        "min_segment_trades": 20,
        "causality_checks": 5,
    }
    base.update(kw)
    return BacktestConfig(**base)


# ------------------------------------------------------------------------------ pure functions


def test_canonical_rounds_floats_and_keeps_everything_else() -> None:
    assert SIGNIFICANT_DIGITS == 9
    assert canonical(1.0000000001) == canonical(1.0000000002) == 1.0
    assert canonical(1.00000001) != canonical(1.00000002)
    assert canonical(123456.789012345678) == 123456.789
    assert canonical(0.1 + 0.2) == 0.3
    assert canonical(True) is True and canonical(7) == 7 and canonical("x") == "x"
    assert canonical(None) is None
    assert (
        canonical(math.nan) is None and canonical(math.inf) is None and canonical(-math.inf) is None
    )
    assert canonical({"b": [1.5, (2, 3.25)], "a": None}) == {"b": [1.5, [2, 3.25]], "a": None}
    with pytest.raises(TypeError, match="cannot fingerprint a set"):
        canonical({1, 2})


def test_digest_ignores_key_order_and_last_digit_noise_but_not_real_changes() -> None:
    a = digest_of({"x": 1.0000000001, "y": [1, 2], "z": {"p": "q"}})
    assert a == digest_of({"z": {"p": "q"}, "y": [1, 2], "x": 1.0000000002})
    assert len(a) == 64 and int(a, 16) >= 0
    assert a != digest_of({"x": 1.0000001, "y": [1, 2], "z": {"p": "q"}})
    assert a != digest_of({"x": 1.0000000001, "y": [2, 1], "z": {"p": "q"}})
    assert digest_of({"a": 1}) == hashlib.sha256(b'{"a":1}').hexdigest()  # the exact encoding


def test_the_settings_snapshot_holds_only_what_changes_a_backtest() -> None:
    snapshot = settings_snapshot(SETTINGS)
    assert set(SETTINGS_SECTIONS) == {"features", "regime", "strategies", "filters", "settlement"}
    assert set(snapshot) == {*SETTINGS_SECTIONS, "live_window_bars"}
    assert snapshot["live_window_bars"] == SETTINGS.market.history_bars == 2000
    for private in ("terminal", "ui", "logging", "data", "market"):
        assert private not in snapshot  # no paths, no window layout
    tweaked = SETTINGS.model_copy(
        update={"settlement": SETTINGS.settlement.model_copy(update={"payout_ratio": 0.9})}
    )
    assert digest_of(settings_snapshot(tweaked)) != digest_of(snapshot)


def test_the_snapshot_records_the_live_window_actually_configured() -> None:
    other = SETTINGS.model_copy(
        update={"market": SETTINGS.market.model_copy(update={"history_bars": 900})}
    )
    assert settings_snapshot(other)["live_window_bars"] == 900


def test_the_config_snapshot_leaves_out_the_label_only() -> None:
    plain = config_snapshot(config())
    assert "label" not in plain and plain["seed"] == 12345 and plain["family_size"] == 1
    assert config_snapshot(config(label="a")) == config_snapshot(config(label="b")) == plain
    assert config_snapshot(config(seed=1)) != plain


def test_the_result_fingerprint_reads_only_the_allow_listed_entries() -> None:
    prov = Provenance(
        "v", "p", "n", "s", "src", "", 0, 3, 0, 120, "c" * 64, 0, "s" * 64, "g" * 64, {}
    )
    report = {key: {"value": i} for i, key in enumerate(FINGERPRINT_KEYS)}
    base = result_fingerprint(report, prov)
    assert len(base) == 64
    # entries outside the allow-list never matter
    noisy = {**report, "generated_at_utc": "2026-12-08T00:00:00Z", "label": "x", "provenance": {}}
    assert result_fingerprint(noisy, prov) == base
    # every listed entry does, and so does the identity of data, settings and configuration
    for key in FINGERPRINT_KEYS:
        assert result_fingerprint({**report, key: {"value": "changed"}}, prov) != base, key
    for field in ("candles_sha256", "settings_sha256", "config_sha256"):
        assert result_fingerprint(report, replace(prov, **{field: "z" * 64})) != base, field
    # runtime details are not part of a result
    other_runtime = replace(prov, python_version="9", numpy_version="9", scipy_version="9")
    assert result_fingerprint(report, other_runtime) == base
    assert result_fingerprint(report, replace(prov, result_sha256="anything")) == base


def test_build_provenance_describes_the_candles_that_were_evaluated() -> None:
    series = ar1_series(500, 0.1, seed=2)
    data = DataSummary(900, 0, 1, 0.5, 0, 0, 0, 0, 0, 1e-5, "eurusd.csv", 900, "f" * 64, 4321)
    prov = build_provenance(
        data=data, evaluated=series, spread_filled_bars=7, settings=SETTINGS, cfg=config()
    )
    assert prov.software_version == binary_bot.__version__
    assert prov.python_version == platform.python_version()
    assert prov.numpy_version == np.__version__ and prov.scipy_version == scipy.__version__
    assert (prov.source, prov.source_sha256, prov.source_bytes) == ("eurusd.csv", "f" * 64, 4321)
    assert prov.evaluated_bars == 500
    assert prov.evaluated_first_server_time == int(series.time[0])
    assert prov.evaluated_last_server_time == int(series.time[-1])
    assert prov.candles_sha256 == candles_digest(series) and prov.spread_filled_bars == 7
    assert prov.result_sha256 == ""  # only known once the report is complete
    single = build_provenance(
        data=data,
        evaluated=series.slice(7, 8),
        spread_filled_bars=0,
        settings=SETTINGS,
        cfg=config(),
    )
    assert single.evaluated_bars == 1
    assert (
        single.evaluated_first_server_time
        == single.evaluated_last_server_time
        == int(series.time[7])
    )
    unnamed = build_provenance(
        data=replace(data, source=""),
        evaluated=series.slice(0, 0),
        spread_filled_bars=0,
        settings=SETTINGS,
        cfg=config(),
    )
    assert unnamed.source == "in-memory" and unnamed.evaluated_bars == 0
    assert (
        unnamed.evaluated_first_server_time is None and unnamed.evaluated_last_server_time is None
    )


# ---------------------------------------------------------------------------- whole reports

SERIES = ar1_series(4000, 0.3, seed=11)  # spread 3 points on every bar
NO_SPREAD = ar1_series(4000, 0.3, seed=11, spread_points=0.0)
WIDE_SPREAD = ar1_series(4000, 0.3, seed=11, spread_points=30.0)


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    folder = tmp_path_factory.mktemp("provenance")
    path = folder / "eurusd.csv"
    save_candles_csv(path, SERIES)
    loaded = load_candles_csv(path)
    run = lambda m1, cfg, settings=SETTINGS: run_backtest(  # noqa: E731
        m1, settings, cfg, data=loaded.summary
    )
    payout9 = SETTINGS.model_copy(
        update={"settlement": SETTINGS.settlement.model_copy(update={"payout_ratio": 0.9})}
    )
    return SimpleNamespace(
        path=path,
        loaded=loaded,
        base=run(loaded.candles, config(label="first")),
        renamed=run(loaded.candles, config(label="second")),
        other_seed=run(loaded.candles, config(seed=7)),
        other_settings=run(loaded.candles, config(), payout9),
        tail=run(loaded.candles, config(max_bars=1500)),
        no_spread=run_backtest(NO_SPREAD, SETTINGS, config()),
        assumed=run_backtest(NO_SPREAD, SETTINGS, config(assumed_spread_points=30.0)),
        recorded_wide=run_backtest(WIDE_SPREAD, SETTINGS, config()),
        family=run(loaded.candles, config(family_size=5)),
    )


def test_a_report_records_where_it_came_from(runs: SimpleNamespace) -> None:
    report = runs.base
    p = report.provenance
    assert report.schema == REPORT_SCHEMA == 2
    assert p.software_version == binary_bot.__version__
    assert p.python_version == platform.python_version()
    assert p.source == "eurusd.csv"  # the name only, never a folder
    digest, size = file_digest(runs.path)
    assert (p.source_sha256, p.source_bytes) == (digest, size)
    assert p.candles_sha256 == candles_digest(runs.loaded.candles)
    assert p.evaluated_bars == 4000 and p.spread_filled_bars == 0
    assert (p.evaluated_first_server_time, p.evaluated_last_server_time) == (
        int(SERIES.time[0]),
        int(SERIES.time[-1]),
    )
    assert p.settings_sha256 == digest_of(settings_snapshot(SETTINGS))
    assert p.config_sha256 == digest_of(config_snapshot(config()))
    assert len(p.result_sha256) == 64
    assert set(p.settings) == {*SETTINGS_SECTIONS, "live_window_bars"}


def test_the_serialised_report_carries_the_provenance_and_no_local_paths(
    runs: SimpleNamespace, tmp_path: Path
) -> None:
    out = tmp_path / "r.json"
    runs.base.save_json(out)
    text = out.read_text(encoding="utf-8")
    saved = json.loads(text)
    assert saved["schema"] == 2
    assert saved["provenance"]["result_sha256"] == runs.base.provenance.result_sha256
    assert saved["provenance"]["source_sha256"] == runs.base.provenance.source_sha256
    assert saved["parity"]["window_bars"] == 2000
    assert str(runs.path.parent) not in text  # no folder, user name or machine layout
    # the fingerprint can be recomputed from the saved file alone
    assert result_fingerprint(saved, runs.base.provenance) == saved["provenance"]["result_sha256"]


def test_the_same_inputs_give_the_same_fingerprint_whatever_the_label(
    runs: SimpleNamespace,
) -> None:
    assert runs.base.label == "first" and runs.renamed.label == "second"
    assert runs.renamed.provenance.result_sha256 == runs.base.provenance.result_sha256
    assert runs.renamed.provenance.config_sha256 == runs.base.provenance.config_sha256
    assert runs.renamed.overall == runs.base.overall and runs.renamed.verdict == runs.base.verdict


def test_any_change_of_seed_settings_or_data_changes_the_fingerprint(runs: SimpleNamespace) -> None:
    base = runs.base.provenance
    assert runs.other_seed.provenance.config_sha256 != base.config_sha256
    assert runs.other_seed.provenance.result_sha256 != base.result_sha256
    assert runs.other_settings.provenance.settings_sha256 != base.settings_sha256
    assert runs.other_settings.provenance.result_sha256 != base.result_sha256
    assert runs.no_spread.provenance.candles_sha256 != base.candles_sha256  # one column differs
    assert runs.no_spread.provenance.result_sha256 != base.result_sha256


def test_the_evaluated_window_is_recorded_separately_from_the_file(runs: SimpleNamespace) -> None:
    p = runs.tail.provenance
    assert p.evaluated_bars == 1500 and runs.tail.data.bars == 4000  # the file summary is unchanged
    assert p.evaluated_first_server_time == int(SERIES.time[2500])
    assert p.evaluated_last_server_time == int(SERIES.time[-1])
    assert p.candles_sha256 == candles_digest(SERIES.tail(1500))
    assert p.source_sha256 == runs.base.provenance.source_sha256  # still the whole file's hash
    text = render_markdown(runs.tail)
    assert f"evaluated: 1500 bars ({int(SERIES.time[2500])} - {int(SERIES.time[-1])})" in text


# ------------------------------------------------------------------------- spread (F5)


def test_data_with_a_spread_raises_no_spread_warning(runs: SimpleNamespace) -> None:
    assert not any(w.startswith("SPREAD") for w in runs.base.warnings)
    assert runs.base.sensitivity[1].scenario == "bar spread charged against the trader"
    assert runs.base.assumptions["spread_filter"].startswith("each bar's recorded spread")


def test_data_without_a_spread_says_so_loudly_and_labels_the_spread_scenario(
    runs: SimpleNamespace,
) -> None:
    report = runs.no_spread
    (warning,) = [w for w in report.warnings if w.startswith("SPREAD")]
    assert warning.startswith(
        "SPREAD: The data carries no spread (every value is 0 or missing), so the live spread filter "
        "could not be applied and this run describes a looser filter than the application uses."
    )
    assert (
        report.sensitivity[1].scenario
        == NO_SPREAD_LABEL
        == (
            "bar spread charged against the trader (not measurable: the data has no spread, "
            "so this row repeats the first)"
        )
    )
    assert (
        report.sensitivity[1].stats == report.sensitivity[0].stats
    )  # and it really does repeat it
    assert report.provenance.spread_filled_bars == 0
    text = render_markdown(report)
    assert "spread recorded on 0 of 4000 bars" in text and warning in text


def test_an_assumed_spread_acts_exactly_like_a_recorded_one_and_is_declared(
    runs: SimpleNamespace,
) -> None:
    assumed, recorded, bare = runs.assumed, runs.recorded_wide, runs.no_spread
    assert bare.simulation.signals > 100 and assumed.simulation.signals == 0  # the filter now bites
    assert assumed.simulation == recorded.simulation  # same rejections, same signals
    assert assumed.overall == recorded.overall and assumed.verdict == recorded.verdict
    assert assumed.provenance.spread_filled_bars == 4000
    assert assumed.provenance.candles_sha256 != recorded.provenance.candles_sha256  # inputs differ
    assert assumed.sensitivity[1].scenario == "bar spread charged against the trader"
    (warning,) = [w for w in assumed.warnings if w.startswith("SPREAD")]
    assert "the spread filter uses an assumed 30 points on every bar without one" in warning
    assert assumed.assumptions["spread_filter"] == (
        "bars without a recorded spread are given 30 points, an assumption, for the spread filter "
        "and for any spread charged at settlement"
    )
    assert assumed.data.bars_with_spread == 0  # the summary counts what the data recorded
    assert (
        "spread recorded on 0 of 4000 bars; an assumed 30 points stands in for the other 4000"
        in render_markdown(assumed)
    )
    assert not any(w.startswith("SPREAD") for w in recorded.warnings)


# --------------------------------------------------------------- multiple comparisons


def test_the_declared_family_size_is_stated_in_the_assumptions(runs: SimpleNamespace) -> None:
    assert runs.base.assumptions["multiple_comparisons"].startswith(
        "none declared (a single hypothesis)"
    )
    assert runs.family.assumptions["multiple_comparisons"] == (
        "5 hypotheses declared; a CANDIDATE verdict needs p < 0.0100 (Bonferroni: 0.05 / 5)"
    )
    assert runs.family.provenance.config_sha256 != runs.base.provenance.config_sha256
    assert runs.family.overall == runs.base.overall  # the statistics themselves are unchanged


# ------------------------------------------------------------------------------- parity


def test_the_report_carries_the_parity_result(runs: SimpleNamespace) -> None:
    par = runs.base.parity
    assert par.window_bars == SETTINGS.market.history_bars
    assert par.signal_bars_checked == 50 and par.other_bars_checked == 50
    assert par.passed and par.differences == 0
    assert not any(w.startswith("LIVE-WINDOW") for w in runs.base.warnings)
    text = render_markdown(runs.base)
    assert "## Live-window parity (does the application decide like this backtest?)" in text
    assert par.note in text


def test_a_series_shorter_than_the_live_window_reports_that_nothing_was_compared() -> None:
    short = run_backtest(
        ar1_series(1600, 0.3, seed=3),
        SETTINGS,
        config(walk_forward=WalkForwardConfig(enabled=False)),
    )
    assert short.parity.checked == 0 and not short.parity.passed
    assert short.parity.note.startswith("not measured: the evaluated series has no decision bar")
    assert not any(w.startswith("LIVE-WINDOW") for w in short.warnings)  # nothing to warn about


def test_the_runner_hands_the_parity_check_the_run_s_own_window_seed_and_signal_bars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from binary_bot.backtesting import runner
    from binary_bot.backtesting.parity import not_run

    seen: dict[str, object] = {}

    def spy(simulator, m1, mf, signal_indices, **kwargs):  # type: ignore[no-untyped-def]
        seen.update(kwargs, signal_indices=list(signal_indices), bars=len(m1))
        return not_run(kwargs["window"], "spied")

    monkeypatch.setattr(runner, "verify_window_parity", spy)
    settings = SETTINGS.model_copy(
        update={"market": SETTINGS.market.model_copy(update={"history_bars": 900})}
    )
    report = run_backtest(
        ar1_series(1600, 0.3, seed=3),
        settings,
        config(seed=77, parity_checks=13, walk_forward=WalkForwardConfig(enabled=False)),
    )
    assert report.parity.note == "not measured: spied"
    assert seen["window"] == 900 and seen["seed"] == 77 and seen["per_group"] == 13
    assert (
        seen["first"] == report.simulation.first_index
        and seen["last"] == report.simulation.last_index
    )
    assert seen["bars"] == 1600
    signal_bars = seen["signal_indices"]
    assert isinstance(signal_bars, list) and len(signal_bars) == report.simulation.signals > 0
    assert signal_bars == sorted(signal_bars)


def test_the_runner_hands_the_verdict_the_declared_family_and_the_spread_gap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from binary_bot.backtesting import runner

    calls: list[dict[str, object]] = []

    def spy(oos, wf, confidence=0.95, **kwargs):  # type: ignore[no-untyped-def]
        calls.append({"confidence": confidence, **kwargs})
        return "SPIED", "detail"

    monkeypatch.setattr(runner, "derive_verdict", spy)
    short = {"walk_forward": WalkForwardConfig(enabled=False)}
    with_spread = ar1_series(1600, 0.3, seed=3)
    without = ar1_series(1600, 0.3, seed=3, spread_points=0.0)
    run_backtest(with_spread, SETTINGS, config(family_size=4, confidence=0.9, **short))
    run_backtest(without, SETTINGS, config(**short))
    run_backtest(without, SETTINGS, config(assumed_spread_points=3.0, **short))
    assert calls == [
        {"confidence": 0.9, "family_size": 4, "spread_unfiltered": False},  # a spread is recorded
        {"confidence": 0.95, "family_size": 1, "spread_unfiltered": True},  # none, nothing assumed
        {"confidence": 0.95, "family_size": 1, "spread_unfiltered": False},  # none, but declared
    ]


@pytest.mark.slow
def test_a_candidate_is_withdrawn_when_the_spread_is_missing_and_restored_when_it_is_assumed() -> (
    None
):
    wf = WalkForwardConfig(train_bars=2500, test_bars=1000)
    recorded = run_backtest(ar1_series(12000, 0.30, seed=7), SETTINGS, config(walk_forward=wf))
    assert recorded.verdict.startswith("CANDIDATE EDGE")  # the planted effect is found
    missing = run_backtest(
        ar1_series(12000, 0.30, seed=7, spread_points=0.0), SETTINGS, config(walk_forward=wf)
    )
    assert missing.overall == recorded.overall  # the same signals and outcomes ...
    assert missing.verdict == (  # ... but the claim is withdrawn, with the reason
        "NO DETECTABLE EDGE - the out-of-sample partition looked favourable but the data has no "
        "usable spread, so the live spread filter was not applied (see the warnings)"
    )
    assert any(w.startswith("SPREAD: The data carries no spread") for w in missing.warnings)
    declared = run_backtest(
        ar1_series(12000, 0.30, seed=7, spread_points=0.0),
        SETTINGS,
        config(walk_forward=wf, assumed_spread_points=3.0),
    )
    assert declared.verdict.startswith("CANDIDATE EDGE")  # an explicit, reported assumption
    assert any("an assumed 3 points" in w for w in declared.warnings)


# ------------------------------------------------------------------------------ rendering


def test_the_data_section_counts_recorded_and_assumed_spreads_separately(
    runs: SimpleNamespace,
) -> None:
    partial = replace(
        runs.base,
        data=replace(runs.base.data, bars_with_spread=3993),
        provenance=replace(runs.base.provenance, spread_filled_bars=7),
        config={**runs.base.config, "assumed_spread_points": 12.5},
    )
    assert (
        "- spread recorded on 3993 of 4000 bars; an assumed 12.5 points stands in for the other 7"
        in render_markdown(partial)
    )
    assert "- spread recorded on 4000 of 4000 bars\n" in render_markdown(runs.base)


def test_the_parity_examples_are_listed_under_the_note(runs: SimpleNamespace) -> None:
    shown = replace(
        runs.base,
        parity=replace(
            runs.base.parity, examples=("2027-01-15 08:00: first", "2027-01-15 09:00: second")
        ),
    )
    text = render_markdown(shown)
    assert (
        f"{runs.base.parity.note}\n- 2027-01-15 08:00: first\n- 2027-01-15 09:00: second\n\n## Provenance"
        in text
    )


def test_the_markdown_ends_with_the_provenance_block(runs: SimpleNamespace) -> None:
    text = render_markdown(runs.base)
    p = runs.base.provenance
    block = text[text.index("## Provenance") :]
    assert (
        f"- software {p.software_version}; Python {p.python_version}; NumPy {p.numpy_version}"
        in block
    )
    assert (
        f"- data source `eurusd.csv`: SHA-256 `{p.source_sha256}` ({p.source_bytes} bytes)" in block
    )
    assert f"candles SHA-256 `{p.candles_sha256}`" in block
    assert (
        f"settings SHA-256 `{p.settings_sha256}`; configuration SHA-256 `{p.config_sha256}`"
        in block
    )
    assert f"**result fingerprint `{p.result_sha256}`**" in block
    assert text.index("## Live-window parity") < text.index("## Provenance")
    in_memory = render_markdown(
        run_backtest(
            ar1_series(1600, 0.0, seed=3),
            SETTINGS,
            config(walk_forward=WalkForwardConfig(enabled=False)),
        )
    )
    assert "- data source `in-memory`\n" in in_memory  # no file, so no file hash is invented
