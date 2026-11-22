"""Pre-upload sanitization — block secrets from ever reaching Google Drive."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

_DEFAULT_DENY_BASENAMES = frozenset(
    {
        ".env",
        ".env.local",
        "api_keys.json",
        "oauth_client.json",
        "token.json",
        "credentials.json",
        "service_account.json",
    }
)

_DEFAULT_DENY_SUBSTRINGS = (
    "AIza",
    "sk-",
    "BEGIN PRIVATE KEY",
    "GEMINI_API_KEY",
    "refresh_token",
)

_JWTISH = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")


@dataclass(frozen=True)
class SanitizeResult:
    ok: bool
    reason: str = ""


_DENY_SUFFIXES = (".pem", ".key", ".p12", ".pfx")

_CASE_SENSITIVE_NEEDLES = frozenset({"AIza", "sk-"})


def is_denied_basename(
    name: str,
    *,
    deny_basenames: Iterable[str] | None = None,
) -> bool:
    base = Path(str(name or "")).name.lower()
    if not base:
        return False
    if base == ".env" or base.startswith(".env."):
        return True
    if base.endswith(_DENY_SUFFIXES):
        return True
    denied = {b.lower() for b in (deny_basenames or _DEFAULT_DENY_BASENAMES)}
    return base in denied


def sanitize_text_for_drive(
    text: str,
    *,
    filename: str = "upload.txt",
    deny_basenames: Iterable[str] | None = None,
    deny_substrings: Iterable[str] | None = None,
) -> SanitizeResult:
    """Return ok=False when filename or body looks like a secret payload."""
    if is_denied_basename(filename, deny_basenames=deny_basenames):
        return SanitizeResult(False, f"basename blocked: {Path(filename).name}")

    body = text or ""
    body_lower = body.lower()
    needles = tuple(deny_substrings or _DEFAULT_DENY_SUBSTRINGS)
    for needle in needles:
        if not needle:
            continue
        if needle in _CASE_SENSITIVE_NEEDLES:
            matched = needle in body
        else:
            matched = needle.lower() in body_lower
        if matched:
            return SanitizeResult(False, f"content matched deny pattern: {needle}")

    if _JWTISH.search(body):
        return SanitizeResult(False, "content matched JWT-like token")

    return SanitizeResult(True, "")
