"""Resolve a spoken project name to a folder path for cursor_agent.

Order: absolute path → alias → Desktop name → Cursor workspaces →
active project → recent Cursor folder → Jarvis default.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

_ROOT = Path(__file__).resolve().parent.parent
_STORE = _ROOT / "memory" / "projects.json"
_HOME = Path.home().resolve()
_DESKTOP = (_HOME / "Desktop").resolve()
_DEFAULT = _ROOT

_THIS_PROJECT = {
    "este projeto",
    "this project",
    "projeto atual",
    "current project",
    "o projeto",
    "the project",
    "projeto",
    "project",
}

def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().replace("_", " ").replace("-", " ").split())


# Seed aliases for this machine's Jarvis tree. Merged under user file aliases.
# Include the folder name itself — Live often passes "Mark-LVI-main" from
# [ACTIVE CONTEXT] after a reconnect.
_SEED_ALIASES: dict[str, str] = {
    "jarvis2": str(_DEFAULT),
    "jarvis 2": str(_DEFAULT),
    "jarvis2.0": str(_DEFAULT),
    "jarvis 2.0": str(_DEFAULT),
    "mark lvi": str(_DEFAULT),
    "mark-lvi": str(_DEFAULT),
    "mark lvi main": str(_DEFAULT),
    "mark-lvi-main": str(_DEFAULT),
    "marklvimain": str(_DEFAULT),
    _norm(_DEFAULT.name): str(_DEFAULT),
    "jarvis": str(_DEFAULT),
}


@dataclass
class ResolveResult:
    path: Path | None = None
    candidates: list[Path] | None = None
    source: str = ""
    error: str = ""


def _safe_dir(path: Path | None) -> Path | None:
    if path is None:
        return None
    try:
        resolved = path.expanduser().resolve()
    except Exception:
        return None
    if not resolved.is_dir():
        return None
    try:
        resolved.relative_to(_HOME)
        return resolved
    except ValueError:
        try:
            resolved.relative_to(_DESKTOP)
            return resolved
        except ValueError:
            if resolved == _DEFAULT:
                return resolved
    return None


def _file_uri_to_path(uri: str) -> Path | None:
    text = (uri or "").strip()
    if not text.startswith("file:"):
        return None
    # file:///c%3A/Users/... or file:///C:/Users/...
    raw = unquote(text)
    raw = re.sub(r"^file:///", "", raw, count=1, flags=re.I)
    if re.match(r"^[A-Za-z]:", raw):
        return _safe_dir(Path(raw))
    if raw.startswith("/") and len(raw) > 2 and raw[2] == ":":
        # /c:/Users → c:/Users
        return _safe_dir(Path(raw[1:]))
    return _safe_dir(Path(raw))


def load_store() -> dict:
    data: dict = {"active": "", "aliases": {}}
    if _STORE.is_file():
        try:
            loaded = json.loads(_STORE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data["active"] = str(loaded.get("active") or "")
                aliases = loaded.get("aliases") or {}
                if isinstance(aliases, dict):
                    data["aliases"] = {
                        _norm(k): str(v) for k, v in aliases.items() if _norm(k) and v
                    }
        except (OSError, json.JSONDecodeError):
            pass
    # Seed fills gaps; user aliases win on conflict.
    merged = {**{_norm(k): v for k, v in _SEED_ALIASES.items()}, **data["aliases"]}
    data["aliases"] = merged
    return data


def save_store(data: dict) -> None:
    _STORE.parent.mkdir(parents=True, exist_ok=True)
    # Persist user/active state; keep aliases that differ from or extend seed.
    aliases = {}
    for key, value in (data.get("aliases") or {}).items():
        nk = _norm(key)
        if not nk or not value:
            continue
        aliases[nk] = str(value)
    payload = {
        "active": str(data.get("active") or ""),
        "aliases": aliases,
    }
    _STORE.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def set_active(path: Path, alias: str | None = None) -> Path | None:
    resolved = _safe_dir(path)
    if resolved is None:
        return None
    data = load_store()
    data["active"] = str(resolved)
    if alias:
        data["aliases"][_norm(alias)] = str(resolved)
    save_store(data)
    return resolved


def get_active() -> Path | None:
    data = load_store()
    return _safe_dir(Path(data["active"])) if data.get("active") else None


def desktop_folders(*, deep: bool = True) -> list[Path]:
    """Top-level Desktop folders, plus one level of children (e.g. jarvis2.0/Mark-LVI-main)."""
    if not _DESKTOP.is_dir():
        return []
    found: list[Path] = []
    seen: set[str] = set()

    def add(path: Path | None) -> None:
        safe = _safe_dir(path)
        if safe is None:
            return
        key = str(safe).lower()
        if key in seen:
            return
        seen.add(key)
        found.append(safe)

    try:
        for child in _DESKTOP.iterdir():
            if not child.is_dir() or child.name.startswith("."):
                continue
            add(child)
            if deep:
                try:
                    for grand in child.iterdir():
                        if grand.is_dir() and not grand.name.startswith("."):
                            add(grand)
                except OSError:
                    pass
    except OSError:
        return found
    return found


def cursor_folders() -> list[Path]:
    found: list[Path] = []
    seen: set[str] = set()

    def add(path: Path | None) -> None:
        if path is None:
            return
        key = str(path).lower()
        if key in seen:
            return
        seen.add(key)
        found.append(path)

    storage = (
        Path(os_environ_appdata()) / "Cursor" / "User" / "globalStorage" / "storage.json"
    )
    if storage.is_file():
        try:
            data = json.loads(storage.read_text(encoding="utf-8"))
            workspaces = (
                (data.get("profileAssociations") or {}).get("workspaces") or {}
            )
            if isinstance(workspaces, dict):
                for uri in workspaces.keys():
                    add(_file_uri_to_path(str(uri)))
        except (OSError, json.JSONDecodeError, TypeError):
            pass

    ws_root = Path(os_environ_appdata()) / "Cursor" / "User" / "workspaceStorage"
    if ws_root.is_dir():
        try:
            for child in ws_root.iterdir():
                meta = child / "workspace.json"
                if not meta.is_file():
                    continue
                try:
                    payload = json.loads(meta.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                folder = payload.get("folder") if isinstance(payload, dict) else None
                add(_file_uri_to_path(str(folder or "")))
        except OSError:
            pass
    return found


def os_environ_appdata() -> str:
    import os

    return os.environ.get("APPDATA", "")


def list_known() -> list[tuple[str, Path]]:
    """Label + path for project_context list."""
    data = load_store()
    rows: list[tuple[str, Path]] = []
    seen: set[str] = set()

    def add(label: str, path: Path | None) -> None:
        safe = _safe_dir(path) if path is not None else None
        if safe is None:
            return
        key = str(safe).lower()
        if key in seen:
            return
        seen.add(key)
        rows.append((label, safe))

    active = get_active()
    if active:
        add("active", active)
    for name, raw in sorted((data.get("aliases") or {}).items()):
        add(f"alias:{name}", Path(raw))
    for folder in desktop_folders():
        add(f"desktop:{folder.name}", folder)
    for folder in cursor_folders():
        add(f"cursor:{folder.name}", folder)
    add("default:jarvis", _DEFAULT)
    return rows


def _match_by_name(query: str, folders: list[Path]) -> list[Path]:
    q = _norm(query)
    if not q:
        return []
    exact: list[Path] = []
    partial: list[Path] = []
    for folder in folders:
        name = _norm(folder.name)
        if name == q:
            exact.append(folder)
        elif q in name or name in q:
            partial.append(folder)
    return exact or partial


def resolve_workspace(raw: str, *, touch_active: bool = True) -> ResolveResult:
    text = (raw or "").strip().strip('"').strip("'")
    if _norm(text) in _THIS_PROJECT:
        # "este projeto" / "this project" → treat as empty (use active chain)
        text = ""

    # 1) Absolute / expandable path
    if text:
        as_path = Path(text).expanduser()
        if as_path.is_absolute() or re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith("~"):
            safe = _safe_dir(as_path)
            if safe:
                if touch_active:
                    set_active(safe)
                return ResolveResult(path=safe, source="path")
            return ResolveResult(error="that path is missing or outside your user profile")

        data = load_store()

        # 2) Alias (exact or compact: "Mark-LVI-main" ↔ "mark lvi main")
        alias_key = _norm(text)
        compact = alias_key.replace(" ", "")
        aliases = data["aliases"]
        raw_alias = aliases.get(alias_key)
        if not raw_alias:
            for k, v in aliases.items():
                if _norm(k).replace(" ", "") == compact:
                    raw_alias = v
                    break
        if raw_alias:
            safe = _safe_dir(Path(raw_alias))
            if safe:
                if touch_active:
                    set_active(safe, alias=alias_key)
                return ResolveResult(path=safe, source="alias")

        # 2b) Active / default folder name (what Live copies from ACTIVE CONTEXT)
        active = get_active()
        for candidate in (active, _DEFAULT):
            if candidate is None:
                continue
            if _norm(candidate.name) == alias_key or _norm(candidate.name).replace(" ", "") == compact:
                if touch_active:
                    set_active(candidate, alias=alias_key)
                return ResolveResult(path=candidate, source="active_name")

        # 3) Desktop folder name (incl. one nested level)
        desk = _match_by_name(text, desktop_folders(deep=True))
        if len(desk) == 1:
            if touch_active:
                set_active(desk[0], alias=alias_key)
            return ResolveResult(path=desk[0], source="desktop")
        if len(desk) > 1:
            # Prefer the current active / default when it is among the matches.
            preferred = []
            for c in (active, _DEFAULT):
                if c is not None and c in desk:
                    preferred.append(c)
            if len(preferred) == 1:
                if touch_active:
                    set_active(preferred[0], alias=alias_key)
                return ResolveResult(path=preferred[0], source="desktop")
            return ResolveResult(
                candidates=desk[:8],
                error="more than one Desktop folder matches; say which path",
            )

        # 4) Cursor known folders by name
        curs = _match_by_name(text, cursor_folders())
        if len(curs) == 1:
            if touch_active:
                set_active(curs[0], alias=alias_key)
            return ResolveResult(path=curs[0], source="cursor")
        if len(curs) > 1:
            return ResolveResult(
                candidates=curs[:8],
                error="more than one Cursor project matches; say which path",
            )

        # 5) Last resort: if we already have an active project, keep it rather
        # than failing a reconnect that only passed the folder label.
        if active is not None:
            if touch_active:
                set_active(active, alias=alias_key)
            return ResolveResult(path=active, source="active_fallback")

        # Named but unresolved — do not silently fall through to default
        known = list_known()
        names = ", ".join(f"{label}={path}" for label, path in known[:12])
        return ResolveResult(
            error=(
                f"no project named {text!r}. Call project_context list or set. "
                f"Known: {names}"
            ),
        )

    # Empty input chain: 5 → 6 → 7
    active = get_active()
    if active:
        return ResolveResult(path=active, source="active")

    recent = cursor_folders()
    if recent:
        # profileAssociations iteration order is insertion; first entry is fine fallback
        if touch_active:
            set_active(recent[0])
        return ResolveResult(path=recent[0], source="cursor_recent")

    return ResolveResult(path=_DEFAULT, source="default")
