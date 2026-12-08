"""The live-terminal tests are opt-in and can never be started by an ordinary CI run."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
LIVE = ROOT / "tests" / "mt5_live"


def test_no_workflow_step_runs_the_live_tests() -> None:
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
        assert "--run-mt5-live" not in text, f"{workflow.name} would run the live tests"
        assert "mt5_live" not in text, f"{workflow.name} mentions the live tests"
        data = yaml.safe_load(text)
        assert isinstance(data, dict)  # and it parses: nothing hides in a malformed file


def test_the_default_pytest_options_do_not_enable_the_live_tests() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    options = config["tool"]["pytest"]["ini_options"].get("addopts", "")
    assert "--run-mt5-live" not in str(options)


def test_every_live_test_module_carries_the_opt_in_marker() -> None:
    modules = sorted(LIVE.glob("test_*.py"))
    assert modules
    for module in modules:
        tree = ast.parse(module.read_text(encoding="utf-8"))
        marked = any(
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets)
            and "mt5_live" in ast.unparse(node.value)
            for node in tree.body
        )
        assert marked, f"{module.name} lacks `pytestmark = pytest.mark.mt5_live`"


def test_without_the_flag_every_live_test_is_skipped_and_none_runs() -> None:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(LIVE), "-q", "-p", "no:cacheprovider", "-rs"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=180,
        check=False,
    )
    output = result.stdout
    assert result.returncode == 0, output + result.stderr
    assert "skipped" in output and "passed" not in output and "failed" not in output
    assert "use --run-mt5-live" in output
