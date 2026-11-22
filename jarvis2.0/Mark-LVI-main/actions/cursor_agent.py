# Parent coding agent: delegates ask/plan/edit work to the Cursor Agent CLI.
# Invokes `agent -p` in ask/plan/edit modes and returns a spoken report to JARVIS.
"""JARVIS tool: hand a coding task to the Cursor Agent CLI.

JARVIS stays the voice. This tool runs `agent -p` against a workspace and
returns a short report the model can speak. It does not drive the IDE window.
Modes:
  ask  — read-only Q&A
  plan — read-only plan, no edits
  edit — full agent with write/shell (default for code changes)
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from actions._progress import progress
from actions._project_resolve import resolve_workspace
from core import outcome, voice_confirm

_ACTION = "cursor_agent"
_MAX_OUT = 6_000
_TIMEOUT = {
    "ask": 90.0,
    "plan": 120.0,
    "edit": 300.0,
}
# Fastest ask model in local CLI bench (2026-11-14): ~8.4s vs auto ~9.7s.
# Override with env JARVIS_CURSOR_ASK_MODEL if needed.
_ASK_MODEL = os.environ.get("JARVIS_CURSOR_ASK_MODEL", "composer-2.5-fast").strip()
# Keep on one line — agent.cmd on Windows can drop text after embedded newlines.
_ASK_SUFFIX = (
    " Answer in 1-3 short sentences with exact file path and line number. "
    "No preamble."
)


def _binary() -> str:
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "cursor-agent" / "agent.cmd"
    if local.is_file():
        return str(local)
    found = shutil.which("agent") or shutil.which("agent.cmd")
    if found:
        return found
    raise FileNotFoundError(
        "Cursor Agent CLI is not installed. Install it, then run agent login."
    )


def _clean_prompt(text: str) -> str:
    cleaned = " ".join((text or "").split())
    return cleaned[:4_000]


def _truncate(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= _MAX_OUT:
        return text
    return "…\n" + text[-_MAX_OUT:]


def _recover_plan_text() -> str:
    """Plan mode often finishes with empty stdout after a Live reconnect.

    Fall back to the newest agent transcript CreatePlan / last assistant text.
    """
    import json
    from datetime import datetime, timedelta

    roots = [
        Path.home() / ".cursor" / "projects",
    ]
    cutoff = datetime.now() - timedelta(minutes=30)
    newest: Path | None = None
    newest_mtime = 0.0
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*.jsonl"):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff.timestamp():
                continue
            if "agent-transcripts" not in str(path).replace("\\", "/"):
                continue
            if mtime > newest_mtime:
                newest_mtime = mtime
                newest = path
    if newest is None:
        return ""
    try:
        lines = newest.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    plan = ""
    last_text = ""
    for line in lines:
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        content = (obj.get("message") or {}).get("content") or []
        if not isinstance(content, list):
            continue
        for part in content:
            if part.get("type") == "text" and part.get("text"):
                last_text = str(part["text"])
            if part.get("type") == "tool_use" and part.get("name") == "CreatePlan":
                args = part.get("input") or {}
                overview = str(args.get("overview") or "").strip()
                body = str(args.get("plan") or "").strip()
                title = str(args.get("name") or "plan").strip()
                plan = f"# {title}\n\n{overview}\n\n{body}".strip()
    return plan or last_text


def _recover_plan_from_docs(workspace: Path, *, max_age_s: float = 45 * 60) -> str:
    import time as _time

    for rel in (
        Path("docs") / "PLANO-LAST-AGENT.md",
    ):
        saved = workspace / rel
        try:
            if (
                saved.is_file()
                and _time.time() - saved.stat().st_mtime <= max_age_s
            ):
                text = saved.read_text(encoding="utf-8", errors="replace")
                if text.strip():
                    print(f"[CursorAgent] recovered plan from {rel}")
                    return text
        except OSError:
            pass
    return ""


def _run_agent(prompt: str, workspace: Path, mode: str) -> tuple[int, str, str, bool]:
    cmd = [
        _binary(),
        "-p",
        "--trust",
        "--workspace",
        str(workspace),
        "--output-format",
        "text",
    ]
    if mode == "ask":
        cmd += ["--mode", "ask"]
        if _ASK_MODEL:
            cmd += ["--model", _ASK_MODEL]
        prompt = prompt.rstrip() + _ASK_SUFFIX
    elif mode == "plan":
        cmd += ["--mode", "plan"]
    else:
        # Non-interactive voice path: allow tool calls without a TTY prompt.
        cmd += ["--force"]
    # Ask the CLI to also persist a short report — plan mode often returns
    # empty stdout to the parent after a reconnect tears the pipe.
    if mode == "plan":
        prompt = (
            f"{prompt}\n\nAlso write the full plan markdown to "
            f"docs/PLANO-LAST-AGENT.md in this workspace."
        )
    cmd.append(prompt)

    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    done = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_TIMEOUT.get(mode, 300.0),
        creationflags=flags,
        cwd=str(workspace),
    )
    stdout = done.stdout or ""
    stderr = done.stderr or ""
    recovered = False
    if not stdout.strip() and mode == "plan":
        from_docs = _recover_plan_from_docs(workspace)
        if from_docs:
            stdout = from_docs
            recovered = True
        else:
            from_transcript = _recover_plan_text()
            if from_transcript:
                stdout = from_transcript
                recovered = True
                print("[CursorAgent] recovered plan text from agent transcript")
    return done.returncode, stdout, stderr, recovered


def _run_cursor_job(
    *,
    prompt: str,
    workspace: Path,
    mode: str,
    source: str,
    player=None,
    session_memory=None,
    speak_done: bool = False,
) -> str:
    """Run the CLI job and return the outcome string for the model (or the log)."""
    model_note = f" model={_ASK_MODEL}" if mode == "ask" and _ASK_MODEL else ""
    print(
        f"[CursorAgent] mode={mode}{model_note} workspace={workspace} "
        f"source={source} prompt={prompt[:80]!r}"
    )
    if player:
        print(f"[CursorAgent] {mode}: {prompt[:120]}")
    # Log only while the CLI runs. Do NOT speak here — plugin_say injects
    # send_client_content mid-tool, which reconnects Live and kills the answer.
    # Spoken result comes from job_speak_nudge after tool_response.
    progress(
        player,
        f"cursor_agent {mode} em {workspace.name}",
        speak=False,
    )
    if session_memory is not None:
        try:
            session_memory.set_project(str(workspace), workspace.name)
            session_memory.set_job_running(
                tool="cursor_agent", request=prompt, mode=mode
            )
            session_memory.note_tool("cursor_agent", f"{mode} starting")
        except Exception:
            pass

    try:
        code, stdout, stderr, recovered = _run_agent(prompt, workspace, mode)
    except subprocess.TimeoutExpired:
        if session_memory is not None:
            try:
                session_memory.set_job_done(result="timed out", ok=False)
            except Exception:
                pass
        return outcome.failed(
            _ACTION,
            f"the Cursor Agent timed out after {_TIMEOUT.get(mode, 300):.0f}s",
            mode=mode,
            workspace=str(workspace),
        )
    except FileNotFoundError as exc:
        if session_memory is not None:
            try:
                session_memory.set_job_done(result=str(exc), ok=False)
            except Exception:
                pass
        return outcome.failed(_ACTION, str(exc))
    except Exception as exc:
        if session_memory is not None:
            try:
                session_memory.set_job_done(result=str(exc)[:240], ok=False)
            except Exception:
                pass
        return outcome.failed(_ACTION, str(exc)[:240], mode=mode)

    body = _truncate(stdout) or _truncate(stderr)
    if not body and mode == "plan":
        late = _recover_plan_from_docs(workspace, max_age_s=6 * 3600)
        if late:
            body = _truncate(late)
            recovered = True
    if not body:
        if session_memory is not None:
            try:
                session_memory.set_job_done(
                    result="CLI returned empty output", ok=False
                )
                session_memory.heal_empty_plan_failure()
            except Exception:
                pass
        return outcome.failed(
            _ACTION,
            "the Cursor Agent returned nothing — check agent login",
            mode=mode,
            exit_code=code,
        )

    joined = f"{stdout}\n{stderr}"
    if re.search(r"Authentication required|not logged in|agent login", joined, re.I):
        if session_memory is not None:
            try:
                session_memory.set_job_done(result="not logged in", ok=False)
            except Exception:
                pass
        return outcome.failed(
            _ACTION,
            "Cursor Agent is not logged in. Run agent login in a terminal",
            mode=mode,
        )

    report = outcome.untrusted("cursor-agent", body)
    progress(player, f"cursor_agent {mode} concluído", speak=speak_done)
    ok = (code == 0) or recovered
    if session_memory is not None:
        try:
            prefix = "Plano recuperado do disco. " if recovered else ""
            session_memory.set_job_done(
                result=(prefix + body)[:1200],
                ok=ok,
                recovered=recovered,
            )
        except Exception:
            pass
    if not ok:
        return outcome.unverified(
            _ACTION,
            "the Cursor Agent exited with an error; speak only what the report shows",
            mode=mode,
            workspace=str(workspace),
            source=source,
            exit_code=code,
            report=report,
        )
    return outcome.done(
        _ACTION,
        command=mode,
        workspace=str(workspace),
        source=source,
        recovered=recovered,
        report=report,
        verified=True,
    )


def cursor_agent(parameters: dict, player=None, session_memory=None) -> str:
    params = parameters or {}
    prompt = _clean_prompt(str(params.get("prompt") or params.get("text") or ""))
    # Voice default is ask (read-only). Edit must be explicit — otherwise
    # "onde está X?" silently opens a write agent.
    mode = str(params.get("mode") or "ask").strip().lower()
    if mode not in {"ask", "plan", "edit"}:
        mode = "ask"
    if not prompt:
        return outcome.failed(_ACTION, "say what the Cursor Agent should do")

    resolved = resolve_workspace(str(params.get("workspace") or ""))
    if resolved.candidates:
        choices = " | ".join(str(p) for p in resolved.candidates)
        return outcome.ask(
            _ACTION,
            resolved.error or "which project folder should cursor_agent use",
            candidates=outcome.untrusted("projects", choices),
        )
    if resolved.path is None:
        return outcome.failed(
            _ACTION,
            resolved.error
            or "workspace not found — pass a project name or call project_context list",
        )
    workspace = resolved.path

    # Edit changes the user's project — ask by voice first ("posso editar?").
    if mode == "edit":
        blocked = voice_confirm.gate(
            session_memory,
            action=_ACTION,
            key="cursor-agent-edit",
            summary=f"editar o código em {workspace.name}: {prompt[:160]}",
            params=params,
        )
        if blocked:
            # Gate already set speak_lock; clear any stale "edit done" fantasy.
            if session_memory is not None:
                try:
                    if "recusou" in blocked.lower():
                        session_memory.set_speak_lock(
                            "refused",
                            f"editar o código em {workspace.name}",
                        )
                    else:
                        session_memory.set_speak_lock(
                            "ask",
                            f"editar o código em {workspace.name}: {prompt[:120]}",
                        )
                except Exception:
                    pass
            return blocked
        if session_memory is not None:
            try:
                session_memory.clear_speak_lock()
            except Exception:
                pass

    return _run_cursor_job(
        prompt=prompt,
        workspace=workspace,
        mode=mode,
        source=resolved.source,
        player=player,
        session_memory=session_memory,
        speak_done=(mode == "edit"),
    )


TOOL = {
    "name": "cursor_agent",
    "description": (
        "Coding specialist. JARVIS decides; the Cursor Agent CLI edits and "
        "inspects a project folder. Use this for real repository work: fix a "
        "bug, explain code, plan a change, run tests. Pass prompt with the "
        "task in the user's words. Pass workspace as a project name "
        "(jarvis2, plataformaGames) or an absolute path; omit it to use the "
        "active project from project_context. Default mode is ask (read-only). "
        "mode=ask for questions/where-is/explain; mode=plan for a plan with no "
        "edits; mode=edit only when the user clearly wants files changed. "
        "Edit: first call without confirmed asks the user by voice "
        "('posso editar…?'); only after they say yes, call again with the "
        "same args and confirmed=yes. Never claim an edit is done before that. "
        "Spoken ESC/ask means ask — never edit. Speak one short summary when "
        "the report returns."
    ),
    "brief": (
        "Runs Cursor Agent CLI on a named or active workspace. ask/plan/edit."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "prompt": {
                "type": "STRING",
                "description": "What the Cursor Agent should do, in clear instructions.",
            },
            "workspace": {
                "type": "STRING",
                "description": (
                    "Project name (jarvis2) or absolute folder path. "
                    "Omit to use the active project."
                ),
            },
            "mode": {
                "type": "STRING",
                "description": "ask | plan | edit (default: ask)",
            },
            "confirmed": {
                "type": "STRING",
                "description": (
                    "For mode=edit only: pass yes after the user said yes "
                    "by voice. Omit on the first call."
                ),
            },
        },
        "required": ["prompt"],
    },
    "handler": cursor_agent,
}
