"""JARVIS tool: show, list, or set the active coding project workspace."""
from __future__ import annotations

from pathlib import Path

from actions._project_resolve import (
    get_active,
    list_known,
    resolve_workspace,
    set_active,
)
from core import outcome

_ACTION = "project_context"


def project_context(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    command = str(params.get("command") or "show").strip().lower()
    print(f"[ProjectContext] {command}")

    if command == "show":
        active = get_active()
        if active is None:
            return outcome.failed(
                _ACTION,
                "no active project yet — call project_context set with a name or path",
            )
        return outcome.done(
            _ACTION,
            command="show",
            active=str(active),
            verified=True,
        )

    if command == "list":
        rows = list_known()
        if not rows:
            return outcome.failed(_ACTION, "no projects found on Desktop or in Cursor history")
        body = " | ".join(f"{label} -> {path}" for label, path in rows[:40])
        return outcome.done(
            _ACTION,
            command="list",
            projects=outcome.untrusted("projects", body),
            verified=True,
        )

    if command == "set":
        name = str(params.get("name") or "").strip()
        path_raw = str(params.get("path") or params.get("workspace") or "").strip()
        raw = path_raw or name
        if not raw:
            return outcome.failed(
                _ACTION,
                "pass name (spoken project name) or path (folder) to set as active",
            )
        result = resolve_workspace(raw, touch_active=True)
        if result.candidates:
            choices = " | ".join(str(p) for p in result.candidates)
            return outcome.ask(
                _ACTION,
                result.error or "which project folder",
                candidates=outcome.untrusted("projects", choices),
            )
        if result.path is None:
            return outcome.failed(_ACTION, result.error or "could not resolve that project")
        # If the user gave a friendly name different from the path, keep the alias.
        if name and not Path(name).expanduser().is_absolute():
            set_active(result.path, alias=name)
        if session_memory is not None:
            try:
                label = name or result.path.name
                session_memory.set_project(str(result.path), label)
            except Exception as exc:
                print(f"[ProjectContext] session_memory sync skipped: {exc}")
        return outcome.done(
            _ACTION,
            command="set",
            active=str(result.path),
            source=result.source,
            verified=True,
        )

    return outcome.failed(_ACTION, "command must be show, list, or set")


TOOL = {
    "name": "project_context",
    "description": (
        "Active coding project for cursor_agent. command=show returns the "
        "current folder. command=list returns known projects from aliases, "
        "Desktop, and Cursor history. command=set makes a project active: "
        "pass name (jarvis2, plataformaGames) or path. When the user says "
        "trabalha no X / projeto X, call set before cursor_agent. Later "
        "cursor_agent calls can omit workspace and use the active project."
    ),
    "brief": "Show, list, or set the active project workspace for coding.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "command": {
                "type": "STRING",
                "description": "show | list | set (default: show)",
            },
            "name": {
                "type": "STRING",
                "description": "Spoken project name for set, such as jarvis2.",
            },
            "path": {
                "type": "STRING",
                "description": "Absolute folder path for set when known.",
            },
        },
        "required": ["command"],
    },
    "handler": project_context,
}
