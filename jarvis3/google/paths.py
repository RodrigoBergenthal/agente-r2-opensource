"""Local paths for Google OAuth secrets (never inside the git workspace)."""

from __future__ import annotations

import os
from pathlib import Path


def default_secrets_dir() -> Path:
    """Return ``%LOCALAPPDATA%\\Jarvis3\\secrets`` (or ``~/.local/share/jarvis3/secrets``)."""
    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    if local:
        return Path(local) / "Jarvis3" / "secrets"
    return Path.home() / ".local" / "share" / "jarvis3" / "secrets"


def resolve_secrets_dir(configured: str | Path | None = None) -> Path:
    """Resolve secrets directory from config or the platform default."""
    raw = str(configured or "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return default_secrets_dir().resolve()
