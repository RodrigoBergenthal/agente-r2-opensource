"""Static hygiene guards for Jarvis 3.0 P0.1."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from jarvis3.config.loader import load_all_configs, load_settings, load_teams

REPO_ROOT = Path(__file__).resolve().parents[2]
JARVIS3_DIR = REPO_ROOT / "jarvis3"
CONFIG_DIR = JARVIS3_DIR / "config"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

ALWAYS_FORBIDDEN_IMPORT_ROOTS = frozenset({"tkinter", "jarvis2", "openclaw"})
PYQT6_IMPORT_ROOT = "pyqt6"
HUD_EVENTS_REL = "jarvis3/hud/events.py"

FORBIDDEN_ANTIPATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("processEvents", re.compile(r"\bprocessEvents\b")),
    ("os._exit", re.compile(r"\bos\._exit\b")),
    ("HoloAvatar", re.compile(r"\bHoloAvatar\b")),
]

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("sk_secret_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
]

TEXT_EXTENSIONS = frozenset({".py", ".yaml", ".yml", ".toml", ".md", ".txt", ".json", ".ini", ".cfg", ".env"})


def _iter_python_files(root: Path) -> list[Path]:
    return sorted(
        p for p in root.rglob("*.py")
        if "__pycache__" not in p.parts
    )


def _iter_scannable_files() -> list[Path]:
    files: list[Path] = []
    this_file = Path(__file__).resolve()
    for p in sorted(JARVIS3_DIR.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        if p.resolve() == this_file:
            continue
        if p.suffix.lower() in TEXT_EXTENSIONS or p.name.startswith(".env"):
            files.append(p)
    if ENV_EXAMPLE.is_file():
        files.append(ENV_EXAMPLE)
    return files


def _is_pyqt6_allowed(rel_posix: str) -> bool:
    """PyQt6 is allowed only under jarvis3/hud/ (except events.py) and jarvis3/tests/test_hud*.py."""
    if rel_posix == HUD_EVENTS_REL:
        return False
    if rel_posix.startswith("jarvis3/hud/"):
        return True
    if rel_posix.startswith("jarvis3/tests/test_hud") and rel_posix.endswith(".py"):
        return True
    return False


def test_no_forbidden_imports_in_jarvis3() -> None:
    """Enforce strict import boundaries across jarvis3/.

    - tkinter, jarvis2, openclaw are strictly forbidden in 100% of jarvis3/.
    - PyQt6 is strictly forbidden outside jarvis3/hud/ (except jarvis3/hud/events.py)
      and jarvis3/tests/test_hud*.py.
    """
    py_files = _iter_python_files(JARVIS3_DIR)
    assert py_files, "Expected Python files under jarvis3/"

    violations: list[str] = []
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        rel = path.relative_to(REPO_ROOT).as_posix()
        forbidden_roots = (
            ALWAYS_FORBIDDEN_IMPORT_ROOTS
            if _is_pyqt6_allowed(rel)
            else ALWAYS_FORBIDDEN_IMPORT_ROOTS | {PYQT6_IMPORT_ROOT}
        )

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = {seg.lower() for seg in alias.name.split(".")}
                    hit = parts & forbidden_roots
                    if hit:
                        violations.append(f"{rel}:{node.lineno} imports '{alias.name}' (forbidden: {sorted(hit)})")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                parts = {seg.lower() for seg in mod.split(".") if seg}
                hit = parts & forbidden_roots
                if hit:
                    violations.append(f"{rel}:{node.lineno} imports from '{mod}' (forbidden: {sorted(hit)})")
                for alias in node.names:
                    if alias.name.lower() in forbidden_roots:
                        violations.append(f"{rel}:{node.lineno} imports name '{alias.name}'")

    assert not violations, "Forbidden imports detected:\n" + "\n".join(violations)


def test_no_forbidden_runtime_antipatterns_in_jarvis3() -> None:
    """Forbid processEvents, os._exit, and HoloAvatar across all of jarvis3/."""
    py_files = _iter_python_files(JARVIS3_DIR)
    this_file = Path(__file__).resolve()
    violations: list[str] = []

    for path in py_files:
        if path.resolve() == this_file:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        content = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(content.splitlines(), start=1):
            for label, pattern in FORBIDDEN_ANTIPATTERNS:
                if pattern.search(line):
                    violations.append(f"{rel}:{line_no} contains forbidden pattern '{label}'")

    assert not violations, "Forbidden runtime antipatterns detected:\n" + "\n".join(violations)


def test_no_real_secrets_in_jarvis3_configs_or_env_example() -> None:
    """No real secrets/tokens may exist in jarvis3/, jarvis3/config/*.yaml, or .env.example."""
    files = _iter_scannable_files()
    assert ENV_EXAMPLE in files, ".env.example must exist at repository root"

    yaml_files = list(CONFIG_DIR.glob("*.yaml"))
    assert yaml_files, "Expected YAML config files in jarvis3/config/"

    violations: list[str] = []
    for path in files:
        content = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(REPO_ROOT).as_posix()
        for line_no, line in enumerate(content.splitlines(), start=1):
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    violations.append(f"{rel}:{line_no} matched secret pattern '{label}'")

    # Ensure .env.example defines only blank template values
    for line_no, raw_line in enumerate(ENV_EXAMPLE.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, val = line.split("=", 1)
            if val.strip():
                violations.append(f".env.example:{line_no} key '{key.strip()}' must have an empty template value")

    assert not violations, "Potential real secrets detected:\n" + "\n".join(violations)


def test_settings_yaml_p0_defaults() -> None:
    """settings.yaml must disable 3D avatar, dashboard, and automatic audio profile switching."""
    settings = load_settings(CONFIG_DIR / "settings.yaml")

    assert settings["hud"]["avatar_3d"] is False
    assert settings["dashboard"]["enabled"] is False

    audio = settings["audio"]
    assert audio["auto_switch"] is False
    assert "notebook_headset" in audio["profiles"]
    assert "speakers" in audio["profiles"]
    assert audio["profile"] in audio["profiles"]


def test_teams_yaml_p0_slots_and_backends() -> None:
    """teams.yaml must declare code_repo (antigravity->cursor), remote_compute (colab disabled), and home_automation."""
    teams_cfg = load_teams(CONFIG_DIR / "teams.yaml")
    teams = teams_cfg["teams"]

    code_repo = teams["code_repo"]
    assert code_repo["primary_backend"] == "antigravity"
    assert code_repo["fallback_backend"] == "cursor"

    remote_compute = teams["remote_compute"]
    assert remote_compute["primary"] == "colab"
    assert remote_compute["enabled"] is False

    home_automation = teams["home_automation"]
    assert home_automation["provider"] == "home_assistant"


def test_all_configs_load_cleanly_without_env() -> None:
    """load_all_configs() must succeed cleanly with an empty environment."""
    cfg = load_all_configs(CONFIG_DIR, env={})
    assert cfg.settings["version"] == 1
    assert cfg.teams["version"] == 1
    assert cfg.endpoints["version"] == 1
