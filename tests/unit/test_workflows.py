"""The GitHub Actions workflows: structure, supply-chain pinning, least privilege and the release gate.

The release workflow cannot be exercised until a tag is pushed, so besides checking its structure these
tests run its own shell logic (tag check, release notes) against fixture files, and prove that no step
that creates or changes a release can run in a rehearsal.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
NAMES = ("ci", "windows-build", "release", "dependency-audit")
SHA = re.compile(r"^[0-9a-f]{40}$")
RELEASE_COMMANDS = re.compile(r"gh\s+release\s+(create|upload|edit|delete)|gh\s+api\b.*releases")
needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="runs the workflow's bash script",
)


def load(name: str) -> dict[str, Any]:
    data = yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    """YAML 1.1 reads the key ``on`` as the boolean True."""
    found = workflow.get("on", workflow.get(True))
    assert isinstance(found, dict)
    return found


def steps(workflow: dict[str, Any], job: str) -> list[dict[str, Any]]:
    return list(workflow["jobs"][job]["steps"])


def step_named(workflow: dict[str, Any], job: str, prefix: str) -> dict[str, Any]:
    (found,) = [s for s in steps(workflow, job) if str(s.get("name", "")).startswith(prefix)]
    return found


# --------------------------------------------------------------------------------------- structure


@pytest.mark.parametrize("name", NAMES)
def test_every_workflow_parses_and_has_jobs_with_timeouts(name: str) -> None:
    workflow = load(name)
    assert workflow["name"] and triggers(workflow)
    for job_name, job in workflow["jobs"].items():
        if "uses" in job:  # a call of another workflow in this repository
            continue
        assert "timeout-minutes" in job, f"{name}/{job_name} has no timeout"


@pytest.mark.parametrize("name", NAMES)
def test_third_party_actions_are_pinned_to_a_commit(name: str) -> None:
    unpinned: list[str] = []
    for job in load(name)["jobs"].values():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses and not uses.startswith("./") and not SHA.match(uses.split("@", 1)[1]):
                unpinned.append(uses)
    assert unpinned == []


@pytest.mark.parametrize("name", NAMES)
def test_workflows_are_read_only_unless_a_job_must_write(name: str) -> None:
    workflow = load(name)
    assert workflow["permissions"] == {"contents": "read"}
    writers = [j for j, job in workflow["jobs"].items() if "write" in str(job.get("permissions"))]
    assert writers == (["publish"] if name == "release" else [])


def test_ci_and_the_build_can_be_called_by_the_release_workflow() -> None:
    assert "workflow_call" in triggers(load("ci"))
    assert "workflow_call" in triggers(load("windows-build"))
    jobs = load("release")["jobs"]
    assert jobs["ci"]["uses"] == "./.github/workflows/ci.yml"
    assert jobs["build"]["uses"] == "./.github/workflows/windows-build.yml"


def test_the_build_starts_the_built_executable_and_the_release_uses_exactly_its_artifacts() -> None:
    build = load("windows-build")
    self_check = step_named(build, "build", "Self-check the BUILT executable")
    assert "--self-check" in self_check["run"]
    assert "dist/BinaryBot1Min/BinaryBot1Min.exe" in str(self_check["run"])
    upload = step_named(build, "build", "Upload the build")
    assert upload["with"]["name"] == "windows-build"
    release = load("release")
    notes_upload = step_named(release, "notes", "Keep the notes")
    assert notes_upload["with"]["name"] == "release-notes"
    # the download action puts every artifact into a sub-folder named after it
    for job in ("rehearsal", "publish"):
        text = str(steps(release, job))
        assert "staged/windows-build" in text and "staged/release-notes/notes.md" in text
    bundle = step_named(build, "build", "Add the license files")["run"]
    for name in ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "THIRD_PARTY_LICENSES.txt"):
        assert name in bundle


BUILD_VERIFICATION = (
    "Add the license files to the bundle",
    "Verify the bundle contents (Qt plugins, MetaTrader5, NumPy, SciPy, licenses)",
    "Self-check the BUILT executable",
    "Native self-check - the real Windows Qt platform plugin (qwindows.dll)",
    "Diagnostics run in the BUILT executable - a missing terminal must give a clear report",
    "The bundle was not changed by running it",
    "Zip, checksum and check the archive",
)


def test_the_build_verifies_the_bundle_before_zipping_it_and_proves_nothing_was_written() -> None:
    build = load("windows-build")
    names = [str(step.get("name", step.get("uses"))) for step in steps(build, "build")]
    positions = [names.index(name) for name in BUILD_VERIFICATION]
    assert positions == sorted(positions), (
        "the archive must be made from the verified, unmodified bundle"
    )
    assert (
        "--write-manifest bundle-before.json"
        in step_named(build, "build", "Verify the bundle")["run"]
    )
    assert (
        "--compare bundle-before.json"
        in step_named(build, "build", "The bundle was not changed")["run"]
    )


def test_both_self_checks_start_the_executable_from_an_empty_working_folder() -> None:
    build = load("windows-build")
    for prefix in ("Self-check the BUILT executable", "Native self-check"):
        script = str(step_named(build, "build", prefix)["run"])
        assert "-WorkingDirectory $clean" in script
        assert (
            "Get-ChildItem -Force $clean" in script and "left files in its working folder" in script
        )


def test_the_native_self_check_demands_the_real_windows_platform_plugin() -> None:
    script = str(step_named(load("windows-build"), "build", "Native self-check")["run"])
    assert '"--self-check-platform", "native"' in script
    assert '$result.checks.qt_platform -ne "windows"' in script
    assert "self-check-native.json" in script


def test_the_built_executable_must_report_a_missing_terminal_clearly_and_without_the_account_name() -> (
    None
):
    script = str(step_named(load("windows-build"), "build", "Diagnostics run in the BUILT")["run"])
    assert '"--diagnose"' in script and "-WorkingDirectory $clean" in script
    assert (
        "$process.ExitCode -ne 1" in script
    )  # a failed check (no terminal) is the expected result
    assert 'notmatch "No MetaTrader 5 terminal found"' in script
    assert '$terminal.status -ne "FAIL"' in script
    assert "foreach ($file in @($report, $text))" in script  # both files are checked
    assert "$env:USERNAME" in script and "leaked into" in script
    assert "$result.application.frozen" in script
    # the report text is also published as an annotation (the only run output that can be read later),
    # with the characters an annotation needs escaped
    assert "::notice title=Diagnostics report of the built executable" in script
    assert "-replace '%', '%25'" in script and "'%0D'" in script and "'%0A'" in script
    assert script.index("$note =") < script.index("$result = Get-Content $report")
    for artifact in ("diagnose-report.json", "diagnose-report.txt"):
        assert artifact in str(
            step_named(load("windows-build"), "build", "Upload the build")["with"]["path"]
        )


def test_the_frozen_self_check_must_run_in_the_frozen_executable_with_data_outside_it() -> None:
    script = str(
        step_named(load("windows-build"), "build", "Self-check the BUILT executable")["run"]
    )
    assert "$result.checks.frozen" in script
    assert "data_dir_outside_install_dir" in script


def test_the_build_keeps_the_reports_it_produced_as_artifacts() -> None:
    upload = step_named(load("windows-build"), "build", "Upload the build")
    kept = str(upload["with"]["path"])
    for name in ("self-check.json", "self-check-native.json", "bundle-inventory.json"):
        assert name in kept


def test_the_build_workflow_is_triggered_by_the_bundle_verifier() -> None:
    assert "scripts/verify_bundle.py" in triggers(load("windows-build"))["push"]["paths"]


def test_the_archive_is_made_and_checked_by_the_tested_script() -> None:
    build = load("windows-build")
    packaging = step_named(build, "build", "Zip, checksum and check the archive")
    assert "scripts/package_release.py dist/BinaryBot1Min" in packaging["run"]
    assert "sha256sum --check" in packaging["run"]  # the very check the release job repeats
    assert "scripts/package_release.py" in triggers(build)["push"]["paths"]


# ------------------------------------------------------------------------------------ release gate


def test_only_a_pushed_version_tag_can_start_a_real_release() -> None:
    on = triggers(load("release"))
    assert set(on) == {"push", "workflow_dispatch"}
    assert set(on["push"]) == {"tags"}  # a branch push never releases
    for pattern in on["push"]["tags"]:
        assert pattern.startswith("v[0-9]+.[0-9]+.[0-9]+")
    assert "rehearsal_tag" in on["workflow_dispatch"]["inputs"]


def test_a_rehearsal_cannot_publish_because_only_the_tag_job_has_a_write_token() -> None:
    release = load("release")
    jobs = release["jobs"]
    assert release["permissions"] == {"contents": "read"}
    assert [n for n, j in jobs.items() if "write" in str(j.get("permissions"))] == ["publish"]
    assert jobs["publish"]["if"] == "github.event_name == 'push'"
    assert jobs["rehearsal"]["if"] == "github.event_name != 'push'"
    assert "permissions" not in jobs["rehearsal"]  # it keeps the workflow's read-only token
    for name, job in jobs.items():
        for step in job.get("steps", []):
            changes_a_release = bool(RELEASE_COMMANDS.search(str(step.get("run", ""))))
            is_the_publishing_step = (
                name == "publish" and step["name"] == "Create or update the release"
            )
            assert changes_a_release == is_the_publishing_step, (name, step.get("name"))


def test_publishing_and_the_rehearsal_wait_for_the_tests_and_the_build_and_check_the_checksum() -> (
    None
):
    release = load("release")
    for job in ("publish", "rehearsal"):
        assert set(release["jobs"][job]["needs"]) == {"verify", "ci", "build", "notes"}
        verify = [
            s
            for s in steps(release, job)
            if str(s.get("name", "")).startswith("Verify the checksum")
        ]
        assert len(verify) == 1 and "sha256sum --check" in verify[0]["run"]
    names = [s.get("name") for s in steps(release, "publish")]
    assert names.index("Verify the checksum before publishing") < names.index(
        "Create or update the release"
    )


def test_the_publishing_step_makes_a_prerelease_for_a_suffixed_tag_and_never_edits_an_existing_one() -> (
    None
):
    step = step_named(load("release"), "publish", "Create or update the release")
    script = str(step["run"])
    assert 'if [ "$PRERELEASE" = "true" ]; then flags+=(--prerelease); fi' in script
    assert "--verify-tag" in script  # the tag must exist on the remote
    assert step["env"]["PRERELEASE"] == "${{ needs.verify.outputs.prerelease }}"


@needs_bash
@pytest.mark.parametrize(
    ("tag", "ok", "prerelease"),
    [
        ("v1.2.3", True, "false"),
        ("v1.2.3-rc.1", True, "true"),
        ("v1.2.3-beta.2", True, "true"),
        ("v1.2.4", False, ""),  # not the project version
        ("v1.2.3rc1", False, ""),  # not a semantic-version suffix
        ("1.2.3", False, ""),  # missing the leading v
    ],
)
def test_the_tag_check_accepts_the_project_version_only(
    tmp_path: Path, tag: str, ok: bool, prerelease: str
) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("# Log\n\n## [1.2.3] - date\n- x\n", encoding="utf-8")
    output = tmp_path / "github_output"
    result = run_step_script(
        step_named(load("release"), "verify", "The tag matches")["run"],
        tmp_path,
        {"RELEASE_TAG": tag, "GITHUB_OUTPUT": str(output), "GITHUB_EVENT_NAME": "push"},
    )
    assert (result.returncode == 0) is ok, result.stdout + result.stderr
    if ok:
        assert f"prerelease={prerelease}" in output.read_text(encoding="utf-8")
        assert "version=1.2.3" in output.read_text(encoding="utf-8")


@needs_bash
def test_a_version_without_a_changelog_section_cannot_be_released(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("# Log\n\n## [1.2.2] - older\n- x\n", encoding="utf-8")
    result = run_step_script(
        step_named(load("release"), "verify", "The tag matches")["run"],
        tmp_path,
        {
            "RELEASE_TAG": "v1.2.3",
            "GITHUB_OUTPUT": str(tmp_path / "out"),
            "GITHUB_EVENT_NAME": "push",
        },
    )
    assert result.returncode != 0 and "no section for 1.2.3" in result.stdout


@needs_bash
def test_the_release_notes_are_the_changelog_section_of_that_version_only(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# Log\n\n## [Unreleased]\n- later\n\n## [1.2.3] - date\nCurrent notes.\n\n### Known limitations\n"
        "- honest limitation\n\n## [1.2.2] - older\nOld notes.\n",
        encoding="utf-8",
    )
    script = str(step_named(load("release"), "notes", "Extract the changelog")["run"])
    script = script.replace("${{ needs.verify.outputs.version }}", "1.2.3")
    assert run_step_script(script, tmp_path, {}).returncode == 0
    notes = (tmp_path / "notes.md").read_text(encoding="utf-8")
    assert "Current notes." in notes and "honest limitation" in notes
    assert "Old notes." not in notes and "later" not in notes
    assert "does not\nprove it works against a real MetaTrader 5 terminal" in notes  # the footer


@needs_bash
def test_an_empty_changelog_section_stops_the_release(tmp_path: Path) -> None:
    (tmp_path / "CHANGELOG.md").write_text(
        "# Log\n\n## [1.2.3] - date\n\n## [1.2.2]\nx\n", encoding="utf-8"
    )
    script = str(step_named(load("release"), "notes", "Extract the changelog")["run"])
    result = run_step_script(
        script.replace("${{ needs.verify.outputs.version }}", "1.2.3"), tmp_path, {}
    )
    assert result.returncode != 0 and "is empty" in result.stdout


def run_step_script(
    script: str, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a workflow step's bash script the way the runner does, with python3 pointing at this Python."""
    bin_dir = cwd / "bin"
    bin_dir.mkdir(exist_ok=True)
    shim = bin_dir / "python3"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    environment = {**os.environ, **env, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],  # noqa: S607
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


