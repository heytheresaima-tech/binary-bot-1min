"""Diagnostic reports are meant to be sent to someone else: they must not carry the Windows user name,
credentials or account data."""

from __future__ import annotations

import pytest

from binary_bot.diagnostics.redact import redact_path, redact_text

USER = "<user>"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            r"C:\Users\Alice\AppData\Local\BinaryBot1Min",
            rf"C:\Users\{USER}\AppData\Local\BinaryBot1Min",
        ),
        (r"c:\users\alice smith\Documents", rf"c:\users\{USER}\Documents"),
        (
            "C:/Users/Alice/AppData/Roaming/MetaQuotes/Terminal/ABC",
            f"C:/Users/{USER}/AppData/Roaming/MetaQuotes/Terminal/ABC",
        ),
        ("/home/alice/.local/share/BinaryBot1Min", f"/home/{USER}/.local/share/BinaryBot1Min"),
        ("/Users/alice/Library/x", f"/Users/{USER}/Library/x"),
        (
            r"C:\Program Files\MetaTrader 5\terminal64.exe",
            r"C:\Program Files\MetaTrader 5\terminal64.exe",
        ),
        (r"D:\Tools\MT5", r"D:\Tools\MT5"),
        ("", ""),
    ],
)
def test_the_user_name_in_a_profile_path_is_replaced(raw: str, expected: str) -> None:
    assert redact_path(raw) == expected


def test_a_user_name_is_removed_wherever_it_appears_not_only_in_profile_paths() -> None:
    text = r"started by Alice on ALICE-PC, data in D:\work\alice\data"
    cleaned = redact_text(text, usernames=("Alice",), hostnames=("ALICE-PC",))
    assert "Alice" not in cleaned and "ALICE-PC" not in cleaned and "alice" not in cleaned
    assert cleaned.startswith("started by <user> on <host>")


def test_redact_text_also_masks_credential_like_pairs() -> None:
    cleaned = redact_text("login ok, password=hunter2; token: abc123", usernames=(), hostnames=())
    assert "hunter2" not in cleaned and "abc123" not in cleaned


def test_short_or_empty_names_are_never_used_as_search_terms() -> None:
    """Replacing a one-letter user name would mangle the whole report."""
    text = "a path C:\\a\\b and a word"
    assert redact_text(text, usernames=("a", "", "al"), hostnames=("",)) == text


def test_the_default_names_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USERNAME", "Zoltan")
    monkeypatch.setenv("COMPUTERNAME", "ZOLTAN-DESKTOP")
    cleaned = redact_text(r"E:\backup\Zoltan\x on ZOLTAN-DESKTOP")
    assert "Zoltan" not in cleaned and "ZOLTAN-DESKTOP" not in cleaned


def test_an_account_named_like_an_ordinary_word_does_not_mangle_the_prose() -> None:
    """The sandbox account is literally called "user". Words in our own sentences must survive; the path
    segment, where the name really identifies someone, is still cleaned."""
    text = r"the user's settings were read from C:\Users\user\AppData\Local\x"
    cleaned = redact_text(text, usernames=("user", "admin"), hostnames=("DESKTOP", "pc"))
    assert cleaned == r"the user's settings were read from C:\Users\<user>\AppData\Local\x"


def test_other_names_are_still_replaced_everywhere() -> None:
    assert redact_text("Alice logged in", usernames=("Alice",), hostnames=()) == "<user> logged in"
