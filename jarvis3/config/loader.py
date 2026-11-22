"""YAML configuration loader with ${VAR:-default} environment expansion."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from typing import Any, Mapping

import yaml

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")


class ConfigError(ValueError):
    """Raised when a YAML configuration file is missing or invalid."""


@dataclass(frozen=True)
class AppConfig:
    """Aggregated runtime configuration loaded from settings, teams, and endpoints."""

    settings: dict[str, Any]
    teams: dict[str, Any]
    endpoints: dict[str, Any]


def expand_env_vars(value: Any, env: Mapping[str, str] | None = None) -> Any:
    """Recursively expand `${VAR}` and `${VAR:-default}` placeholders in YAML data."""
    lookup: Mapping[str, str] = os.environ if env is None else env

    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default = match.group(2)
            env_val = lookup.get(var_name)
            if env_val is not None and env_val != "":
                return env_val
            return "" if default is None else default

        return _ENV_VAR_RE.sub(_replace, value)

    if isinstance(value, dict):
        return {k: expand_env_vars(v, lookup) for k, v in value.items()}

    if isinstance(value, list):
        return [expand_env_vars(item, lookup) for item in value]

    if isinstance(value, tuple):
        return tuple(expand_env_vars(item, lookup) for item in value)

    return value


def load_yaml(
    path: str | Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load a YAML file, validate that its root is a mapping, and expand env vars."""
    file_path = Path(path)
    if not file_path.is_file():
        raise ConfigError(f"Configuration file not found: {file_path}")

    try:
        raw_text = file_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {file_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Failed to read {file_path}: {exc}") from exc

    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise ConfigError(
            f"Expected mapping at root of {file_path}, got {type(parsed).__name__}"
        )

    return expand_env_vars(parsed, env)


def load_settings(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load `settings.yaml`."""
    target = DEFAULT_CONFIG_DIR / "settings.yaml" if path is None else Path(path)
    return load_yaml(target, env=env)


def load_teams(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load `teams.yaml`."""
    target = DEFAULT_CONFIG_DIR / "teams.yaml" if path is None else Path(path)
    return load_yaml(target, env=env)


def load_endpoints(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load `endpoints.yaml`."""
    target = DEFAULT_CONFIG_DIR / "endpoints.yaml" if path is None else Path(path)
    return load_yaml(target, env=env)


def load_all_configs(
    config_dir: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load settings, teams, and endpoints YAML files from `config_dir`."""
    base = DEFAULT_CONFIG_DIR if config_dir is None else Path(config_dir)
    return AppConfig(
        settings=load_settings(base / "settings.yaml", env=env),
        teams=load_teams(base / "teams.yaml", env=env),
        endpoints=load_endpoints(base / "endpoints.yaml", env=env),
    )
