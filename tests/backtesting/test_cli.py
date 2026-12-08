from __future__ import annotations

import json
from pathlib import Path

import pytest

from binary_bot.backtesting.cli import build_parser, main
from binary_bot.backtesting.data import save_candles_csv
from binary_bot.configuration.settings import AppSettings, SettingsStore
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from binary_bot.infrastructure.database.repositories import ReportRepository
from fixtures.backtest_data import ar1_series


@pytest.fixture
def csv_file(tmp_path: Path) -> Path:
    path = tmp_path / "eurusd_m1.csv"
    save_candles_csv(path, ar1_series(1600, 0.0, seed=3))
    return path


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "appdata"
    monkeypatch.setenv("BINARY_BOT_DATA_DIR", str(data))
    return data


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


BASE = ("--max-bars", "1600")


def test_full_run_prints_a_proxy_labelled_report_and_writes_files(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "reports"
    code, out, err = run(
        capsys, "--csv", str(csv_file), "--out", str(out_dir), "--label", "cli test", *BASE
    )
    assert code == 0
    assert "PROXY BACKTEST" in out and "## Verdict" in out and "cli test" in out
    assert (
        "report written to" in err and "[simulation" in err
    )  # progress goes to stderr, not stdout
    (json_file,) = out_dir.glob("backtest_EURUSD_*.json")
    (md_file,) = out_dir.glob("backtest_EURUSD_*.md")
    data = json.loads(json_file.read_text(encoding="utf-8"))
    assert data["label"] == "cli test" and data["banner"].startswith("PROXY BACKTEST")
    assert md_file.read_text(encoding="utf-8").startswith("# Backtest report - EURUSD")


def test_quiet_mode_prints_one_verdict_line(
    csv_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "--csv", str(csv_file), "--quiet", *BASE)
    assert code == 0 and len(out.strip().splitlines()) == 1 and "Out-of-sample" in out
    assert "[" not in err  # no progress bar


def test_settlement_assumptions_can_be_overridden_from_the_command_line(
    csv_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run(
        capsys, "--csv", str(csv_file), "--payout", "0.9", "--spread-mode", "fixed_points",
        "--fixed-spread-points", "4", "--slippage-points", "1", "--tie-rule", "loss", "--latency-ms", "450",
        "--seed", "7", "--quiet", *BASE,
    )  # fmt: skip
    assert code == 0 and "break-even of 52.6%" in out  # 1 / 1.9
    code, out, _ = run(
        capsys, "--csv", str(csv_file), "--payout", "0.9", "--spread-mode", "fixed_points",
        "--fixed-spread-points", "4", "--tie-rule", "loss", *BASE,
    )  # fmt: skip
    assert "a fixed 4 points is added against the trader" in out and "counted as a loss" in out
    assert "assumed 90% net profit" in out and "constant 450 ms" not in out


def test_config_file_is_validated_and_applied(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = tmp_path / "bt.json"
    good.write_text(
        json.dumps({"simulated_latency_ms": 777, "walk_forward": {"enabled": False}}),
        encoding="utf-8",
    )
    code, out, _ = run(capsys, "--csv", str(csv_file), "--config", str(good), *BASE)
    assert code == 0 and "constant 777 ms" in out and "## Walk-forward" not in out
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"surrogates": 10_000}), encoding="utf-8")
    code, out, err = run(capsys, "--csv", str(csv_file), "--config", str(bad), *BASE)
    assert code == 2 and out == "" and "surrogates" in err
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert run(capsys, "--csv", str(csv_file), "--config", str(broken))[0] == 2


def test_custom_app_settings_file_is_used(
    csv_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = AppSettings.model_validate(
        {"filters": {"min_quality_single": 0.9, "min_quality_multi": 0.9}}
    )
    path = tmp_path / "custom.json"
    SettingsStore(path).save(settings)
    code, out, _ = run(capsys, "--csv", str(csv_file), "--settings", str(path), *BASE)
    assert code == 0 and "configured publication thresholds 0.90 (one strategy) / 0.90" in out


def test_report_can_be_stored_in_the_app_database(
    csv_file: Path, isolated_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run(
        capsys, "--csv", str(csv_file), "--store", "--quiet", "--label", "stored", *BASE
    )
    assert code == 0 and "stored in the app database as report #1" in err
    db = Database(isolated_data_dir / "binary_bot.sqlite3")
    try:
        apply_migrations(db)
        (row,) = ReportRepository(db).latest("backtest")
    finally:
        db.close()
    assert row["label"] == "stored" and row["symbols"] == ["EURUSD"]
    assert row["report"]["banner"].startswith("PROXY") and row["assumptions"]["model"].startswith(
        "proxy"
    )


@pytest.mark.parametrize(
    ("make", "needle"),
    [
        (lambda tmp: tmp / "missing.csv", "not found"),
        (lambda tmp: _write(tmp / "empty.csv", ""), "empty"),
        (
            lambda tmp: _write(
                tmp / "short.csv", "time,open,high,low,close\n1800000000,1,2,0.5,1.5\n"
            ),
            "not enough",
        ),
    ],
)
def test_bad_input_fails_with_exit_code_2_and_a_clear_message(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    make,
    needle: str,  # type: ignore[no-untyped-def]
) -> None:
    code, out, err = run(capsys, "--csv", str(make(tmp_path)))
    assert code == 2 and out == "" and needle in err
    assert err.rstrip().splitlines()[-1].startswith("error:")  # data warnings may come first


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_data_warnings_are_shown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    series = ar1_series(1600, 0.0, seed=3)
    path = tmp_path / "dirty.csv"
    save_candles_csv(path, series)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("garbage,1,2,3,4\n")
    code, _, err = run(capsys, "--csv", str(path), "--quiet", *BASE)
    assert code == 0 and "data warning: 1 unreadable row(s) skipped" in err


def test_parser_requires_a_csv_and_has_sane_defaults() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])
    args = parser.parse_args(["--csv", "x.csv"])
    assert args.symbol is None and args.store is False and args.quiet is False  # EURUSD if unset
    assert args.payout is None and args.spread_mode is None and args.surrogates is None
