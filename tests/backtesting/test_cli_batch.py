"""The command line for several instruments at once, and for checking data before a long run."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from binary_bot.backtesting.cli import main, parse_pairs
from binary_bot.backtesting.data import save_candles_csv
from binary_bot.infrastructure.database.database import Database
from binary_bot.infrastructure.database.migrations import apply_migrations
from binary_bot.infrastructure.database.repositories import ReportRepository
from fixtures.backtest_data import ar1_series


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "appdata"
    monkeypatch.setenv("BINARY_BOT_DATA_DIR", str(data))
    return data


def write_csv(folder: Path, name: str, *, seed: int = 3, spread: float = 3.0) -> Path:
    path = folder / name
    save_candles_csv(path, ar1_series(1000, 0.0, seed=seed, spread_points=spread))
    return path


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def two(tmp_path: Path) -> tuple[Path, Path]:
    return write_csv(tmp_path, "eurusd.csv", seed=1), write_csv(tmp_path, "gbpusd.csv", seed=2)


# ---------------------------------------------------------------------------- parsing


def test_pair_options_are_split_normalised_and_returned_in_order() -> None:
    assert parse_pairs(["eurusd=a.csv", " GBPUSD = b.csv "]) == [
        ("EURUSD", Path("a.csv")),
        ("GBPUSD", Path("b.csv")),
    ]
    assert parse_pairs([]) == []


def test_a_pair_path_may_hold_drive_letters_backslashes_and_equals_signs() -> None:
    ((symbol, path),) = parse_pairs([r"USDJPY=C:\data\m1=2025\usdjpy.csv"])
    assert symbol == "USDJPY" and str(path) == r"C:\data\m1=2025\usdjpy.csv"


@pytest.mark.parametrize(
    ("specs", "message"),
    [
        (["EURUSD"], "--pair expects SYMBOL=FILE, got 'EURUSD'"),
        (["=a.csv"], "--pair expects SYMBOL=FILE, got '=a.csv'"),
        (["EURUSD="], "--pair expects SYMBOL=FILE, got 'EURUSD='"),
        (["EURUSD=  "], "--pair expects SYMBOL=FILE, got 'EURUSD=  '"),
        (["EURGBP=a.csv"], "--pair EURGBP: not a supported instrument; use one of EURUSD, GBPUSD"),
        (["EURUSD=a.csv", "eurusd=b.csv"], "--pair EURUSD is given twice"),
    ],
)
def test_a_wrong_pair_option_is_explained(specs: list[str], message: str) -> None:
    with pytest.raises(ValueError) as err:
        parse_pairs(specs)
    assert str(err.value).startswith(message)


def test_csv_and_pair_exclude_each_other_and_one_of_them_is_required(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for argv in (["--csv", "a.csv", "--pair", "EURUSD=a.csv"], []):
        with pytest.raises(SystemExit) as stop:
            main(argv)
        assert stop.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_symbol_belongs_to_csv_and_is_refused_with_pair(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--pair", "EURUSD=a.csv", "--symbol", "EURUSD"])
    assert stop.value.code == 2
    assert "--symbol names the instrument of --csv; with --pair write SYMBOL=FILE" in (
        capsys.readouterr().err
    )


def test_a_wrong_pair_option_ends_the_command_before_anything_runs(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["--pair", "EURUSD=a.csv", "--pair", "NOPE=b.csv", "--out", str(tmp_path / "o")])
    assert stop.value.code == 2
    assert "--pair NOPE: not a supported instrument" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


# ------------------------------------------------------------------------------ a batch


def stamp_of(name: str) -> str:
    match = re.search(r"_(\d{8}T\d{6}Z)\.(json|md)$", name)
    assert match, name
    return match.group(1)


def test_a_batch_writes_one_report_per_instrument_and_one_summary(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, gbp = two
    out_dir = tmp_path / "reports"
    code, out, err = run(
        capsys, "--pair", f"EURUSD={eur}", "--pair", f"GBPUSD={gbp}", "--out", str(out_dir)
    )
    assert code == 0
    names = sorted(p.name for p in out_dir.iterdir())
    assert len(names) == 6 and len({stamp_of(n) for n in names}) == 1  # one stamp for the batch
    for stem in ("backtest_EURUSD", "backtest_GBPUSD", "backtest_batch"):
        assert sum(n.startswith(stem) for n in names) == 2  # a .json and a .md
    # the summary on screen and on disk
    assert out.startswith("# Backtest batch - 2 instrument(s)")
    summary_md = next(out_dir.glob("backtest_batch_*.md")).read_text(encoding="utf-8")
    assert summary_md.rstrip() == out.rstrip()
    batch = json.loads(next(out_dir.glob("backtest_batch_*.json")).read_text(encoding="utf-8"))
    assert batch["family_size"] == 2 and batch["failed"] == []
    assert [r["symbol"] for r in batch["rows"]] == ["EURUSD", "GBPUSD"]
    for row in batch["rows"]:
        assert (out_dir / row["json_file"]).is_file() and (out_dir / row["md_file"]).is_file()
    # every instrument is judged against the family of two
    eur_report = json.loads((out_dir / batch["rows"][0]["json_file"]).read_text(encoding="utf-8"))
    assert eur_report["symbol"] == "EURUSD" and eur_report["config"]["family_size"] == 2
    assert eur_report["assumptions"]["multiple_comparisons"].startswith("2 hypotheses declared")
    assert batch["rows"][0]["result_sha256"] == eur_report["provenance"]["result_sha256"]
    assert "[1/2] EURUSD: eurusd.csv" in err and "[2/2] GBPUSD: gbpusd.csv" in err
    assert f"batch summary written to {out_dir / ('backtest_batch_' + stamp_of(names[0]))}" in err
    assert "[simulation" in err  # progress, with the instrument's name in front
    assert "EURUSD [simulation" in err and "GBPUSD [simulation" in err


def test_the_stamp_in_every_file_name_is_the_clock_at_the_start_of_the_run(
    two: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from datetime import UTC, datetime

    from binary_bot.backtesting import cli

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def]
            return datetime(2027, 3, 4, 5, 6, 7, tzinfo=tz or UTC)

    monkeypatch.setattr(cli, "datetime", Clock)
    eur, gbp = two
    out_dir = tmp_path / "r"
    run(
        capsys,
        "--pair",
        f"EURUSD={eur}",
        "--pair",
        f"GBPUSD={gbp}",
        "--out",
        str(out_dir),
        "--quiet",
    )
    assert sorted(p.name for p in out_dir.iterdir()) == [
        f"backtest_{name}_20270304T050607Z.{ext}"
        for name in ("EURUSD", "GBPUSD", "batch")
        for ext in ("json", "md")
    ]


def test_one_instrument_failing_does_not_stop_the_others(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _, gbp = two
    tiny = tmp_path / "tiny.csv"
    tiny.write_text("time,open,high,low,close\n1800000000,1,2,0.5,1.5\n", encoding="utf-8")
    out_dir = tmp_path / "reports"
    code, out, err = run(
        capsys,
        "--pair", f"EURUSD={tmp_path / 'missing.csv'}",
        "--pair", f"GBPUSD={gbp}",
        "--pair", f"USDJPY={tiny}",
        "--out", str(out_dir),
    )  # fmt: skip
    assert code == 2
    names = sorted(p.name for p in out_dir.iterdir())
    assert [n for n in names if n.startswith("backtest_GBPUSD")] != []  # the good one ran
    assert not [n for n in names if n.startswith(("backtest_EURUSD", "backtest_USDJPY"))]
    batch = json.loads(next(out_dir.glob("backtest_batch_*.json")).read_text(encoding="utf-8"))
    assert batch["failed"] == ["EURUSD", "USDJPY"] and batch["family_size"] == 3
    assert "file not found" in batch["rows"][0]["error"]
    assert "not enough" in batch["rows"][2]["error"]
    assert "**EURUSD was not run:** file not found" in out
    assert "**USDJPY was not run:** " in out and "| **not run** |" in out
    assert "error (EURUSD): file not found" in err and "error (USDJPY): " in err
    assert "2 could not be run: EURUSD, USDJPY." in out


def test_when_every_instrument_fails_the_summary_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    code, out, _ = run(
        capsys,
        "--pair",
        f"EURUSD={tmp_path / 'x.csv'}",
        "--config",
        str(bad),
        "--out",
        str(tmp_path / "o"),
    )
    assert code == 2 and "No data set could be run." in out


def test_an_output_folder_that_cannot_be_made_ends_the_batch_before_it_starts(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, _ = two
    in_the_way = tmp_path / "a-file"
    in_the_way.write_text("not a folder", encoding="utf-8")
    code, out, err = run(capsys, "--pair", f"EURUSD={eur}", "--out", str(in_the_way / "reports"))
    assert code == 2 and out == "" and err.startswith("error: ")
    assert "[1/1]" not in err  # nothing was started


def test_a_quiet_batch_with_a_failing_instrument_still_names_it(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, _ = two
    code, out, err = run(
        capsys, "--pair", f"EURUSD={eur}", "--pair", f"GBPUSD={tmp_path / 'gone.csv'}",
        "--out", str(tmp_path / "r"), "--quiet",
    )  # fmt: skip
    assert code == 2
    assert "GBPUSD: not run" in out and "1 could not be run: GBPUSD." in out
    assert "error (GBPUSD): file not found" in err and "[simulation" not in err


def test_the_declared_family_may_exceed_but_never_undercut_the_number_of_pairs(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, gbp = two
    pairs = ("--pair", f"EURUSD={eur}", "--pair", f"GBPUSD={gbp}")
    out_dir = tmp_path / "reports"
    code, out, err = run(capsys, *pairs, "--family-size", "1", "--out", str(out_dir))
    assert code == 2 and out == ""
    assert "--family-size 1 is smaller than the 2 instruments given" in err
    assert not out_dir.exists()  # refused before anything was done
    exact, _, _ = run(
        capsys, *pairs, "--family-size", "2", "--out", str(tmp_path / "exact"), "--quiet"
    )
    assert exact == 0  # a family exactly as large as the number of instruments is the normal case
    code, out, _ = run(capsys, *pairs, "--family-size", "7", "--out", str(out_dir), "--quiet")
    assert code == 0 and "correcting for 7 instruments" in out
    batch = json.loads(next(out_dir.glob("backtest_batch_*.json")).read_text(encoding="utf-8"))
    assert batch["family_size"] == 7 and batch["alpha_per_test"] == pytest.approx(0.05 / 7)
    report = json.loads((out_dir / batch["rows"][0]["json_file"]).read_text(encoding="utf-8"))
    assert report["config"]["family_size"] == 7


def test_a_family_size_in_the_config_file_counts_when_it_is_larger(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, _ = two
    config = tmp_path / "bt.json"
    config.write_text(json.dumps({"family_size": 9}), encoding="utf-8")
    out_dir = tmp_path / "r"
    code, _, _ = run(
        capsys, "--pair", f"EURUSD={eur}", "--config", str(config), "--out", str(out_dir)
    )
    assert code == 0
    (report_file,) = out_dir.glob("backtest_EURUSD_*.json")
    assert json.loads(report_file.read_text(encoding="utf-8"))["config"]["family_size"] == 9


def test_quiet_batch_prints_one_line_per_instrument_and_the_headline(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, gbp = two
    code, out, err = run(
        capsys,
        "--pair",
        f"EURUSD={eur}",
        "--pair",
        f"GBPUSD={gbp}",
        "--out",
        str(tmp_path / "r"),
        "--quiet",
    )
    lines = out.strip().splitlines()
    assert code == 0 and len(lines) == 3
    assert lines[0].startswith("EURUSD: ") and lines[1].startswith("GBPUSD: ")
    assert lines[2].startswith(
        "No instrument shows a candidate edge after correcting for 2 instruments"
    )
    assert "[simulation" not in err  # no progress bars


def test_a_batch_without_out_writes_into_the_reports_folder_of_the_data_dir(
    two: tuple[Path, Path], isolated_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, _ = two
    code, _, err = run(capsys, "--pair", f"EURUSD={eur}", "--quiet")
    assert code == 0
    reports = isolated_data_dir / "reports"
    assert sorted(p.suffix for p in reports.iterdir()) == [".json", ".json", ".md", ".md"]
    assert str(reports) in err


def test_store_keeps_every_instrument_of_a_batch_in_the_database(
    two: tuple[Path, Path],
    tmp_path: Path,
    isolated_data_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    eur, gbp = two
    code, _, err = run(
        capsys,
        "--pair",
        f"EURUSD={eur}",
        "--pair",
        f"GBPUSD={gbp}",
        "--out",
        str(tmp_path / "r"),
        "--store",
        "--quiet",
    )
    assert code == 0 and "stored EURUSD in the app database as report #1" in err
    assert "stored GBPUSD in the app database as report #2" in err
    db = Database(isolated_data_dir / "binary_bot.sqlite3")
    try:
        apply_migrations(db)
        rows = ReportRepository(db).latest("backtest")
    finally:
        db.close()
    assert sorted(r["symbols"][0] for r in rows) == ["EURUSD", "GBPUSD"]


def test_the_same_batch_twice_gives_the_same_fingerprints(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, gbp = two
    seen = []
    for name in ("first", "second"):
        out_dir = tmp_path / name
        run(
            capsys,
            "--pair",
            f"EURUSD={eur}",
            "--pair",
            f"GBPUSD={gbp}",
            "--out",
            str(out_dir),
            "--quiet",
        )
        batch = json.loads(next(out_dir.glob("backtest_batch_*.json")).read_text(encoding="utf-8"))
        seen.append((batch["batch_sha256"], [r["result_sha256"] for r in batch["rows"]]))
    assert seen[0] == seen[1] and len(set(seen[0][1])) == 2  # equal across runs, different per pair


# ------------------------------------------------------------------------- check the data


def test_check_data_describes_the_file_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_csv(tmp_path, "eur.csv")
    code, out, err = run(
        capsys,
        "--csv",
        str(path),
        "--symbol",
        "EURUSD",
        "--check-data",
        "--out",
        str(tmp_path / "o"),
    )
    assert code == 0
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    lines = out.splitlines()
    assert lines[0] == "EURUSD - eur.csv"
    assert "  bars kept     1,000 (removed: 0 invalid, 0 duplicate)" in lines
    assert any(
        line.startswith("  period        2027-01-15 ") and "read as UTC" in line for line in lines
    )
    assert "  spread        recorded on 1,000 of 1,000 bars (100.0%)" in lines
    assert f"  file          SHA-256 {digest} ({path.stat().st_size:,} bytes)" in lines
    assert "[simulation" not in err and not (tmp_path / "o").exists()  # nothing was run or written


def test_check_data_on_several_files_reports_each_and_fails_if_one_is_unreadable(
    two: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    eur, gbp = two
    code, out, err = run(
        capsys, "--pair", f"EURUSD={eur}", "--pair", f"GBPUSD={gbp}", "--check-data"
    )
    assert code == 0 and "EURUSD - eurusd.csv" in out and "GBPUSD - gbpusd.csv" in out
    assert not (tmp_path / "appdata" / "reports" / "x").exists()
    code, out, err = run(
        capsys,
        "--pair",
        f"EURUSD={eur}",
        "--pair",
        f"GBPUSD={tmp_path / 'gone.csv'}",
        "--check-data",
    )
    assert code == 2 and "EURUSD - eurusd.csv" in out and "error (GBPUSD): file not found" in err
    assert "backtest_batch" not in out  # a data check writes no summary


def test_check_data_on_a_single_unreadable_file_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, "--csv", str(tmp_path / "nope.csv"), "--check-data")
    assert code == 2 and out == "" and err.startswith("error: file not found")


def test_a_file_without_spread_is_flagged_up_front_and_the_assumption_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_csv(tmp_path, "flat.csv", spread=0.0)
    _, out, err = run(capsys, "--csv", str(path), "--check-data")
    assert (
        "data warning: the data carries no spread (every value is 0 or missing), so the live" in err
    )
    assert "  spread        recorded on 0 of 1,000 bars (0.0%)" in out
    assert "  SPREAD        the data carries no spread" in out and "--assumed-spread-points" in out
    _, out, err = run(capsys, "--csv", str(path), "--check-data", "--assumed-spread-points", "12")
    assert "the spread filter uses an assumed 12 points on every bar without one" in err
    assert (
        "  SPREAD        the data carries no spread (every value is 0 or missing); the spread"
        in out
    )


def test_data_warnings_are_labelled_with_the_instrument_in_a_batch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    flat = write_csv(tmp_path, "flat.csv", spread=0.0)
    dirty = write_csv(tmp_path, "dirty.csv", seed=5)
    with dirty.open("a", encoding="utf-8") as handle:
        handle.write("garbage,1,2,3,4\n")
    _, _, err = run(capsys, "--pair", f"EURUSD={flat}", "--pair", f"GBPUSD={dirty}", "--check-data")
    assert "data warning (EURUSD): the data carries no spread" in err
    assert "data warning (GBPUSD): 1 unreadable row(s) skipped" in err


# ----------------------------------------------------------------------- single runs, new options


def test_the_new_options_reach_the_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_csv(tmp_path, "flat.csv", spread=0.0)
    out_dir = tmp_path / "o"
    code, _, _ = run(
        capsys, "--csv", str(path), "--out", str(out_dir), "--quiet",
        "--assumed-spread-points", "12", "--parity-checks", "0", "--family-size", "4",
    )  # fmt: skip
    assert code == 0
    (report_file,) = out_dir.glob("backtest_EURUSD_*.json")
    report = json.loads(report_file.read_text(encoding="utf-8"))
    assert report["config"]["assumed_spread_points"] == 12.0
    assert report["config"]["parity_checks"] == 0 and report["config"]["family_size"] == 4
    assert report["provenance"]["spread_filled_bars"] == 1000
    assert report["parity"]["note"] == "not measured: switched off (parity_checks = 0)"


@pytest.mark.parametrize("value", ["0", "-3"])
def test_a_family_size_below_one_is_an_error_not_a_one(
    value: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_csv(tmp_path, "eur.csv")
    with pytest.raises(SystemExit) as stop:
        main(["--csv", str(path), "--family-size", value, "--quiet"])
    assert stop.value.code == 2
    assert "--family-size must be at least 1" in capsys.readouterr().err


def test_a_symbol_with_a_dot_keeps_its_whole_name_in_the_file_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_csv(tmp_path, "eur.csv")
    out_dir = tmp_path / "o"
    code, _, err = run(
        capsys, "--csv", str(path), "--symbol", "EURUSD.r", "--out", str(out_dir), "--quiet"
    )
    assert code == 0
    (json_file,) = out_dir.glob("*.json")
    assert re.fullmatch(r"backtest_EURUSD\.r_\d{8}T\d{6}Z\.json", json_file.name)
    assert (out_dir / (json_file.stem + ".md")).is_file()
    assert re.search(r"report written to .*backtest_EURUSD\.r_\d{8}T\d{6}Z\.json / \.md", err)
    odd = tmp_path / "o2"
    run(capsys, "--csv", str(path), "--symbol", "EUR/USD:x", "--out", str(odd), "--quiet")
    (weird,) = odd.glob("*.json")
    assert weird.name.startswith("backtest_EUR_USD_x_")  # nothing that could leave the folder


# -------------------------------------------------------------------- a storage problem


def break_the_database(monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> None:
    from binary_bot.backtesting import cli

    failure = error or sqlite3.OperationalError("database is locked")

    def refuse(report, cfg):  # type: ignore[no-untyped-def]
        raise failure

    monkeypatch.setattr(cli, "store_report", refuse)


def test_a_full_disk_while_storing_is_reported_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    break_the_database(monkeypatch, OSError("disk full"))
    path = write_csv(tmp_path, "eur.csv")
    code, out, err = run(capsys, "--csv", str(path), "--store", "--quiet")
    assert code == 2 and "could not store the report in the app database: disk full" in err
    assert "|" in out  # the verdict is still printed


def test_a_storage_problem_is_reported_but_the_single_report_is_still_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    break_the_database(monkeypatch)
    path = write_csv(tmp_path, "eur.csv")
    out_dir = tmp_path / "o"
    code, out, err = run(capsys, "--csv", str(path), "--out", str(out_dir), "--store", "--quiet")
    assert code == 2 and "|" in out  # the verdict line is still printed
    assert "error: could not store the report in the app database: database is locked" in err
    assert len(list(out_dir.glob("*.json"))) == 1  # and the file is written


def test_a_storage_problem_does_not_stop_a_batch_but_makes_the_exit_code_2(
    two: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    break_the_database(monkeypatch)
    eur, gbp = two
    out_dir = tmp_path / "r"
    code, out, err = run(
        capsys,
        "--pair",
        f"EURUSD={eur}",
        "--pair",
        f"GBPUSD={gbp}",
        "--out",
        str(out_dir),
        "--store",
        "--quiet",
    )
    assert code == 2
    assert "error: could not store the EURUSD report in the app database: database is locked" in err
    assert "error: could not store the GBPUSD report in the app database: database is locked" in err
    assert len(list(out_dir.glob("backtest_*_*.json"))) == 3  # two reports and the summary
    batch = json.loads(next(out_dir.glob("backtest_batch_*.json")).read_text(encoding="utf-8"))
    assert batch["failed"] == []  # both instruments ran; only the storing failed
    assert out.strip().splitlines()[-1].startswith("No instrument shows a candidate edge")
