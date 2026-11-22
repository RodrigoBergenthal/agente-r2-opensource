"""Load ``config/google.yaml`` (declarative, zero secrets)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from jarvis3.google.paths import resolve_secrets_dir

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "google.yaml"
_DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
_CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"


def load_google_config(path: Path | str | None = None) -> dict[str, Any]:
    cfg_path = Path(path) if path is not None else _DEFAULT_CONFIG_PATH
    if not cfg_path.is_file():
        return {
            "version": 1,
            "oauth": {"enabled": True, "scopes": ["https://www.googleapis.com/auth/drive.file"]},
            "drive": {"enabled": True, "root_folder_name": "Jarvis 3.0"},
        }
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"google.yaml must be a mapping: {cfg_path}")
    return raw


def secrets_paths(cfg: dict[str, Any] | None = None) -> tuple[Path, Path, Path]:
    """Return (secrets_dir, client_secrets_path, token_path)."""
    data = cfg or load_google_config()
    oauth = data.get("oauth") or {}
    secrets_dir = resolve_secrets_dir(oauth.get("secrets_dir"))
    client = secrets_dir / str(oauth.get("client_secrets_filename") or "oauth_client.json")
    token = secrets_dir / str(oauth.get("token_filename") or "token.json")
    return secrets_dir, client, token


def drive_scopes(cfg: dict[str, Any] | None = None) -> list[str]:
    data = cfg if cfg is not None else load_google_config()
    oauth = data.get("oauth") or {}
    scopes = oauth.get("scopes") or [_DRIVE_FILE_SCOPE]
    return [str(s) for s in scopes]


def calendar_config(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return normalized Calendar connector config with safe defaults."""
    data = cfg if cfg is not None else load_google_config()
    raw = data.get("calendar") or {}
    if not isinstance(raw, dict):
        raw = {}
    raw_scopes = raw.get("scopes")
    if isinstance(raw_scopes, (list, tuple)) and raw_scopes:
        scopes = [str(s).strip() for s in raw_scopes if str(s).strip()]
    else:
        scopes = [_CALENDAR_EVENTS_SCOPE]
    if not scopes:
        scopes = [_CALENDAR_EVENTS_SCOPE]
    try:
        default_duration = int(raw.get("default_duration_min", 60))
        if default_duration <= 0:
            default_duration = 60
    except (TypeError, ValueError):
        default_duration = 60
    return {
        "enabled": bool(raw.get("enabled", False)),
        "calendar_id": str(raw.get("calendar_id") or "primary"),
        "timezone": str(raw.get("timezone") or "America/Sao_Paulo"),
        "default_duration_min": default_duration,
        "scopes": scopes,
    }


def scopes_for_enabled_connectors(cfg: dict[str, Any] | None = None) -> list[str]:
    """Return ordered, deduplicated union of OAuth scopes for enabled connectors."""
    data = cfg if cfg is not None else load_google_config()
    scopes: list[str] = []

    def _add(scope: Any) -> None:
        s = str(scope).strip()
        if s and s not in scopes:
            scopes.append(s)

    drive_cfg = data.get("drive") or {}
    if not isinstance(drive_cfg, dict) or drive_cfg.get("enabled", True) is not False:
        oauth_cfg = data.get("oauth") or {}
        raw_oauth_scopes = oauth_cfg.get("scopes") or [_DRIVE_FILE_SCOPE]
        for s in raw_oauth_scopes:
            _add(s)
        _add(_DRIVE_FILE_SCOPE)

    cal_cfg = data.get("calendar") or {}
    if isinstance(cal_cfg, dict) and cal_cfg.get("enabled", False) is True:
        raw_cal_scopes = cal_cfg.get("scopes") or [_CALENDAR_EVENTS_SCOPE]
        for s in raw_cal_scopes:
            _add(s)

    return scopes
