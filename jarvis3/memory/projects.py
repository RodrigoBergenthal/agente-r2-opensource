"""Thread-safe ProjectContextManager for Jarvis 3.0.

Ported and hardened from Jarvis 2.0's project_context/_project_resolve:
- Strict allowed_roots boundary checks on all resolved paths.
- Thread-safe store access with atomic JSON persistence (temp file + os.replace).
- Zero silent active_fallback: unresolved explicit names always fail cleanly.
- Native integration with Jarvis 3.0 Outcome, EventBus, and SessionLedger.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Any

from jarvis3.events import BaseEvent, EventBus
from jarvis3.orchestrator.outcome import Outcome, ask, done, failed, wrap_untrusted

if TYPE_CHECKING:
    from jarvis3.ledger.store import SessionLedger

_THIS_PROJECT: frozenset[str] = frozenset(
    {
        "este projeto",
        "projeto atual",
        "this project",
        "current project",
    }
)

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _norm(text: str) -> str:
    """Normalize a project name or alias for case/separator-insensitive matching."""
    return " ".join(str(text or "").lower().replace("_", " ").replace("-", " ").split())


def _path_key(path: Path) -> str:
    """Case-normalized key suitable for deduplicating resolved paths."""
    return os.path.normcase(str(path))


def _looks_like_explicit_path(text: str) -> bool:
    if not text:
        return False
    if text.startswith("~") or _WINDOWS_DRIVE_RE.match(text):
        return True
    try:
        return Path(text).expanduser().is_absolute()
    except OSError:
        return False


def _match_by_name(query: str, folders: Sequence[Path]) -> list[Path]:
    """Match a spoken/typed project name against discovered folders.

    Exact matches (normalized or whitespace-compacted) take precedence over
    substring matches. Never matches `folder_name in query` to avoid false
    positives on unknown project names.
    """
    q = _norm(query)
    if not q:
        return []
    q_compact = q.replace(" ", "")
    exact: list[Path] = []
    partial: list[Path] = []
    for folder in folders:
        name = _norm(folder.name)
        name_compact = name.replace(" ", "")
        if name == q or name_compact == q_compact:
            exact.append(folder)
        elif q in name or q_compact in name_compact:
            partial.append(folder)
    return exact or partial


@dataclass(frozen=True)
class ResolveResult:
    """Immutable result of resolving a project name, alias, or path."""

    path: Path | None = None
    source: str = ""
    candidates: tuple[Path, ...] = ()
    error: str = ""


class ProjectContextManager:
    """Thread-safe active project workspace manager backed by projects.json."""

    def __init__(
        self,
        store_path: Path | str,
        *,
        search_roots: Sequence[Path] = (),
        allowed_roots: Sequence[Path] | None = None,
        event_bus: EventBus | None = None,
        ledger: SessionLedger | None = None,
    ) -> None:
        self._store_path = Path(store_path)
        self._search_roots: tuple[Path, ...] = self._normalize_roots(search_roots)
        if allowed_roots is None:
            self._allowed_roots: tuple[Path, ...] = self._normalize_roots(
                (Path.home(), *self._search_roots)
            )
        else:
            self._allowed_roots = self._normalize_roots(allowed_roots)
        self._event_bus = event_bus
        self._ledger = ledger
        self._lock = threading.Lock()

    @staticmethod
    def _normalize_roots(roots: Sequence[Path | str]) -> tuple[Path, ...]:
        normalized: list[Path] = []
        seen: set[str] = set()
        for raw_root in roots:
            try:
                resolved = Path(raw_root).expanduser().resolve()
            except OSError:
                continue
            key = _path_key(resolved)
            if key in seen:
                continue
            seen.add(key)
            normalized.append(resolved)
        return tuple(normalized)

    def _is_within_allowed(self, resolved: Path) -> bool:
        for root in self._allowed_roots:
            if resolved.is_relative_to(root):
                return True
        return False

    def _safe_dir(self, path: Path | None) -> Path | None:
        if path is None:
            return None
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            return None
        if not resolved.is_dir():
            return None
        if not self._is_within_allowed(resolved):
            return None
        return resolved

    def _load_store_unlocked(self) -> dict[str, Any]:
        data: dict[str, Any] = {"active": "", "aliases": {}}
        if not self._store_path.is_file():
            return data
        try:
            loaded = json.loads(self._store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return data
        if not isinstance(loaded, dict):
            return data
        data["active"] = str(loaded.get("active") or "")
        raw_aliases = loaded.get("aliases")
        if isinstance(raw_aliases, dict):
            data["aliases"] = {
                _norm(k): str(v)
                for k, v in raw_aliases.items()
                if _norm(k) and v
            }
        return data

    def _save_store_unlocked(self, data: dict[str, Any]) -> None:
        self._store_path.parent.mkdir(parents=True, exist_ok=True)
        aliases: dict[str, str] = {}
        for key, value in (data.get("aliases") or {}).items():
            nk = _norm(key)
            if nk and value:
                aliases[nk] = str(value)
        payload = {
            "active": str(data.get("active") or ""),
            "aliases": aliases,
        }
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._store_path.parent,
                prefix=f".{self._store_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())

            last_exc: PermissionError | None = None
            for attempt in range(5):
                try:
                    os.replace(tmp_path, self._store_path)
                    tmp_path = None
                    last_exc = None
                    break
                except PermissionError as exc:
                    last_exc = exc
                    time.sleep(0.002 * (attempt + 1))
            if last_exc is not None:
                raise last_exc
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _discover_folders(self) -> list[Path]:
        """Discover safe directories up to two levels under search_roots."""
        found: list[Path] = []
        seen: set[str] = set()

        def add(candidate: Path) -> None:
            safe = self._safe_dir(candidate)
            if safe is None:
                return
            key = _path_key(safe)
            if key in seen:
                return
            seen.add(key)
            found.append(safe)

        for root in self._search_roots:
            if not root.is_dir():
                continue
            try:
                children = sorted(root.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                continue
            for child in children:
                if not child.is_dir() or child.name.startswith("."):
                    continue
                add(child)
                try:
                    grandchildren = sorted(child.iterdir(), key=lambda p: p.name.lower())
                except OSError:
                    continue
                for grand in grandchildren:
                    if grand.is_dir() and not grand.name.startswith("."):
                        add(grand)

        return found

    def get_active(self) -> Path | None:
        """Return the currently active project directory, or None if unset/invalid."""
        with self._lock:
            data = self._load_store_unlocked()
        active_raw = data.get("active") or ""
        if not active_raw:
            return None
        return self._safe_dir(Path(active_raw))

    def resolve(self, raw: str = "") -> ResolveResult:
        """Resolve a project name, alias, or absolute path without mutating state.

        Never silently falls back to the active project when an explicit name or
        path cannot be resolved.
        """
        text = (raw or "").strip().strip('"').strip("'")
        norm_text = _norm(text)

        with self._lock:
            data = self._load_store_unlocked()

        # 1) Empty or explicit current-project phrase -> active project only.
        if not text or norm_text in _THIS_PROJECT:
            active_raw = data.get("active") or ""
            active = self._safe_dir(Path(active_raw)) if active_raw else None
            if active is not None:
                return ResolveResult(path=active, source="active")
            return ResolveResult(path=None, error="no active project")

        # 2) Explicit absolute / expandable path -> validate directory + allowed_roots.
        if _looks_like_explicit_path(text):
            try:
                resolved = Path(text).expanduser().resolve()
            except OSError:
                return ResolveResult(path=None, error=f"invalid project path: {text}")
            if not resolved.is_dir():
                return ResolveResult(path=None, error=f"project path does not exist: {text}")
            if not self._is_within_allowed(resolved):
                return ResolveResult(
                    path=None,
                    error=f"project path is outside allowed roots: {text}",
                )
            return ResolveResult(path=resolved, source="path")

        # 3) Registered alias (normalized or whitespace-compacted).
        compact = norm_text.replace(" ", "")
        aliases: dict[str, str] = data.get("aliases") or {}
        raw_alias = aliases.get(norm_text)
        if not raw_alias:
            for key, value in aliases.items():
                if _norm(key).replace(" ", "") == compact:
                    raw_alias = value
                    break
        if raw_alias:
            safe_alias = self._safe_dir(Path(raw_alias))
            if safe_alias is not None:
                return ResolveResult(path=safe_alias, source="alias")

        # 4) Folder discovery in search_roots.
        matches = _match_by_name(text, self._discover_folders())
        if len(matches) == 1:
            return ResolveResult(path=matches[0], source="search_root")
        if len(matches) > 1:
            return ResolveResult(
                path=None,
                candidates=tuple(matches),
                error="multiple projects match",
            )

        # 5) Explicit query did not match anything: fail cleanly (NO active_fallback).
        return ResolveResult(path=None, error=f"project not found: {text}")

    def show(self) -> Outcome:
        """Return an Outcome describing the current active project."""
        active = self.get_active()
        if active is None:
            return failed(
                "Nenhum projeto ativo no momento.",
                error_code="NO_ACTIVE_PROJECT",
                recoverable=True,
            )
        return done(
            f"Projeto ativo: {active.name}.",
            meta={"active": str(active), "name": active.name},
        )

    def list_projects(self) -> Outcome:
        """List active project, registered aliases, and discovered search_roots folders."""
        with self._lock:
            data = self._load_store_unlocked()

        rows: list[tuple[str, Path]] = []
        seen: set[str] = set()

        def add_row(label: str, candidate: Path | None) -> None:
            safe = self._safe_dir(candidate) if candidate is not None else None
            if safe is None:
                return
            key = _path_key(safe)
            if key in seen:
                return
            seen.add(key)
            rows.append((label, safe))

        active_raw = data.get("active") or ""
        if active_raw:
            add_row("active", Path(active_raw))

        for alias_name, raw_target in sorted((data.get("aliases") or {}).items()):
            add_row(f"alias:{alias_name}", Path(raw_target))

        for folder in self._discover_folders():
            add_row(f"folder:{folder.name}", folder)

        body = " | ".join(f"{label} -> {path}" for label, path in rows)
        wrapped = wrap_untrusted("projects", body)
        summary = (
            f"Encontrei {len(rows)} projeto(s)."
            if rows
            else "Nenhum projeto conhecido encontrado."
        )
        return done(
            summary,
            untrusted_payload=wrapped,
            meta={
                "count": len(rows),
                "projects": [{"label": label, "path": str(path)} for label, path in rows],
            },
        )

    def set_project(self, name_or_path: str, *, alias: str = "") -> Outcome:
        """Resolve and persist the active project, publishing EventBus and Ledger events."""
        raw_input = (name_or_path or "").strip()
        if not raw_input:
            return failed(
                "Informe o nome ou caminho do projeto.",
                error_code="PROJECT_NOT_FOUND",
                recoverable=True,
            )

        result = self.resolve(raw_input)
        if result.candidates:
            choices = " | ".join(str(p) for p in result.candidates)
            return ask(
                f"Encontrei {len(result.candidates)} projetos parecidos. Qual deles você quer usar?",
                untrusted_payload=wrap_untrusted("projects", choices),
                meta={
                    "candidates": [str(p) for p in result.candidates],
                    "error": result.error,
                },
            )

        if result.path is None:
            return failed(
                result.error or "Projeto não encontrado.",
                error_code="PROJECT_NOT_FOUND",
                recoverable=True,
                meta={"query": raw_input, "error": result.error},
            )

        resolved_path = result.path
        clean_alias = (alias or "").strip()
        label = clean_alias or resolved_path.name

        with self._lock:
            data = self._load_store_unlocked()
            data["active"] = str(resolved_path)
            if clean_alias:
                data["aliases"][_norm(clean_alias)] = str(resolved_path)
            self._save_store_unlocked(data)

        if self._event_bus is not None:
            self._event_bus.publish(
                BaseEvent(
                    event_type="project_changed",
                    payload={
                        "name": label,
                        "path": str(resolved_path),
                        "locked_by_job_id": "",
                    },
                )
            )

        if self._ledger is not None:
            self._ledger.append(
                "project_changed",
                {"project": str(resolved_path), "name": label},
            )

        return done(
            f"Projeto ativo definido para {label}.",
            meta={
                "active": str(resolved_path),
                "name": label,
                "source": result.source,
            },
        )


__all__ = [
    "ProjectContextManager",
    "ResolveResult",
]
