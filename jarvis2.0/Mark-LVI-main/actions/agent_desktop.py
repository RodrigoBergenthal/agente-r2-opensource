"""JARVIS tool: Agent Desktop reads a window and acts on a ref.

The model never supplies a pixel. A snapshot names each control with a ref
such as @s3tqs67o4htwhr:e8. click and set_value use that ref, then the same
window is read again. A stale ref or two matches stop without a click.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from core import outcome

_ACTION = "agent_desktop"
_REF = re.compile(r"^@[A-Za-z0-9]+:e[0-9]+$")
_WINDOW = re.compile(r"^w-[0-9]+$")
_COMBO = re.compile(r"^[A-Za-z0-9+]+$")
_MAX_LINES = 80
_LAST = {"window_id": "", "app": ""}
_CURSOR_APP = re.compile(r"(^|[/\\])cursor(\.exe)?$", re.I)


def _binary() -> str:
    machine = platform.machine().lower()
    name = "agent-desktop-win32-arm64.exe" if "arm" in machine else "agent-desktop-win32-x64.exe"
    bundled = Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "agent-desktop" / "bin" / name
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("agent-desktop")
    if found:
        return found
    raise FileNotFoundError("agent-desktop is not installed")


def _run(args: list[str], timeout: float, headed: bool = False) -> dict:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    command = [_binary()]
    if headed:
        command.append("--headed")
    command.extend(args)
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=flags,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"code": "TIMEOUT", "message": "agent-desktop timed out"}}
    except FileNotFoundError:
        return {"ok": False, "error": {"code": "MISSING", "message": "agent-desktop is not installed"}}
    text = (done.stdout or "").strip()
    if not text:
        err = (done.stderr or "").strip()[:240]
        return {"ok": False, "error": {"code": "EMPTY", "message": err or "agent-desktop returned nothing"}}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except json.JSONDecodeError:
                    continue
    return {"ok": False, "error": {"code": "BAD_JSON", "message": "agent-desktop did not return JSON"}}


def _code(payload: dict) -> str:
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "")
    return ""


def _message(payload: dict) -> str:
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or _code(payload) or "agent-desktop refused")
    return "agent-desktop refused"


def _refuse(payload: dict, **facts) -> str | None:
    if payload.get("ok"):
        return None
    code = _code(payload)
    if code == "AMBIGUOUS_TARGET":
        return outcome.ask(
            _ACTION,
            "more than one control matches; snapshot again and ask which ref",
            code=code,
            **facts,
        )
    if code in {"STALE_REF", "SNAPSHOT_NOT_FOUND"}:
        return outcome.failed(
            _ACTION,
            "that ref belongs to an old snapshot; read the window again and use a new ref",
            code=code,
            **facts,
        )
    return outcome.failed(_ACTION, _message(payload), code=code or "error", **facts)


def _clean(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _app(value: str) -> str | None:
    text = _clean(value, 120)
    if not text or text.startswith("-"):
        return None
    return text


def _remember(window_id: str, app: str) -> None:
    if window_id:
        _LAST["window_id"] = window_id
    if app:
        _LAST["app"] = app


def _target(params: dict) -> tuple[str, str]:
    window_id = str(params.get("window_id") or _LAST["window_id"] or "").strip()
    app = _app(str(params.get("app") or _LAST["app"] or "")) or ""
    if window_id and not _WINDOW.match(window_id):
        window_id = ""
    return window_id, app


def _scope(window_id: str, app: str) -> list[str]:
    args = []
    if window_id:
        args += ["--window-id", window_id]
    elif app:
        args += ["--app", app]
    return args


def _lines(tree: dict) -> list[str]:
    found: list[str] = []

    def walk(node: dict) -> None:
        ref = node.get("ref_id")
        name = _clean(node.get("name") or "", 80)
        actions = [
            str(item) for item in (node.get("available_actions") or [])
            if str(item) not in {"ScrollTo", "Scroll"}
        ]
        if isinstance(ref, str) and ref.startswith("@") and (name or actions):
            role = _clean(node.get("role") or "control", 24)
            states = ",".join(str(item) for item in (node.get("states") or []))
            piece = f"{ref} {role}"
            if name:
                piece += f" {name}"
            if actions:
                piece += f" [{','.join(actions)}]"
            if states:
                piece += f" ({states})"
            found.append(piece)
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    if isinstance(tree, dict):
        walk(tree)
    return found


def _controls(payload: dict) -> str:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    lines = _lines(data.get("tree") or {})
    extra = ""
    if len(lines) > _MAX_LINES:
        extra = f" | ... {len(lines) - _MAX_LINES} more"
        lines = lines[:_MAX_LINES]
    body = " | ".join(lines)
    if extra:
        body += extra
    return outcome.untrusted("desktop", body or "(no named controls)")


def _snapshot(window_id: str, app: str) -> dict:
    args = ["snapshot", *_scope(window_id, app), "-i", "--compact", "--max-depth", "6", "--timeout-ms", "8000"]
    return _run(args, timeout=12)


def _own_window(payload: dict) -> bool:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    title = str(window.get("title") or data.get("app") or "")
    return title.upper().startswith("JARVIS")


def _is_cursor(app: str = "", title: str = "") -> bool:
    app_text = str(app or "").strip()
    title_text = str(title or "").strip().lower()
    if app_text and _CURSOR_APP.search(Path(app_text).name):
        return True
    # Electron Agents / IDE windows expose almost no controls — do not drive them.
    return title_text.startswith("cursor") or "cursor agents" in title_text


def _cursor_blocked(**facts) -> str:
    return outcome.failed(
        _ACTION,
        "Cursor IDE cannot be driven by clicks — its chat UI has no usable "
        "accessibility tree. Call cursor_agent with prompt, mode, and workspace "
        "instead. Do not retry agent_desktop on Cursor.",
        code="CURSOR_USE_CLI",
        **facts,
    )


def _list_windows() -> str:
    payload = _run(["list-windows"], timeout=8)
    refused = _refuse(payload)
    if refused:
        return refused
    rows = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("title") or "", 120)
        if title.upper().startswith("JARVIS"):
            continue
        mark = "focused" if item.get("is_focused") else "open"
        if item.get("minimized"):
            mark = "minimized"
        app_name = str(item.get("app_name") or "")
        note = ""
        if _is_cursor(app_name, title):
            note = " [use cursor_agent — do not snapshot/click]"
        rows.append(
            f"{item.get('id')} {app_name} {mark} {title}{note}".strip()
        )
    if not rows:
        return outcome.failed(_ACTION, "no application window is open")
    return outcome.done(
        _ACTION,
        command="list_windows",
        windows=outcome.untrusted("desktop", " | ".join(rows[:40])),
        verified=True,
    )


def _read(params: dict) -> str:
    window_id, app = _target(params)
    if not window_id and not app:
        return outcome.failed(_ACTION, "name the window_id from list_windows, or the app")
    if _is_cursor(app):
        return _cursor_blocked(window_id=window_id, app=app)
    payload = _snapshot(window_id, app)
    refused = _refuse(payload, window_id=window_id, app=app)
    if refused:
        return refused
    if _own_window(payload):
        return outcome.failed(_ACTION, "that window is the assistant")
    data = payload["data"]
    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    found_id = str(window.get("id") or window_id)
    found_app = str(data.get("app") or app)
    found_title = str(window.get("title") or "")
    if _is_cursor(found_app, found_title):
        return _cursor_blocked(window_id=found_id, app=found_app)
    _remember(found_id, found_app)
    return outcome.done(
        _ACTION,
        command="snapshot",
        window_id=found_id,
        app=found_app,
        snapshot_id=str(data.get("snapshot_id") or ""),
        ref_count=data.get("ref_count") or 0,
        controls=_controls(payload),
        verified=True,
    )


def _find(params: dict) -> str:
    window_id, app = _target(params)
    text = _clean(params.get("text") or "", 80)
    if not text:
        return outcome.failed(_ACTION, "say which control to find")
    if not window_id and not app:
        return outcome.failed(_ACTION, "name the window_id from list_windows, or the app")
    if _is_cursor(app):
        return _cursor_blocked(window_id=window_id, app=app)
    payload = _run(
        ["find", *_scope(window_id, app), "--text", text, "--limit", "8", "--timeout-ms", "8000"],
        timeout=12,
    )
    refused = _refuse(payload, text=text)
    if refused:
        return refused
    data = payload.get("data")
    matches = data if isinstance(data, list) else (data or {}).get("matches") or (data or {}).get("elements") or []
    if isinstance(data, dict) and not matches:
        matches = _lines(data.get("tree") or data)
    lines = []
    if matches and isinstance(matches[0], str):
        lines = matches[:8]
    else:
        for item in matches:
            if isinstance(item, dict) and item.get("ref_id"):
                lines.append(f"{item.get('ref_id')} {item.get('role') or ''} {_clean(item.get('name') or '', 80)}".strip())
    if not lines:
        return outcome.failed(_ACTION, "that control is not in the accessibility tree", text=text)
    if len(lines) > 1:
        return outcome.ask(
            _ACTION,
            "which ref should be used",
            matches=outcome.untrusted("desktop", " | ".join(lines)),
        )
    return outcome.done(_ACTION, command="find", match=lines[0], verified=True)


def _after(window_id: str, app: str) -> str:
    if not window_id and not app:
        return ""
    payload = _snapshot(window_id, app)
    if not payload.get("ok") or _own_window(payload):
        return ""
    data = payload.get("data") or {}
    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    _remember(str(window.get("id") or window_id), str(data.get("app") or app))
    return _controls(payload)


def _value_landed(payload: dict, text: str) -> bool:
    if not payload.get("ok"):
        return False
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    disposition = data.get("disposition") if isinstance(data.get("disposition"), dict) else {}
    if disposition.get("delivery") == "delivered_verified":
        return True
    post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
    return bool(text) and text in str(post.get("value") or "")


def _act(command: str, params: dict) -> str:
    ref = str(params.get("ref") or "").strip()
    if command != "press" and not _REF.match(ref):
        return outcome.failed(
            _ACTION,
            "pass the full ref from the latest snapshot, such as @s3tqs67o4htwhr:e8",
        )
    window_id, app = _target(params)
    if _is_cursor(app):
        return _cursor_blocked(window_id=window_id, app=app, command=command)
    if command == "press":
        combo = str(params.get("key") or params.get("text") or "").strip()
        if not _COMBO.match(combo):
            return outcome.failed(_ACTION, "name one key combo such as return or ctrl+a")
        args = ["press", combo, *_scope(window_id, app)]
    elif command == "set_value":
        text = str(params.get("text") or "")
        if not text:
            return outcome.failed(_ACTION, "there is no text to write")
        if len(text.encode("utf-8")) > 10_000:
            return outcome.failed(_ACTION, "that text is longer than agent-desktop accepts")
        args = ["set-value", ref, "--timeout-ms", "8000", "--", text]
    elif command == "select":
        text = _clean(params.get("text") or "", 200)
        if not text:
            return outcome.failed(_ACTION, "name the option to select")
        args = ["select", ref, "--timeout-ms", "8000", "--", text]
    else:
        args = [command.replace("_", "-"), ref, "--timeout-ms", "8000"]
    payload = _run(args, timeout=15)
    if command == "set_value" and not _value_landed(payload, text):
        # Windows Notepad and other rich fields advertise SetValue and then
        # reject it. Typing is the path that actually inserts the text.
        payload = _run(
            ["type", ref, "--timeout-ms", "15000", "--", text],
            timeout=25,
            headed=True,
        )
    elif command in {"click", "check", "uncheck", "select"} and _code(payload) == "POLICY_DENIED":
        # A chat box or web control has no semantic invoke. Headless mode
        # then refuses the mouse. One headed retry uses the pointer.
        payload = _run(args, timeout=15, headed=True)
    refused = _refuse(payload, command=command, ref=ref)
    if refused:
        return refused
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    delivery = ""
    disposition = data.get("disposition")
    if isinstance(disposition, dict):
        delivery = str(disposition.get("delivery") or "")
    controls = _after(window_id, app)
    facts = {"command": command, "ref": ref, "delivery": delivery or "unknown"}
    if controls:
        facts["controls"] = controls
    if delivery == "delivered_verified":
        return outcome.done(_ACTION, verified=True, **facts)
    if delivery == "not_delivered":
        return outcome.done(_ACTION, verified=True, note="already in that state", **facts)
    return outcome.unverified(
        _ACTION,
        "the action was sent and the window was read again; say only what that new list shows",
        **facts,
    )


_MUTATING = frozenset({"click", "set_value", "press", "check", "uncheck", "select"})


def agent_desktop(parameters: dict, player=None, session_memory=None) -> str:
    from core import voice_confirm

    params = parameters or {}
    command = str(params.get("command") or "").strip().lower()
    print(f"[AgentDesktop] {command or 'missing'} window={params.get('window_id') or ''} ref={params.get('ref') or ''}")
    if command == "list_windows":
        return _list_windows()
    if command == "snapshot":
        return _read(params)
    if command == "find":
        return _find(params)
    if command in _MUTATING:
        ref = str(params.get("ref") or "").strip()
        wid = str(params.get("window_id") or params.get("app") or "a janela")
        summary = f"fazer {command} em {wid}"
        if command == "set_value":
            summary += f" (escrever texto)"
        blocked = voice_confirm.gate(
            session_memory,
            action=_ACTION,
            key=f"agent-desktop-{command}",
            summary=summary,
            params=params,
        )
        if blocked:
            return blocked
        return _act(command, params)
    return outcome.failed(
        _ACTION,
        "command must be list_windows, snapshot, find, click, set_value, press, check, uncheck, or select",
    )


TOOL = {
    "name": "agent_desktop",
    "description": (
        "Desktop hands. JARVIS decides; Agent Desktop reads one window's "
        "accessibility tree and acts on a ref from that tree. Never pass "
        "pixels. command=list_windows first. command=snapshot with the "
        "window_id (never the JARVIS window). Each control comes back with "
        "a ref such as @s3tqs67o4htwhr:e8. command=click, check, uncheck, "
        "and select use that exact ref. A chat box or web control that cannot "
        "be invoked is clicked with the pointer. command=set_value writes a field; "
        "on Windows this is the text path, because keystroke typing is "
        "refused without moving the cursor. command=press sends one combo "
        "such as return. command=find looks up text inside the window and "
        "does not click. A stale ref or two matches does nothing: snapshot "
        "again or ask. After click and set_value the same window is read "
        "again. Say it worked only when that new list shows the change. "
        "A control that is not in the list is not clicked. "
        "click/set_value/press/check/uncheck/select: ask the user by voice "
        "first ('posso…?'); after they say yes, call again with confirmed=yes. "
        "list_windows/snapshot/find do not need that. "
        "Never use this tool on Cursor.exe — coding goes to cursor_agent. "
        "For website open/click/type inside Chrome/Edge/Firefox, use "
        "browser_control instead — do not snapshot the browser for page UI."
    ),
    "brief": (
        "Native Windows apps by accessibility ref. Snapshot first. "
        "No Cursor IDE, no browser page UI (use browser_control), no pixels."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "command": {
                "type": "STRING",
                "description": "list_windows | snapshot | find | click | set_value | press | check | uncheck | select",
            },
            "window_id": {
                "type": "STRING",
                "description": "Window id from list_windows, such as w-1376380. Required for snapshot when several windows are open.",
            },
            "app": {
                "type": "STRING",
                "description": "Process name from list_windows, such as notepad.exe. Used when window_id is absent.",
            },
            "ref": {
                "type": "STRING",
                "description": "Full ref from the latest snapshot, such as @s3tqs67o4htwhr:e8. Required for click, set_value, check, uncheck, and select.",
            },
            "text": {
                "type": "STRING",
                "description": "Text for set_value, the option for select, or the words for find.",
            },
            "key": {
                "type": "STRING",
                "description": "Key combo for press, such as return or ctrl+a.",
            },
            "confirmed": {
                "type": "STRING",
                "description": (
                    "For click/set_value/press/check/uncheck/select: pass yes "
                    "after the user said yes by voice. Omit on the first call."
                ),
            },
        },
        "required": ["command"],
    },
    "handler": agent_desktop,
}