# ------------------------------------------------------------------------ supply-chain hygiene (F14)


def all_workflow_text() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(WORKFLOWS.glob("*.yml"))}


def test_pip_is_pinned_to_one_version_in_every_workflow_that_installs_anything() -> None:
    versions: dict[str, set[str]] = {}
    for name, text in all_workflow_text().items():
        assert "--upgrade pip" not in text and "-U pip" not in text, f"{name} floats pip"
        found = set(re.findall(r"python -m pip install pip==([0-9][0-9.]*)", text))
        if "pip install" in text:
            versions[name] = found
    assert set(versions) == {"ci.yml", "windows-build.yml", "dependency-audit.yml"}
    assert all(len(v) == 1 for v in versions.values()), versions
    assert len({next(iter(v)) for v in versions.values()}) == 1, versions  # the same pip everywhere


def test_the_vulnerability_audit_tool_has_one_pinned_version_everywhere() -> None:
    found = {
        name: set(re.findall(r"pip-audit==([0-9][0-9.]*)", text))
        for name, text in all_workflow_text().items()
        if "pip-audit" in text
    }
    assert set(found) == {"ci.yml", "dependency-audit.yml"}
    assert len({v for versions in found.values() for v in versions}) == 1, found


def test_the_weekly_audit_is_scheduled_read_only_and_checks_both_lock_files() -> None:
    workflow = load("dependency-audit")
    trigger = triggers(workflow)
    assert set(trigger) == {"schedule", "workflow_dispatch"}  # never on a push or a pull request
    (entry,) = trigger["schedule"]
    assert re.fullmatch(r"\d+ \d+ \* \* [0-6]", entry["cron"])  # once a week
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    commands = " ".join(str(s.get("run", "")) for s in job["steps"])
    for lock in ("lock-windows-py312.txt", "lock-linux-py312.txt"):
        assert re.search(rf"pip_audit .*requirements/{re.escape(lock)} --require-hashes", commands)
    assert "secrets." not in str(workflow) and "--no-deps" in commands


def test_dependabot_keeps_only_the_pinned_actions_current() -> None:
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert config["version"] == 2
    (update,) = config["updates"]
    assert update["package-ecosystem"] == "github-actions" and update["directory"] == "/"
    assert update["schedule"]["interval"] == "weekly"
    # the Python dependencies are locked with hashes for two platforms; a bot cannot re-lock them
    assert "pip" not in str(config).replace("pip-", "")


def test_the_security_policy_names_the_private_reporting_route_and_the_weekly_audit() -> None:
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "Report a vulnerability" in text and "do **not** open a public issue" in text
    assert "dependency-audit.yml" in text and "every Monday" in text
    assert "no released version yet" in text.replace("**", "")
