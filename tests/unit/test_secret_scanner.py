from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_no_secrets.py"
spec = importlib.util.spec_from_file_location("check_no_secrets", SCRIPT)
assert spec and spec.loader
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)


def test_detects_common_credential_shapes() -> None:
    fake_github = "ghp_" + "a" * 36
    fake_aws = "AKIA" + "B" * 16
    text = "\n".join(
        [
            f"token = '{fake_github}'",
            f"aws = {fake_aws}",
            "password = 'hunter2hunter2'",  # secret-scan: allow
            "-----BEGIN RSA " + "PRIVATE KEY-----",
        ]
    )
    findings = scanner.scan_text(text, "x.py")
    assert len(findings) == 4


def test_ignores_redaction_markers_empty_values_and_allow_marker() -> None:
    text = "\n".join(
        [
            'password = ""',
            "password='***REDACTED***'",
            "password = 'hunter2hunter2'  # secret-scan: allow",
            "MetaTrader login is never stored",
        ]
    )
    assert scanner.scan_text(text, "x.py") == []


def test_repository_is_clean() -> None:
    assert scanner.main() == 0
