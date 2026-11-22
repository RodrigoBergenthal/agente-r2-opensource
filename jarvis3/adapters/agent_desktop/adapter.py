"""AgentDesktopAdapter for Jarvis 3.0 (P0.5.3).

Ported and hardened from the legacy agent_desktop action into a non-blocking
BaseAdapter with:
- Async subprocess CLI runner (CREATE_NO_WINDOW on Windows) + injectable runner
  for 100% offline deterministic tests.
- Safety guards on *mutating* commands only: OWN_WINDOW_BLOCKED (JARVIS) and
  CURSOR_USE_CLI (Cursor IDE -> redirect to code_agent). Read-only commands
  (`list_windows`, `snapshot`, `find`) are allowed on Cursor and the Jarvis HUD
  so voice requests like "ver minha tela" can actually read the screen.
- Selective ConfirmPolicy gating (ONLY destructive actions require voice
  confirmation; read-only and normal UI actions execute freely).
- PtBrTextInjector fallback for rich Windows text controls (preserving pt-BR
  diacritics and restoring the prior clipboard).
- Thread-safe tracking of the last active desktop target and `desktop_ui`
  resource lock enforcement.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from jarvis3.jobs.contracts import (
    Artifact,
    BaseAdapter,
    CancelAck,
    EventEmitter,
    HealthStatus,
    JobHandle,
    JobResult,
    JobSnapshot,
    JobSpec,
    JobState,
)
from jarvis3.orchestrator.confirm_policy import ConfirmPolicy
from jarvis3.orchestrator.outcome import Outcome, unwrap_untrusted, wrap_untrusted
from jarvis3.ptbr.injector import ClipboardBackend, PtBrTextInjector
from jarvis3.ptbr.normalizer import detect_ascii_loss, has_ptbr_diacritics, normalize_ptbr

_READ_ARTIFACT_COMMANDS: frozenset[str] = frozenset(
    {"list_windows", "snapshot", "find", "clipboard_get", "read_selection"}
)
_ARTIFACT_LABELS: dict[str, str] = {
    "list_windows": "Janelas abertas",
    "snapshot": "Snapshot desktop",
    "find": "Controles encontrados",
    "clipboard_get": "Clipboard",
    "read_selection": "Texto selecionado",
}

AGENT_DESKTOP_COMMANDS: frozenset[str] = frozenset(
    {
        "list_windows",
        "snapshot",
        "find",
        "clipboard_get",
        "read_selection",
        "open_app",
        "click",
        "set_value",
        "press",
        "check",
        "uncheck",
        "select",
    }
)

# Safe alias → executable (no shell). Unknown names must look like *.exe and resolve via which().
_OPEN_APP_ALIASES: dict[str, str] = {
    "notepad": "notepad.exe",
    "bloco de notas": "notepad.exe",
    "bloco notas": "notepad.exe",
    "notas": "notepad.exe",
    "calc": "calc.exe",
    "calculadora": "calc.exe",
    "explorer": "explorer.exe",
    "explorador": "explorer.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
}
_OPEN_APP_EXE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.exe$", re.IGNORECASE)
_LAUNCH_VERIFY_S = 4.0

_SELECTION_HINT_RE = re.compile(
    r"\b("
    r"selecionad[oa]s?|selecion(ar|ei|ou|a)|selection|selected|"
    r"palavra\s+selecion|texto\s+selecion|highlight|clipboard|area\s+de\s+transferencia"
    r")\b",
    re.IGNORECASE,
)
_SPARSE_CONTROL_MARKERS: tuple[str, ...] = (
    "(no named controls)",
    "ref_count=0",
)

_MUTATING_COMMANDS: frozenset[str] = frozenset(
    {"click", "set_value", "press", "check", "uncheck", "select"}
)

_REF_RE = re.compile(r"^@[A-Za-z0-9]+:e[0-9]+$")
_WINDOW_RE = re.compile(r"^w-[0-9]+$")
_COMBO_RE = re.compile(r"^[A-Za-z0-9+_-]+$")
_CURSOR_APP_RE = re.compile(r"(^|[/\\])cursor(\.exe)?$", re.I)

_DESTRUCTIVE_COMBOS: frozenset[str] = frozenset(
    {"alt+f4", "delete", "del", "shift+delete", "shift+del", "ctrl+w"}
)

_DESTRUCTIVE_KEYWORDS: tuple[str, ...] = (
    "apagar",
    "excluir",
    "deletar",
    "delete",
    "remove",
    "remover",
    "formatar",
    "desligar",
    "reiniciar",
    "shutdown",
    "restart",
    "enviar",
    "send",
)

_DESTRUCTIVE_KEYWORD_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(kw) for kw in _DESTRUCTIVE_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

_MAX_LINES = 80
_MAX_TEXT_BYTES = 10_000
_DESKTOP_RESOURCE_LOCK = "desktop_ui"

CliRunner = Callable[[list[str], float, bool], Awaitable[dict[str, Any]] | dict[str, Any]]


def _fold_ascii(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[_-]+", " ", stripped).lower().strip()


def infer_desktop_command(text: str) -> str:
    """Map free-text instruction / intent to a valid agent_desktop command.

    Returns empty string when no confident mapping exists.
    """
    folded = _fold_ascii(text)
    if not folded:
        return ""
    if folded in AGENT_DESKTOP_COMMANDS:
        return folded
    for cmd in sorted(AGENT_DESKTOP_COMMANDS, key=len, reverse=True):
        if folded.startswith(f"{cmd} ") or folded.endswith(f" {cmd}"):
            return cmd

    # Natural-language aliases from Live / voice (pt-BR + en).
    screen_verbs = (
        "snapshot",
        "screenshot",
        "screen shot",
        "screen",
        "captura",
        "print",
        "ver",
        "veja",
        "olha",
        "olhar",
        "ler",
        "mostra",
        "mostrar",
    )
    if "snapshot" in folded or "screenshot" in folded or "screen shot" in folded:
        return "snapshot"
    if ("tela" in folded or "screen" in folded) and any(v in folded for v in screen_verbs):
        return "snapshot"
    if "captura" in folded and ("tela" in folded or "ecra" in folded or "écran" in folded):
        return "snapshot"
    if any(
        token in folded
        for token in (
            "list_windows",
            "list windows",
            "listar janela",
            "lista janela",
            "quais janela",
            "janelas abertas",
        )
    ):
        return "list_windows"
    # "abre X e cola Y" must open first — open_app is checked before paste/type.
    open_hints = (
        "open_app",
        "open app",
        "abre ",
        "abrir ",
        "abra ",
        "abre o ",
        "abrir o ",
        "abre um ",
        "abrir um ",
        "abre uma ",
        "abrir uma ",
        "open ",
        "launch ",
        "inicia ",
        "iniciar ",
    )
    if any(token in folded for token in open_hints):
        return "open_app"
    if any(token in folded for token in ("set_value", "digita", "digitar", "escreve", "escrever", "cola ", "colar")):
        return "set_value"
    if any(
        token in folded
        for token in (
            "clipboard_get",
            "clipboard get",
            "ler clipboard",
            "le clipboard",
            "ler a area de transferencia",
            "le a area de transferencia",
            "o que tem no clipboard",
            "conteudo do clipboard",
        )
    ):
        return "clipboard_get"
    if any(
        token in folded
        for token in (
            "read_selection",
            "read selection",
            "texto selecionado",
            "palavra selecionada",
            "selecao atual",
            "o que eu selecionei",
            "o que selecionei",
            "ler selecao",
            "le selecao",
            "ler a selecao",
            "le a selecao",
        )
    ):
        return "read_selection"
    if any(token in folded for token in ("find ", "encontrar", "procura", "procurar", "localiza")):
        return "find"
    if any(token in folded for token in ("click", "clica", "clicar")):
        return "click"
    if any(token in folded for token in ("press", "pressiona", "aperta", "tecla")):
        return "press"
    if "uncheck" in folded or "desmarca" in folded:
        return "uncheck"
    if "check" in folded or "marca " in folded or folded.endswith(" marca"):
        return "check"
    # Dropdown/list select (after read_selection aliases above).
    if "select" in folded or "seleciona" in folded:
        return "select"
    return ""


def resolve_open_app_target(*texts: str) -> str | None:
    """Resolve a user/Live app name to a safe executable basename, or None."""
    blob = " ".join(str(t or "") for t in texts)
    folded = _fold_ascii(blob)
    if not folded:
        return None
    # Prefer longer aliases first (bloco de notas before notas).
    for alias, exe in sorted(_OPEN_APP_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True):
        if alias in folded or folded == alias:
            return exe
    # Explicit *.exe token in the text.
    for token in re.findall(r"[A-Za-z0-9._-]+\.exe", blob, flags=re.IGNORECASE):
        if _OPEN_APP_EXE_RE.match(token):
            return token.lower()
    return None


def _process_name_running(exe_name: str) -> bool:
    """Best-effort check that a process with this image name is running (Windows)."""
    target = (exe_name or "").strip().lower()
    if not target:
        return False
    if platform.system() != "Windows":
        return False
    try:
        completed = subprocess.run(
            [
                "tasklist",
                "/FI",
                f"IMAGENAME eq {target}",
                "/FO",
                "CSV",
                "/NH",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
    except Exception:
        return False
    out = (completed.stdout or "").lower()
    return target in out and "info:" not in out


def wants_selected_text(*texts: str) -> bool:
    """True when the user/Live prompt is asking about on-screen selected text."""
    blob = " ".join(str(t or "") for t in texts).strip()
    if not blob:
        return False
    return bool(_SELECTION_HINT_RE.search(blob))


def _is_sparse_controls(controls_payload: str) -> bool:
    """True when the accessibility tree has essentially no readable control text."""
    inner = (controls_payload or "").lower()
    return any(marker in inner for marker in _SPARSE_CONTROL_MARKERS)


def _is_confirmed(params: dict[str, Any]) -> bool:
    raw = params.get("confirmed")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in {"yes", "true", "1", "sim", "y"}
    return bool(raw)


def is_destructive_action(
    command: str,
    params: dict[str, Any] | None = None,
    *,
    risk_level: int = 0,
) -> bool:
    """Return True only when an agent_desktop action is destructive or elevated-risk.

    - Read-only commands (`list_windows`, `snapshot`, `find`) and ordinary UI
      interactions (`set_value`, normal `click`, `select`, `check`, `uncheck`,
      `press return`) return False unless `risk_level >= 1`.
    - `press` with a combo in `_DESTRUCTIVE_COMBOS` returns True.
    - `click` whose `label`, `control_name`, or `text` contains a keyword from
      `_DESTRUCTIVE_KEYWORDS` returns True.
    """
    if risk_level >= 1:
        return True

    cmd = (command or "").strip().lower()
    data = params or {}

    if cmd == "press":
        combo = re.sub(
            r"\s+",
            "",
            str(data.get("key") or data.get("text") or "").strip().lower(),
        )
        return combo in _DESTRUCTIVE_COMBOS

    if cmd == "click":
        for field_name in ("label", "control_name", "text"):
            raw_val = data.get(field_name)
            if not raw_val:
                continue
            folded = _fold_ascii(str(raw_val))
            if folded and _DESTRUCTIVE_KEYWORD_RE.search(folded):
                return True
        return False

    return False


def _discover_binary(binary_path: str | Path | None = None) -> str | None:
    if binary_path is not None:
        candidate = Path(binary_path)
        return str(candidate) if candidate.is_file() else None

    machine = platform.machine().lower()
    exe_name = (
        "agent-desktop-win32-arm64.exe"
        if "arm" in machine
        else "agent-desktop-win32-x64.exe"
    )
    appdata = os.environ.get("APPDATA", "")
    if appdata:
        bundled = Path(appdata) / "npm" / "node_modules" / "agent-desktop" / "bin" / exe_name
        if bundled.is_file():
            return str(bundled)

    found = shutil.which("agent-desktop")
    return found if found else None


def resolve_agent_desktop_home(
    state_home: str | Path | None = None,
    *,
    env: dict[str, str] | None = None,
) -> Path | None:
    """Resolve a process-owned AGENT_DESKTOP_HOME directory.

    Prefer an explicit ``state_home``, then an existing absolute
    ``AGENT_DESKTOP_HOME`` in the environment. Relative / empty values are
    ignored so the CLI does not inherit a broken foreign-owned default.
    """
    if state_home is not None:
        try:
            return Path(state_home).expanduser().resolve()
        except OSError:
            return None

    lookup = env if env is not None else os.environ
    raw = str(lookup.get("AGENT_DESKTOP_HOME") or "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        return None
    try:
        return candidate.resolve()
    except OSError:
        return None


def ensure_agent_desktop_home(
    state_home: str | Path,
    *,
    env: dict[str, str] | None = None,
) -> Path:
    """Create ``state_home`` and export it as ``AGENT_DESKTOP_HOME``.

    agent-desktop refuses state roots owned by a foreign Windows principal.
    Pointing the CLI at a Jarvis-managed data directory avoids reusing a
    shared ``~/.agent-desktop`` that may have been created elevated.
    """
    target = Path(state_home).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    absolute = str(target)
    if env is None:
        os.environ["AGENT_DESKTOP_HOME"] = absolute
    else:
        env["AGENT_DESKTOP_HOME"] = absolute
    return target


def _parse_cli_json(stdout_text: str, stderr_text: str) -> dict[str, Any]:
    text = (stdout_text or "").strip()
    if not text:
        err = (stderr_text or "").strip()[:240]
        return {
            "ok": False,
            "error": {
                "code": "EMPTY",
                "message": err or "agent-desktop returned nothing",
            },
        }
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    return {
        "ok": False,
        "error": {"code": "BAD_JSON", "message": "agent-desktop did not return JSON"},
    }


def _payload_code(payload: dict[str, Any]) -> str:
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("code") or "")
    return ""


def _payload_message(payload: dict[str, Any]) -> str:
    err = payload.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or _payload_code(payload) or "agent-desktop refused")
    return "agent-desktop refused"


def _clean(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _clean_app(value: str) -> str | None:
    text = _clean(value, 120)
    if not text or text.startswith("-"):
        return None
    return text


def _scope(window_id: str, app: str) -> list[str]:
    if window_id:
        return ["--window-id", window_id]
    if app:
        return ["--app", app]
    return []


def _extract_lines(tree: Any) -> list[str]:
    found: list[str] = []

    def walk(node: dict[str, Any]) -> None:
        ref = node.get("ref_id")
        name = _clean(node.get("name") or "", 80)
        actions = [
            str(item)
            for item in (node.get("available_actions") or [])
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


def _find_control_value_in_tree(tree: Any, target_ref: str) -> str | None:
    if not isinstance(tree, dict):
        return None
    if tree.get("ref_id") == target_ref:
        for key in ("value", "text", "name"):
            val = tree.get(key)
            if val is not None and str(val) != "":
                return str(val)
        return None
    for child in tree.get("children") or []:
        found = _find_control_value_in_tree(child, target_ref)
        if found is not None:
            return found
    return None


_EDITABLE_ROLES: frozenset[str] = frozenset(
    {
        "document",
        "edit",
        "editor",
        "text",
        "richedit",
        "textpattern",
        "editabletext",
    }
)
_EDITABLE_ACTIONS: frozenset[str] = frozenset(
    {
        "setvalue",
        "setfocus",
        "value",
        "focus",
        "type",
    }
)


def _pick_editable_ref(tree: Any) -> str | None:
    """Pick the best editable control ref from an accessibility tree (Notepad Document, etc.)."""
    best_ref: str | None = None
    best_score = -1

    def walk(node: dict[str, Any]) -> None:
        nonlocal best_ref, best_score
        ref = node.get("ref_id")
        if isinstance(ref, str) and _REF_RE.match(ref.strip()):
            role = _fold_ascii(str(node.get("role") or ""))
            actions = {
                _fold_ascii(str(a))
                for a in (node.get("available_actions") or [])
            }
            states = {_fold_ascii(str(s)) for s in (node.get("states") or [])}
            score = 0
            if role in _EDITABLE_ROLES:
                score += 5
            if role == "document":
                score += 3
            if actions & _EDITABLE_ACTIONS:
                score += 2
            if "focused" in states or "focusable" in states:
                score += 1
            if "offscreen" in states:
                score -= 4
            if score > best_score:
                best_score = score
                best_ref = ref.strip()
        for child in node.get("children") or []:
            if isinstance(child, dict):
                walk(child)

    if isinstance(tree, dict):
        walk(tree)
    return best_ref if best_score > 0 else None


def _extract_type_text(*texts: str) -> str:
    """Pull the text to type from Live instruction / prompt when `text=` is missing."""
    blob = " ".join(str(t or "") for t in texts).strip()
    if not blob:
        return ""
    # Quoted payload first.
    quoted = re.search(r"[\"“”'](.+?)[\"“”']", blob, flags=re.DOTALL)
    if quoted:
        return quoted.group(1).strip()
    lowered = blob
    for marker in (
        "digita na janela ativa:",
        "digite na janela ativa:",
        "digita:",
        "digite:",
        "escreve:",
        "escreva:",
        "cola:",
        "cole:",
        "type:",
    ):
        idx = _fold_ascii(lowered).find(_fold_ascii(marker))
        if idx >= 0:
            # Map folded index roughly via original case-insensitive search.
            raw_idx = lowered.lower().find(marker.lower())
            if raw_idx >= 0:
                return lowered[raw_idx + len(marker) :].strip()
    return blob.strip()


def _controls(payload: dict[str, Any]) -> str:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    lines = _extract_lines(data.get("tree") or {})
    extra = ""
    if len(lines) > _MAX_LINES:
        extra = f" | ... {len(lines) - _MAX_LINES} more"
        lines = lines[:_MAX_LINES]
    body = " | ".join(lines) if lines else "(no named controls)"
    if extra:
        body += extra
    header_bits: list[str] = []
    app = _clean(data.get("app") or "", 80)
    title = _clean(window.get("title") or "", 120)
    wid = _clean(window.get("id") or "", 32)
    if app:
        header_bits.append(f"app={app}")
    if title:
        header_bits.append(f"title={title}")
    if wid:
        header_bits.append(f"window_id={wid}")
    text = f"{' '.join(header_bits)} | {body}" if header_bits else body
    return wrap_untrusted("desktop", text)


def _desktop_artifact(command: str, outcome: Outcome) -> Artifact | None:
    """Attach a HUD artifact for read-only desktop results with an untrusted body."""
    if command not in _READ_ARTIFACT_COMMANDS:
        return None
    if outcome.status not in {"done", "ask", "unverified"}:
        return None
    if not (outcome.untrusted_payload or "").strip():
        return None
    return Artifact(
        kind="desktop_snapshot" if command == "snapshot" else "desktop",
        label=_ARTIFACT_LABELS.get(command, f"Desktop ({command})"),
        uri=f"desktop://{command}",
        metadata={
            "command": command,
            **{
                key: outcome.meta[key]
                for key in ("window_id", "app", "snapshot_id", "ref_count")
                if key in outcome.meta
            },
        },
    )


def _is_own_window_text(app: str = "", title: str = "") -> bool:
    app_u = str(app or "").strip().upper()
    title_u = str(title or "").strip().upper()
    return title_u.startswith("JARVIS") or app_u.startswith("JARVIS")


def _is_own_window(payload: dict[str, Any]) -> bool:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    title = str(window.get("title") or "")
    app = str(data.get("app") or "")
    return _is_own_window_text(app=app, title=title)


def _is_cursor(app: str = "", title: str = "") -> bool:
    app_text = str(app or "").strip()
    title_text = str(title or "").strip().lower()
    if app_text and _CURSOR_APP_RE.search(Path(app_text).name):
        return True
    return title_text.startswith("cursor") or "cursor agents" in title_text


def _value_landed(payload: dict[str, Any], text_nfc: str) -> bool:
    if not payload.get("ok"):
        return False
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    disposition = data.get("disposition") if isinstance(data.get("disposition"), dict) else {}
    if disposition.get("delivery") == "delivered_verified":
        return True
    post = data.get("post_state") if isinstance(data.get("post_state"), dict) else {}
    post_val = normalize_ptbr(str(post.get("value") or ""))
    return bool(text_nfc) and text_nfc in post_val


def _own_window_outcome(**meta: Any) -> Outcome:
    return Outcome.failed(
        "A janela do próprio JARVIS está bloqueada para automação desktop.",
        error_code="OWN_WINDOW_BLOCKED",
        recoverable=False,
        meta=meta,
    )


def _cursor_blocked_outcome(**meta: Any) -> Outcome:
    return Outcome.failed(
        "Cursor IDE não pode ser operado por cliques; use code_agent em vez de agent_desktop.",
        error_code="CURSOR_USE_CLI",
        recoverable=False,
        meta=meta,
    )


def _is_no_focused_window(payload: dict[str, Any]) -> bool:
    """True when agent-desktop could not resolve a focused window for snapshot."""
    code = _payload_code(payload).upper().replace("-", "_")
    msg = _payload_message(payload).lower()
    if code in {
        "NO_FOCUSED_WINDOW",
        "NO_FOCUSED",
        "FOCUSED_WINDOW_NOT_FOUND",
        "NO_FOCUS",
    }:
        return True
    return (
        "no focused window" in msg
        or "nenhuma janela em foco" in msg
        or "no foreground window" in msg
    )


def _refuse_outcome(payload: dict[str, Any], **meta: Any) -> Outcome | None:
    if payload.get("ok"):
        return None
    code = _payload_code(payload)
    if code == "AMBIGUOUS_TARGET":
        return Outcome.ask(
            "Mais de um controle corresponde ao alvo; faça snapshot novamente e informe qual ref usar.",
            meta={"code": code, **meta},
        )
    if code in {"STALE_REF", "SNAPSHOT_NOT_FOUND"}:
        return Outcome.failed(
            "Essa referência pertence a um snapshot antigo; leia a janela novamente e use uma nova ref.",
            error_code=code,
            recoverable=True,
            meta={"code": code, **meta},
        )
    return Outcome.failed(
        _payload_message(payload),
        error_code=code or "AGENT_DESKTOP_ERROR",
        recoverable=True,
        meta={"code": code or "error", **meta},
    )


@dataclass
class _DesktopRun:
    spec: JobSpec
    handle: JobHandle
    command: str
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)
    phase: str = "starting"
    last_message: str = ""
    progress_pct: float = 0.0


class AgentDesktopAdapter(BaseAdapter):
    """Non-blocking BaseAdapter wrapping the `agent-desktop` accessibility CLI."""

    name = "agent_desktop"

    def __init__(
        self,
        *,
        binary_path: str | Path | None = None,
        cli_runner: CliRunner | None = None,
        text_injector: PtBrTextInjector | None = None,
        clipboard: ClipboardBackend | None = None,
        confirm_policy: ConfirmPolicy | None = None,
        state_home: str | Path | None = None,
    ) -> None:
        self._binary_path = binary_path
        self._cli_runner = cli_runner
        self._text_injector = text_injector
        self._clipboard = clipboard
        if self._clipboard is None and text_injector is not None:
            maybe_clip = getattr(text_injector, "_clipboard", None)
            if maybe_clip is not None:
                self._clipboard = maybe_clip
        self._confirm_policy = confirm_policy
        self._state_home = resolve_agent_desktop_home(state_home)
        if self._state_home is not None:
            ensure_agent_desktop_home(self._state_home)
        self._last_lock = threading.Lock()
        self._last: dict[str, str] = {"window_id": "", "app": ""}
        self._runs: dict[str, _DesktopRun] = {}

    @property
    def state_home(self) -> Path | None:
        """Return the process-owned AGENT_DESKTOP_HOME directory, if configured."""
        return self._state_home

    def remember_target(self, window_id: str = "", app: str = "") -> None:
        """Thread-safely record the most recently accessed desktop window/app."""
        clean_wid = str(window_id or "").strip()
        clean_app = _clean_app(str(app or "")) or ""
        with self._last_lock:
            if clean_wid and _WINDOW_RE.match(clean_wid):
                self._last["window_id"] = clean_wid
            if clean_app:
                self._last["app"] = clean_app

    def get_last_target(self) -> dict[str, str]:
        """Return a thread-safe snapshot of the last target window_id and app."""
        with self._last_lock:
            return dict(self._last)

    def _resolve_target(self, params: dict[str, Any]) -> tuple[str, str]:
        with self._last_lock:
            last_wid = self._last["window_id"]
            last_app = self._last["app"]
        window_id = str(params.get("window_id") or last_wid or "").strip()
        app = _clean_app(str(params.get("app") or last_app or "")) or ""
        if window_id and not _WINDOW_RE.match(window_id):
            window_id = ""
        return window_id, app

    async def healthcheck(self) -> HealthStatus:
        if self._cli_runner is not None:
            return HealthStatus(
                status="healthy",
                latency_ms=0.0,
                reason="ready",
                details={"mode": "injected_runner"},
            )
        binary = _discover_binary(self._binary_path)
        if binary:
            return HealthStatus(
                status="healthy",
                latency_ms=0.0,
                reason="ready",
                details={"binary": binary},
            )
        return HealthStatus(
            status="unavailable",
            latency_ms=0.0,
            reason="agent_desktop_not_installed",
            details={},
        )

    async def _default_cli_runner(
        self,
        args: list[str],
        timeout: float,
        headed: bool = False,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        binary = _discover_binary(self._binary_path)
        if not binary:
            return {
                "ok": False,
                "error": {"code": "MISSING", "message": "agent-desktop is not installed"},
            }

        command = [binary]
        if headed:
            command.append("--headed")
        command.extend(args)

        child_env = os.environ.copy()
        if self._state_home is not None:
            ensure_agent_desktop_home(self._state_home, env=child_env)

        kwargs: dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "env": child_env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            proc = await asyncio.create_subprocess_exec(*command, **kwargs)
        except FileNotFoundError:
            return {
                "ok": False,
                "error": {"code": "MISSING", "message": "agent-desktop is not installed"},
            }

        comm_task = asyncio.create_task(proc.communicate())
        cancel_task = (
            asyncio.create_task(cancel_event.wait())
            if cancel_event is not None
            else None
        )
        try:
            if cancel_task is not None:
                done, _ = await asyncio.wait(
                    {comm_task, cancel_task},
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_task in done and cancel_event is not None and cancel_event.is_set():
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    comm_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await comm_task
                    raise asyncio.CancelledError()
                if comm_task not in done:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    comm_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await comm_task
                    return {
                        "ok": False,
                        "error": {"code": "TIMEOUT", "message": "agent-desktop timed out"},
                    }
                stdout_bytes, stderr_bytes = await comm_task
            else:
                try:
                    stdout_bytes, stderr_bytes = await asyncio.wait_for(
                        comm_task, timeout=timeout
                    )
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await proc.communicate()
                    return {
                        "ok": False,
                        "error": {"code": "TIMEOUT", "message": "agent-desktop timed out"},
                    }
        finally:
            if cancel_task is not None:
                cancel_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cancel_task

        stdout_text = (stdout_bytes or b"").decode("utf-8", errors="replace")
        stderr_text = (stderr_bytes or b"").decode("utf-8", errors="replace")
        return _parse_cli_json(stdout_text, stderr_text)

    async def _run_cli(
        self,
        args: list[str],
        *,
        timeout: float,
        headed: bool = False,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError()

        if self._cli_runner is None:
            return await self._default_cli_runner(
                args, timeout, headed, cancel_event=cancel_event
            )

        res = self._cli_runner(args, timeout, headed)
        if not inspect.isawaitable(res):
            return dict(res)

        if cancel_event is None:
            return dict(await res)

        work_task: asyncio.Task[Any] = asyncio.create_task(res)
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {work_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and cancel_event.is_set():
                work_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await work_task
                raise asyncio.CancelledError()
            return dict(await work_task)
        finally:
            cancel_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_task

    async def _snapshot(
        self,
        window_id: str,
        app: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        args = [
            "snapshot",
            *_scope(window_id, app),
            "-i",
            "--compact",
            "--max-depth",
            "6",
            "--timeout-ms",
            "8000",
        ]
        return await self._run_cli(args, timeout=12.0, headed=False, cancel_event=cancel_event)

    async def _after(
        self,
        window_id: str,
        app: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> str:
        if not window_id and not app:
            return ""
        payload = await self._snapshot(window_id, app, cancel_event=cancel_event)
        if not payload.get("ok") or _is_own_window(payload):
            return ""
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        window = data.get("window") if isinstance(data.get("window"), dict) else {}
        self.remember_target(
            str(window.get("id") or window_id),
            str(data.get("app") or app),
        )
        return _controls(payload)

    async def _pick_snapshot_fallback_target(
        self, cancel_event: asyncio.Event
    ) -> tuple[str, str] | None:
        """Pick a visible window when focused-window snapshot fails.

        Prefers a focused non-minimized window, then any non-minimized window.
        Read-only snapshot is allowed on Cursor / Jarvis HUD.
        """
        payload = await self._run_cli(
            ["list-windows"], timeout=8.0, headed=False, cancel_event=cancel_event
        )
        if not payload.get("ok"):
            return None

        candidates: list[dict[str, Any]] = []
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            if item.get("minimized"):
                continue
            wid = str(item.get("id") or "").strip()
            if wid and not _WINDOW_RE.match(wid):
                continue
            if not wid and not str(item.get("app_name") or "").strip():
                continue
            candidates.append(item)

        if not candidates:
            return None

        focused = [c for c in candidates if c.get("is_focused")]
        pick = focused[0] if focused else candidates[0]
        wid = str(pick.get("id") or "").strip()
        app_name = _clean_app(str(pick.get("app_name") or "")) or ""
        if wid and not _WINDOW_RE.match(wid):
            wid = ""
        if not wid and not app_name:
            return None
        return wid, app_name

    async def _cmd_list_windows(
        self, cancel_event: asyncio.Event
    ) -> Outcome:
        payload = await self._run_cli(
            ["list-windows"], timeout=8.0, headed=False, cancel_event=cancel_event
        )
        refused = _refuse_outcome(payload, command="list_windows")
        if refused is not None:
            return refused

        rows: list[str] = []
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            title = _clean(item.get("title") or "", 120)
            app_name = str(item.get("app_name") or "")
            is_cursor_win = _is_cursor(app_name, title)
            is_own = _is_own_window_text(app=app_name, title=title)
            mark = "focused" if item.get("is_focused") else "open"
            if item.get("minimized"):
                mark = "minimized"
            note = ""
            if is_cursor_win:
                note = " [prefer code_agent for edits]"
            elif is_own:
                note = " [own window — read-only]"
            rows.append(f"{item.get('id')} {app_name} {mark} {title}{note}".strip())

        if not rows:
            return Outcome.failed(
                "Nenhuma janela de aplicativo aberta.",
                error_code="NO_WINDOWS",
                recoverable=True,
                meta={"command": "list_windows"},
            )

        wrapped = wrap_untrusted("desktop", " | ".join(rows[:40]))
        return Outcome.done(
            f"Encontrei {len(rows)} janela(s) aberta(s).",
            untrusted_payload=wrapped,
            meta={
                "command": "list_windows",
                "count": len(rows),
                "windows": wrapped,
                "verified": True,
            },
        )

    async def _cmd_snapshot(
        self, params: dict[str, Any], cancel_event: asyncio.Event
    ) -> Outcome:
        window_id, app = self._resolve_target(params)
        # Read-only: Cursor / Jarvis HUD snapshots are allowed (clicks stay blocked).
        # Empty target → foreground window (voice: "ver minha tela" / "tira um snapshot").
        had_explicit_target = bool(window_id or app)
        payload = await self._snapshot(window_id, app, cancel_event=cancel_event)

        used_fallback = False
        if (
            not had_explicit_target
            and not payload.get("ok")
            and _is_no_focused_window(payload)
        ):
            fallback = await self._pick_snapshot_fallback_target(cancel_event)
            if fallback is not None:
                window_id, app = fallback
                used_fallback = True
                payload = await self._snapshot(window_id, app, cancel_event=cancel_event)
            else:
                return Outcome.failed(
                    "Não encontrei janela em foco. Informe o app (ex.: notepad) "
                    "ou use list_windows e passe window_id.",
                    error_code="NO_FOCUSED_WINDOW",
                    recoverable=True,
                    meta={
                        "command": "snapshot",
                        "code": _payload_code(payload) or "NO_FOCUSED_WINDOW",
                    },
                )

        refused = _refuse_outcome(
            payload, command="snapshot", window_id=window_id, app=app
        )
        if refused is not None:
            return refused

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        window = data.get("window") if isinstance(data.get("window"), dict) else {}
        found_id = str(window.get("id") or window_id)
        found_app = str(data.get("app") or app)
        found_title = str(window.get("title") or "")

        self.remember_target(found_id, found_app)
        controls = _controls(payload)
        note = ""
        if _is_cursor(found_app, found_title):
            note = " (Cursor: leitura ok; para editar código use code_agent)"
        elif _is_own_window_text(app=found_app, title=found_title):
            note = " (janela do Jarvis — leitura ok; cliques bloqueados)"

        selection_asked = wants_selected_text(
            params.get("instruction"),
            params.get("text"),
            params.get("prompt"),
        )
        sparse = _is_sparse_controls(controls)
        selection_meta: dict[str, Any] = {
            "selection_asked": selection_asked,
            "sparse_tree": sparse,
            "selected_text_available": False,
        }
        if selection_asked or sparse:
            clip_text, clip_source = await self._read_clipboard_text(cancel_event)
            if clip_text:
                selection_meta["selected_text_available"] = True
                selection_meta["clipboard_source"] = clip_source
                clipped = _clean(clip_text, 500)
                controls = wrap_untrusted(
                    "desktop",
                    f"{unwrap_untrusted(controls)} | selected_or_clipboard={clipped!r}",
                )
            elif selection_asked:
                selection_meta["selected_text_available"] = False
                controls = wrap_untrusted(
                    "desktop",
                    f"{unwrap_untrusted(controls)} | selected_text=(unavailable — "
                    "accessibility tree often omits Cursor selection highlight; "
                    "ask user to Ctrl+C then clipboard_get, or use read_selection)",
                )
                note += (
                    " Seleção não visível na árvore; não invente o texto selecionado."
                )

        return Outcome.done(
            f"Snapshot da janela {found_app or found_id} concluído.{note}",
            untrusted_payload=controls,
            meta={
                "command": "snapshot",
                "window_id": found_id,
                "app": found_app,
                "snapshot_id": str(data.get("snapshot_id") or ""),
                "ref_count": int(data.get("ref_count") or 0),
                "controls": controls,
                "verified": True,
                "fallback_target": used_fallback,
                "prefer_code_agent_for_edits": _is_cursor(found_app, found_title),
                **selection_meta,
            },
        )

    def _clipboard_backend(self) -> ClipboardBackend | None:
        return self._clipboard

    async def _read_clipboard_text(
        self, cancel_event: asyncio.Event
    ) -> tuple[str | None, str]:
        """Read clipboard via agent-desktop CLI, falling back to local Win32 backend."""
        if cancel_event.is_set():
            raise asyncio.CancelledError()

        payload = await self._run_cli(
            ["clipboard-get"],
            timeout=6.0,
            headed=False,
            cancel_event=cancel_event,
        )
        if payload.get("ok"):
            data = payload.get("data")
            text: str | None = None
            if isinstance(data, str):
                text = data
            elif isinstance(data, dict):
                for key in ("text", "content", "value"):
                    raw = data.get(key)
                    if isinstance(raw, str):
                        text = raw
                        break
            if text is not None and text.strip():
                return text, "agent_desktop_cli"

        backend = self._clipboard_backend()
        if backend is not None:
            try:
                text = await asyncio.to_thread(backend.get_text)
            except Exception:
                text = None
            if text is not None and str(text).strip():
                return str(text), "windows_clipboard"
        return None, "empty"

    async def _cmd_clipboard_get(
        self, cancel_event: asyncio.Event
    ) -> Outcome:
        text, source = await self._read_clipboard_text(cancel_event)
        if not text or not text.strip():
            return Outcome.done(
                "Clipboard vazio ou indisponível. Se a seleção estiver na tela, "
                "peça Ctrl+C e tente de novo — não invente o texto.",
                untrusted_payload=wrap_untrusted(
                    "desktop", "clipboard=(empty)"
                ),
                meta={
                    "command": "clipboard_get",
                    "selected_text_available": False,
                    "clipboard_source": source,
                    "verified": True,
                },
            )
        clipped = _clean(text, 2000)
        return Outcome.done(
            "Clipboard lido com sucesso.",
            untrusted_payload=wrap_untrusted(
                "desktop", f"clipboard={clipped!r}"
            ),
            meta={
                "command": "clipboard_get",
                "selected_text_available": True,
                "clipboard_source": source,
                "verified": True,
            },
        )

    async def _cmd_read_selection(
        self, params: dict[str, Any], cancel_event: asyncio.Event
    ) -> Outcome:
        """Copy current selection (Ctrl+C) then read clipboard, restoring prior contents."""
        backend = self._clipboard_backend()
        prior: str | None = None
        if backend is not None:
            with contextlib.suppress(Exception):
                prior = await asyncio.to_thread(backend.get_text)

        # Prefer an already-populated clipboard when present (user may have copied).
        existing, existing_source = await self._read_clipboard_text(cancel_event)
        force_copy = bool(params.get("force_copy") or params.get("copy"))
        if existing and existing.strip() and not force_copy:
            clipped = _clean(existing, 2000)
            return Outcome.done(
                "Texto lido do clipboard (seleção provavelmente já copiada).",
                untrusted_payload=wrap_untrusted(
                    "desktop", f"selected_or_clipboard={clipped!r}"
                ),
                meta={
                    "command": "read_selection",
                    "selected_text_available": True,
                    "clipboard_source": existing_source,
                    "copied": False,
                    "verified": True,
                },
            )

        press_payload = await self._run_cli(
            ["press", "ctrl+c"],
            timeout=8.0,
            headed=True,
            cancel_event=cancel_event,
        )
        if not press_payload.get("ok"):
            refused = _refuse_outcome(press_payload, command="read_selection")
            if refused is not None:
                return refused

        await asyncio.sleep(0.12)
        text, source = await self._read_clipboard_text(cancel_event)

        if backend is not None and prior is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(backend.set_text, prior)

        if not text or not text.strip():
            return Outcome.done(
                "Não consegui ler a seleção. Peça para copiar com Ctrl+C e use "
                "clipboard_get — não invente o texto selecionado.",
                untrusted_payload=wrap_untrusted(
                    "desktop", "selected_text=(unavailable)"
                ),
                meta={
                    "command": "read_selection",
                    "selected_text_available": False,
                    "clipboard_source": source,
                    "copied": True,
                    "verified": True,
                },
            )

        clipped = _clean(text, 2000)
        return Outcome.done(
            "Seleção lida via Ctrl+C + clipboard.",
            untrusted_payload=wrap_untrusted(
                "desktop", f"selected_or_clipboard={clipped!r}"
            ),
            meta={
                "command": "read_selection",
                "selected_text_available": True,
                "clipboard_source": source,
                "copied": True,
                "verified": True,
            },
        )

    async def _cmd_open_app(
        self,
        params: dict[str, Any],
        spec: JobSpec,
        cancel_event: asyncio.Event,
    ) -> Outcome:
        """Launch a known Windows app without shell (P0 minimal open_app)."""
        if cancel_event.is_set():
            raise asyncio.CancelledError()

        exe = resolve_open_app_target(
            params.get("app"),
            params.get("text"),
            params.get("instruction"),
            params.get("name"),
            spec.prompt,
            spec.intent,
        )
        if not exe:
            return Outcome.failed(
                "Não entendi qual app abrir. Exemplos: Bloco de Notas, Calculadora, "
                "ou notepad.exe.",
                error_code="OPEN_APP_UNKNOWN",
                recoverable=True,
                meta={"command": "open_app"},
            )

        resolved = await asyncio.to_thread(shutil.which, exe)
        if not resolved:
            # System32 is often enough when PATH is trimmed in some shells.
            windir = os.environ.get("WINDIR", r"C:\Windows")
            candidate = Path(windir) / "System32" / exe
            if candidate.is_file():
                resolved = str(candidate)
        if not resolved:
            return Outcome.failed(
                f"Não achei o executável '{exe}' no PATH.",
                error_code="OPEN_APP_NOT_FOUND",
                recoverable=True,
                meta={"command": "open_app", "exe": exe},
            )

        already = await asyncio.to_thread(_process_name_running, exe)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # GUI apps should show a window — do not hide the process window for notepad.
        if exe.lower() in {"notepad.exe", "calc.exe", "mspaint.exe", "explorer.exe"}:
            creationflags = 0

        try:
            await asyncio.to_thread(
                subprocess.Popen,
                [resolved],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
                shell=False,
            )
        except Exception as exc:
            return Outcome.failed(
                f"Falha ao iniciar '{exe}': {type(exc).__name__}.",
                error_code="OPEN_APP_LAUNCH_ERROR",
                recoverable=True,
                meta={"command": "open_app", "exe": exe, "detail": str(exc)},
            )

        deadline = time.monotonic() + _LAUNCH_VERIFY_S
        appeared = already
        while time.monotonic() < deadline:
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            if await asyncio.to_thread(_process_name_running, exe):
                appeared = True
                break
            await asyncio.sleep(0.25)

        label = exe
        for alias, mapped in _OPEN_APP_ALIASES.items():
            if mapped.lower() == exe.lower() and " " in alias:
                label = alias
                break

        if appeared:
            self.remember_target("", exe)
            return Outcome.done(
                f"Abri o {label}.",
                untrusted_payload=wrap_untrusted(
                    "desktop", f"open_app exe={exe} path={resolved}"
                ),
                meta={
                    "command": "open_app",
                    "exe": exe,
                    "resolved": resolved,
                    "verified": True,
                    "already_running": already,
                },
            )

        return Outcome.unverified(
            f"Pedi para abrir o {label}, mas não confirmei o processo ainda.",
            untrusted_payload=wrap_untrusted(
                "desktop", f"open_app exe={exe} path={resolved} verified=false"
            ),
            meta={
                "command": "open_app",
                "exe": exe,
                "resolved": resolved,
                "verified": False,
            },
        )

    async def _cmd_find(
        self, params: dict[str, Any], cancel_event: asyncio.Event
    ) -> Outcome:
        window_id, app = self._resolve_target(params)
        text = _clean(params.get("text") or "", 80)
        if not text:
            return Outcome.failed(
                "Informe qual controle deseja localizar.",
                error_code="EMPTY_TEXT",
                recoverable=True,
                meta={"command": "find"},
            )
        if not window_id and not app:
            return Outcome.failed(
                "Informe window_id de list_windows ou o nome do app.",
                error_code="MISSING_TARGET",
                recoverable=True,
                meta={"command": "find"},
            )
        # Read-only find is allowed on Cursor / Jarvis; mutating stays blocked in _cmd_act.

        payload = await self._run_cli(
            [
                "find",
                *_scope(window_id, app),
                "--text",
                text,
                "--limit",
                "8",
                "--timeout-ms",
                "8000",
            ],
            timeout=12.0,
            headed=False,
            cancel_event=cancel_event,
        )
        refused = _refuse_outcome(payload, command="find", text=text)
        if refused is not None:
            return refused

        data = payload.get("data")
        if isinstance(data, list):
            matches: Any = data
        elif isinstance(data, dict):
            matches = data.get("matches") or data.get("elements") or []
            if not matches:
                matches = _extract_lines(data.get("tree") or data)
        else:
            matches = []

        lines: list[str] = []
        if matches and isinstance(matches[0], str):
            lines = [str(m) for m in matches[:8]]
        else:
            for item in matches:
                if isinstance(item, dict) and item.get("ref_id"):
                    lines.append(
                        f"{item.get('ref_id')} {item.get('role') or ''} {_clean(item.get('name') or '', 80)}".strip()
                    )

        if not lines:
            return Outcome.failed(
                "Esse controle não foi encontrado na árvore de acessibilidade.",
                error_code="NOT_FOUND",
                recoverable=True,
                meta={"command": "find", "text": text},
            )
        if len(lines) > 1:
            wrapped = wrap_untrusted("desktop", " | ".join(lines))
            return Outcome.ask(
                f"Encontrei {len(lines)} controles correspondentes. Qual ref devo usar?",
                untrusted_payload=wrapped,
                meta={
                    "command": "find",
                    "matches": wrapped,
                    "count": len(lines),
                },
            )

        wrapped_match = wrap_untrusted("desktop", lines[0])
        return Outcome.done(
            f"Controle encontrado: {lines[0]}.",
            untrusted_payload=wrapped_match,
            meta={"command": "find", "match": lines[0], "verified": True},
        )

    async def _set_value_focused_paste(
        self,
        *,
        text_nfc: str,
        window_id: str,
        app: str,
        cancel_event: asyncio.Event,
    ) -> Outcome:
        """Paste into the currently focused control when no editable ref is available."""
        if self._text_injector is None:
            return Outcome.failed(
                "Sem injetor pt-BR disponível para digitar na janela em foco.",
                error_code="PTBR_INJECTOR_MISSING",
                recoverable=True,
                meta={"command": "set_value", "focused_paste": True},
            )
        if cancel_event.is_set():
            raise asyncio.CancelledError()

        inject_outcome = await asyncio.to_thread(
            self._text_injector.inject, text_nfc, read_back=None
        )
        meta: dict[str, Any] = {
            **inject_outcome.meta,
            "command": "set_value",
            "focused_paste": True,
            "window_id": window_id,
            "app": app,
            "fallback": "ptbr_text_injector",
            "has_diacritics": has_ptbr_diacritics(text_nfc),
        }
        if inject_outcome.status == "done":
            return Outcome.done(
                "Digitei o texto na janela em foco.",
                meta={**meta, "verified": False, "delivery": "ptbr_clipboard_focused"},
            )
        if inject_outcome.status == "failed":
            return Outcome.failed(
                inject_outcome.voice_summary,
                error_code=inject_outcome.error_code or "PTBR_INJECT_FAILED",
                recoverable=inject_outcome.recoverable,
                meta=meta,
            )
        return Outcome.unverified(
            inject_outcome.voice_summary
            or "Texto enviado para a janela em foco; confirme visualmente.",
            meta=meta,
        )

    async def _set_value_via_ptbr_injector(
        self,
        *,
        ref: str,
        text_nfc: str,
        window_id: str,
        app: str,
        params: dict[str, Any],
        cancel_event: asyncio.Event,
    ) -> Outcome:
        if self._text_injector is None:
            return Outcome.failed(
                "PtBrTextInjector não configurado para fallback de texto em campo rich.",
                error_code="TEXT_INJECTOR_UNAVAILABLE",
                recoverable=True,
                meta={"command": "set_value", "ref": ref},
            )

        # Focus the control first instead of calling `agent-desktop --headed type`.
        click_args = ["click", ref, "--timeout-ms", "8000"]
        click_payload = await self._run_cli(
            click_args, timeout=15.0, headed=False, cancel_event=cancel_event
        )
        if _payload_code(click_payload) == "POLICY_DENIED":
            click_payload = await self._run_cli(
                click_args, timeout=15.0, headed=True, cancel_event=cancel_event
            )
        click_refused = _refuse_outcome(click_payload, command="set_value", ref=ref)
        if click_refused is not None:
            return click_refused

        # Determine read_back callback: explicit param > paste_driver.read_back > re-snapshot.
        read_back_cb = params.get("read_back")
        if not callable(read_back_cb):
            driver = getattr(self._text_injector, "_paste_driver", None)
            candidate_rb = getattr(driver, "read_back", None)
            read_back_cb = candidate_rb if callable(candidate_rb) else None

        if callable(read_back_cb):
            inject_outcome = await asyncio.to_thread(
                self._text_injector.inject, text_nfc, read_back=read_back_cb
            )
            controls = await self._after(window_id, app, cancel_event=cancel_event)
            meta = {
                **inject_outcome.meta,
                "command": "set_value",
                "ref": ref,
                "fallback": "ptbr_text_injector",
                "delivery": (
                    "ptbr_clipboard_verified"
                    if inject_outcome.status == "done"
                    else "ptbr_clipboard_failed"
                ),
            }
            if controls:
                meta["controls"] = controls
            if inject_outcome.status == "done":
                return Outcome.done(
                    inject_outcome.voice_summary,
                    untrusted_payload=controls,
                    meta=meta,
                )
            if inject_outcome.status == "failed":
                return Outcome.failed(
                    inject_outcome.voice_summary,
                    error_code=inject_outcome.error_code or "VERIFICATION_MISMATCH",
                    recoverable=inject_outcome.recoverable,
                    untrusted_payload=controls,
                    meta=meta,
                )
            return Outcome.unverified(
                inject_outcome.voice_summary,
                untrusted_payload=controls,
                meta=meta,
            )

        # No synchronous read_back callback: inject via clipboard and verify by re-snapshot.
        inject_outcome = await asyncio.to_thread(
            self._text_injector.inject, text_nfc, read_back=None
        )
        if inject_outcome.status == "failed":
            return Outcome.failed(
                inject_outcome.voice_summary,
                error_code=inject_outcome.error_code or "PTBR_INJECT_FAILED",
                recoverable=inject_outcome.recoverable,
                meta={
                    **inject_outcome.meta,
                    "command": "set_value",
                    "ref": ref,
                    "fallback": "ptbr_text_injector",
                },
            )

        snap_payload = (
            await self._snapshot(window_id, app, cancel_event=cancel_event)
            if (window_id or app)
            else {}
        )
        controls = ""
        actual_value: str | None = None
        if snap_payload.get("ok") and not _is_own_window(snap_payload):
            controls = _controls(snap_payload)
            snap_data = (
                snap_payload.get("data")
                if isinstance(snap_payload.get("data"), dict)
                else {}
            )
            actual_value = _find_control_value_in_tree(snap_data.get("tree"), ref)

        base_meta: dict[str, Any] = {
            **inject_outcome.meta,
            "command": "set_value",
            "ref": ref,
            "fallback": "ptbr_text_injector",
            "has_diacritics": has_ptbr_diacritics(text_nfc),
        }
        if controls:
            base_meta["controls"] = controls

        if actual_value is not None:
            actual_norm = normalize_ptbr(actual_value)
            if actual_norm == text_nfc or text_nfc in actual_norm:
                base_meta["verified"] = True
                base_meta["delivery"] = "ptbr_clipboard_verified"
                return Outcome.done(
                    "Texto pt-BR inserido e verificado via re-snapshot.",
                    untrusted_payload=controls,
                    meta=base_meta,
                )
            ascii_loss = detect_ascii_loss(text_nfc, actual_norm)
            base_meta.update(
                {
                    "expected": text_nfc,
                    "actual": actual_norm,
                    "ascii_loss": ascii_loss,
                    "delivery": "ptbr_clipboard_mismatch",
                }
            )
            return Outcome.failed(
                "Divergência detectada ao verificar o texto inserido via re-snapshot.",
                error_code="VERIFICATION_MISMATCH",
                recoverable=True,
                untrusted_payload=controls,
                meta=base_meta,
            )

        base_meta["delivery"] = "ptbr_clipboard_unverified"
        return Outcome.unverified(
            "Texto pt-BR enviado via clipboard sem leitura confirmada no controle.",
            untrusted_payload=controls,
            meta=base_meta,
        )

    async def _cmd_act(
        self,
        command: str,
        params: dict[str, Any],
        spec: JobSpec,
        cancel_event: asyncio.Event,
    ) -> Outcome:
        window_id, app = self._resolve_target(params)
        # Infer app from free-text when Live forgot app= after open_app.
        if not app and not window_id:
            inferred_exe = resolve_open_app_target(
                params.get("instruction"),
                params.get("prompt"),
                spec.prompt,
                spec.intent,
            )
            if inferred_exe:
                app = inferred_exe
        req_title = str(params.get("title") or "")
        if _is_own_window_text(app=app, title=req_title):
            return _own_window_outcome(
                command=command, window_id=window_id, app=app
            )
        if _is_cursor(app, req_title):
            return _cursor_blocked_outcome(
                command=command, window_id=window_id, app=app
            )

        ref = str(params.get("ref") or "").strip()
        auto_ref = False
        if command == "set_value" and not _REF_RE.match(ref):
            # Auto: snapshot target window → pick Document/Edit ref (Notepad, etc.).
            snap = await self._snapshot(window_id, app, cancel_event=cancel_event)
            if snap.get("ok") and not _is_own_window(snap):
                data = snap.get("data") if isinstance(snap.get("data"), dict) else {}
                window = data.get("window") if isinstance(data.get("window"), dict) else {}
                found_id = str(window.get("id") or "").strip()
                found_app = _clean_app(str(data.get("app") or "")) or app
                found_title = str(window.get("title") or "")
                if _is_cursor(found_app, found_title):
                    return _cursor_blocked_outcome(
                        command=command, window_id=found_id, app=found_app
                    )
                picked = _pick_editable_ref(data.get("tree"))
                if picked:
                    ref = picked
                    auto_ref = True
                    if found_id and _WINDOW_RE.match(found_id):
                        window_id = found_id
                    if found_app:
                        app = found_app
                    self.remember_target(window_id, app)
            if not _REF_RE.match(ref):
                # Last resort: paste into currently focused control (Golden Path #5).
                raw_fallback = str(params.get("text") or "").strip() or _extract_type_text(
                    params.get("instruction"),
                    params.get("prompt"),
                    spec.prompt,
                )
                text_nfc = normalize_ptbr(raw_fallback)
                if not text_nfc:
                    return Outcome.failed(
                        "Não há texto para escrever.",
                        error_code="EMPTY_TEXT",
                        recoverable=True,
                        meta={"command": command},
                    )
                return await self._set_value_focused_paste(
                    text_nfc=text_nfc,
                    window_id=window_id,
                    app=app,
                    cancel_event=cancel_event,
                )

        if command != "press" and not _REF_RE.match(ref):
            return Outcome.failed(
                "Passe a ref completa do snapshot mais recente, como @s3tqs67o4htwhr:e8.",
                error_code="INVALID_REF",
                recoverable=True,
                meta={"command": command},
            )

        combo = ""
        text_nfc = ""
        args: list[str]
        if command == "press":
            combo = str(params.get("key") or params.get("text") or "").strip()
            if not _COMBO_RE.match(combo):
                return Outcome.failed(
                    "Informe um atalho válido como return, ctrl+a, page_up ou volume-up.",
                    error_code="INVALID_COMBO",
                    recoverable=True,
                    meta={"command": command, "combo": combo},
                )
            args = ["press", combo, *_scope(window_id, app)]
        elif command == "set_value":
            raw_text = str(params.get("text") or "").strip()
            if not raw_text:
                raw_text = _extract_type_text(
                    params.get("instruction"),
                    params.get("prompt"),
                    spec.prompt,
                )
            text_nfc = normalize_ptbr(raw_text)
            if not text_nfc:
                return Outcome.failed(
                    "Não há texto para escrever.",
                    error_code="EMPTY_TEXT",
                    recoverable=True,
                    meta={"command": command, "ref": ref, "auto_ref": auto_ref},
                )
            if len(text_nfc.encode("utf-8")) > _MAX_TEXT_BYTES:
                return Outcome.failed(
                    "O texto excede o limite aceito pelo agent-desktop.",
                    error_code="TEXT_TOO_LONG",
                    recoverable=True,
                    meta={"command": command, "ref": ref},
                )
            args = ["set-value", ref, "--timeout-ms", "8000", "--", text_nfc]
        elif command == "select":
            option = _clean(params.get("text") or "", 200)
            if not option:
                return Outcome.failed(
                    "Informe a opção para selecionar.",
                    error_code="EMPTY_OPTION",
                    recoverable=True,
                    meta={"command": command, "ref": ref},
                )
            args = ["select", ref, "--timeout-ms", "8000", "--", option]
        else:
            args = [command.replace("_", "-"), ref, "--timeout-ms", "8000"]

        # Selective confirmation gate: ONLY destructive actions or risk_level >= 1.
        if (
            is_destructive_action(command, params, risk_level=spec.risk_level)
            and self._confirm_policy is not None
            and not _is_confirmed(params)
        ):
            if command == "press":
                summary = f"enviar o atalho destrutivo '{combo}'"
            elif command == "click":
                label = str(
                    params.get("label")
                    or params.get("control_name")
                    or params.get("text")
                    or ref
                ).strip()
                summary = f"clicar na ação destrutiva '{label}'"
            else:
                summary = f"executar '{command}' em {app or window_id or ref}"

            ask_outcome = self._confirm_policy.request_voice_confirm(
                job_id=spec.job_id,
                summary=summary,
                source=str(params.get("source") or "voice"),
            )
            ask_outcome.meta.update(
                {
                    "command": command,
                    "destructive": True,
                    "ref": ref,
                }
            )
            return ask_outcome

        payload = await self._run_cli(
            args, timeout=15.0, headed=False, cancel_event=cancel_event
        )

        if command == "set_value" and not _value_landed(payload, text_nfc):
            err_code = _payload_code(payload)
            if err_code in {"STALE_REF", "SNAPSHOT_NOT_FOUND", "AMBIGUOUS_TARGET"}:
                refused = _refuse_outcome(payload, command=command, ref=ref)
                assert refused is not None
                return refused
            return await self._set_value_via_ptbr_injector(
                ref=ref,
                text_nfc=text_nfc,
                window_id=window_id,
                app=app,
                params=params,
                cancel_event=cancel_event,
            )

        if (
            command in {"click", "check", "uncheck", "select"}
            and _payload_code(payload) == "POLICY_DENIED"
        ):
            payload = await self._run_cli(
                args, timeout=15.0, headed=True, cancel_event=cancel_event
            )

        refused = _refuse_outcome(payload, command=command, ref=ref)
        if refused is not None:
            return refused

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        disposition = data.get("disposition") if isinstance(data.get("disposition"), dict) else {}
        delivery = str(disposition.get("delivery") or "")
        controls = await self._after(window_id, app, cancel_event=cancel_event)

        meta: dict[str, Any] = {
            "command": command,
            "ref": ref,
            "delivery": delivery or "unknown",
        }
        if combo:
            meta["combo"] = combo
        if controls:
            meta["controls"] = controls

        if delivery == "delivered_verified":
            meta["verified"] = True
            return Outcome.done(
                f"Ação '{command}' executada e verificada.",
                untrusted_payload=controls,
                meta=meta,
            )
        if delivery == "not_delivered":
            meta["verified"] = True
            meta["note"] = "already in that state"
            return Outcome.done(
                f"Controle já estava no estado solicitado para '{command}'.",
                untrusted_payload=controls,
                meta=meta,
            )

        return Outcome.unverified(
            f"Ação '{command}' enviada; confira o novo estado da janela.",
            untrusted_payload=controls,
            meta=meta,
        )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        if _DESKTOP_RESOURCE_LOCK not in spec.resource_locks:
            spec.resource_locks.append(_DESKTOP_RESOURCE_LOCK)

        params = dict(spec.metadata or {})
        command = str(params.get("command") or "").strip().lower()
        if command not in AGENT_DESKTOP_COMMANDS:
            # Live often sends intent="run" + free-text instruction; recover the verb.
            command = infer_desktop_command(
                " ".join(
                    part
                    for part in (
                        str(params.get("command") or ""),
                        str(spec.intent or ""),
                        str(params.get("instruction") or ""),
                        str(spec.prompt or ""),
                    )
                    if part
                )
            )
        if command in {"set_value", "find"} and "text" not in params and spec.prompt:
            params["text"] = spec.prompt
        if command:
            params["command"] = command
        # Carry free-text prompt so snapshot can detect "texto selecionado" asks.
        if spec.prompt and "prompt" not in params:
            params["prompt"] = spec.prompt

        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend=self.name,
            state=JobState.RUNNING,
            outcome=Outcome.started(
                f"Iniciando agent_desktop ({command or 'unknown'}); "
                "aguarde o resultado antes de afirmar sucesso."
            ),
        )
        cancel_event = asyncio.Event()

        def _emit_progress(phase: str, message: str, pct: float) -> None:
            run = self._runs.get(spec.job_id)
            if run is not None:
                run.phase = phase
                run.last_message = message
                run.progress_pct = pct
            emit(
                "job_progress",
                {
                    "phase": phase,
                    "message": message,
                    "progress_pct": pct,
                    "command": command,
                },
            )

        async def _execute() -> JobResult:
            try:
                _emit_progress("executing", f"agent_desktop:{command}", 25.0)
                if command not in AGENT_DESKTOP_COMMANDS:
                    outcome = Outcome.failed(
                        "Comando inválido. Use list_windows, snapshot, find, "
                        "clipboard_get, read_selection, open_app, click, set_value, "
                        "press, check, uncheck ou select.",
                        error_code="INVALID_COMMAND",
                        recoverable=True,
                        meta={"command": command},
                    )
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=outcome,
                        metrics={"command": command},
                    )

                if command == "list_windows":
                    outcome = await self._cmd_list_windows(cancel_event)
                elif command == "snapshot":
                    outcome = await self._cmd_snapshot(params, cancel_event)
                elif command == "find":
                    outcome = await self._cmd_find(params, cancel_event)
                elif command == "clipboard_get":
                    outcome = await self._cmd_clipboard_get(cancel_event)
                elif command == "read_selection":
                    outcome = await self._cmd_read_selection(params, cancel_event)
                elif command == "open_app":
                    outcome = await self._cmd_open_app(params, spec, cancel_event)
                else:
                    outcome = await self._cmd_act(command, params, spec, cancel_event)

                state = (
                    JobState.FAILED
                    if outcome.status == "failed"
                    else JobState.DONE
                )
                _emit_progress("completed", outcome.voice_summary, 100.0)
                artifact = _desktop_artifact(command, outcome)
                return JobResult(
                    job_id=spec.job_id,
                    state=state,
                    outcome=outcome,
                    artifacts=[artifact] if artifact is not None else [],
                    metrics={"command": command, "outcome_status": outcome.status},
                )
            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        "Ação desktop cancelada.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                        meta={"command": command},
                    ),
                    metrics={"command": command, "cancelled": True},
                )

        task = asyncio.create_task(_execute(), name=f"agent_desktop:{spec.job_id}")
        self._runs[spec.job_id] = _DesktopRun(
            spec=spec,
            handle=handle,
            command=command,
            task=task,
            cancel_event=cancel_event,
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
        run = self._runs[handle.job_id]
        if run.task.cancelled():
            state = JobState.CANCELLED
        elif run.task.done():
            state = run.task.result().state
        else:
            state = JobState.RUNNING
        return JobSnapshot(
            job_id=handle.job_id,
            team=run.spec.team,
            adapter_name=self.name,
            backend=handle.backend,
            state=state,
            phase=run.phase,
            elapsed_s=round(time.monotonic() - run.started_monotonic, 4),
            progress_pct=run.progress_pct,
            last_message=run.last_message,
            workspace_id=run.spec.workspace_id,
        )

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)
        run.cancel_event.set()
        forced = False
        if not run.task.done():
            grace = (
                run.spec.cancel_grace_s
                if run.spec.cancel_grace_s is not None
                else 0.5
            )
            wait_budget = max(0.05, min(float(grace), 0.5))
            try:
                await asyncio.wait_for(asyncio.shield(run.task), timeout=wait_budget)
            except asyncio.TimeoutError:
                if not run.task.done():
                    run.task.cancel()
                    forced = True
            except (asyncio.CancelledError, Exception):
                pass
        return CancelAck(
            job_id=handle.job_id,
            accepted=True,
            forced=forced,
            reason=reason,
            message="Cancelamento solicitado ao AgentDesktopAdapter.",
        )

    async def result(self, handle: JobHandle) -> JobResult:
        run = self._runs[handle.job_id]
        try:
            return await run.task
        except asyncio.CancelledError:
            run.cancel_event.set()
            if not run.task.done():
                run.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run.task
            return JobResult(
                job_id=handle.job_id,
                state=JobState.CANCELLED,
                outcome=Outcome.failed(
                    "Ação desktop cancelada.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                    meta={"command": run.command},
                ),
                metrics={"command": run.command, "cancelled": True},
            )


__all__ = [
    "AGENT_DESKTOP_COMMANDS",
    "AgentDesktopAdapter",
    "CliRunner",
    "ensure_agent_desktop_home",
    "infer_desktop_command",
    "is_destructive_action",
    "resolve_agent_desktop_home",
    "resolve_open_app_target",
    "wants_selected_text",
]
