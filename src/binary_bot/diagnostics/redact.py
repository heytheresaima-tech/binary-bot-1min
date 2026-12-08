"""Remove personal data from text that leaves the machine (diagnostic and self-check reports).

A report is meant to be pasted into an issue or e-mailed, so it must not carry the Windows user name (it
appears in every profile path), the computer name, or credential-like pairs. Account data (login, server,
balance) is never collected in the first place; this module only cleans what legitimately contains paths.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import re
import socket
from collections.abc import Iterable

from binary_bot.infrastructure.logging.logger import redact_text as mask_credentials

USER_PLACEHOLDER = "<user>"
HOST_PLACEHOLDER = "<host>"
#: A name shorter than this is never used as a search term: replacing "al" would mangle the report.
MIN_NAME_LENGTH = 3
#: Ordinary words that are sometimes also an account name. Replacing them everywhere would turn "the user's
#: settings" into "the <user>'s settings"; profile PATHS are still cleaned whatever the name is.
COMMON_WORDS = frozenset(
    {"user", "users", "admin", "administrator", "owner", "guest", "default", "test", "demo", "home",
     "root", "public", "pc", "desktop", "laptop", "computer", "windows", "local"}
)  # fmt: skip
# C:\Users\<name>\..., C:/Users/<name>/..., /Users/<name>/... (macOS), /home/<name>/... (Linux)
_PROFILE = re.compile(r"(?P<head>(?:[A-Za-z]:)?[\\/](?:Users|home)[\\/])(?P<name>[^\\/]+)", re.I)


def redact_path(text: str) -> str:
    """Replace the user-name segment of profile paths (``C:\\Users\\Alice\\...``) with ``<user>``."""
    return _PROFILE.sub(lambda m: f"{m.group('head')}{USER_PLACEHOLDER}", text)


def _default_usernames() -> tuple[str, ...]:
    names = {os.environ.get(var, "") for var in ("USERNAME", "USER", "LOGNAME")}
    with contextlib.suppress(Exception):  # no user database entry (some containers and services)
        names.add(getpass.getuser())
    return tuple(sorted(names))


def _default_hostnames() -> tuple[str, ...]:
    names = {os.environ.get("COMPUTERNAME", "")}
    with contextlib.suppress(OSError):
        names.add(socket.gethostname())
    return tuple(sorted(names))


def _replace_words(text: str, names: Iterable[str], placeholder: str) -> str:
    for name in sorted({n.strip() for n in names}, key=len, reverse=True):
        if len(name) < MIN_NAME_LENGTH or name.lower() in COMMON_WORDS:
            continue
        pattern = rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])"
        text = re.sub(pattern, placeholder, text, flags=re.IGNORECASE)
    return text


def redact_text(
    text: str,
    *,
    usernames: Iterable[str] | None = None,
    hostnames: Iterable[str] | None = None,
) -> str:
    """Profile paths, this user's and computer's names (wherever they appear), credential-like pairs."""
    cleaned = redact_path(mask_credentials(text))
    # Computer names first: they usually contain the user name ("ALICE-PC"), and replacing the shorter
    # name inside them would leave a half-redacted "<user>-PC" behind.
    cleaned = _replace_words(
        cleaned, _default_hostnames() if hostnames is None else hostnames, HOST_PLACEHOLDER
    )
    return _replace_words(
        cleaned, _default_usernames() if usernames is None else usernames, USER_PLACEHOLDER
    )
