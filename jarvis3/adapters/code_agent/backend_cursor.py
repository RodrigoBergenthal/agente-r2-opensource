"""Cursor Agent CLI backend for Jarvis 3.0 CodeAgentAdapter (async, cancellable)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable

from jarvis3.adapters.code_agent.adapter import CodeAgentBackend
from jarvis3.jobs.contracts import (
    Artifact,
    EventEmitter,
    HealthStatus,
    JobResult,
    JobSpec,
    JobState,
)
from jarvis3.orchestrator.outcome import Outcome

_MAX_PROMPT = 4_000
_MAX_OUT = 6_000

# Single-line suffixes — prevents cmd.exe / PowerShell from truncating args on embedded newlines.
_ASK_SUFFIX = (
    "Answer in 1-3 short sentences with exact file path and line number. No preamble."
)
_PLAN_SUFFIX = (
    "Also write the full plan markdown to docs/PLANO-LAST-AGENT.md in this workspace."
)

_AUTH_ERROR_RE = re.compile(
    r"Authentication required|not logged in|agent login",
    re.IGNORECASE,
)

_DEFAULT_TIMEOUTS: dict[str, float] = {
    "ask": 90.0,
    "plan": 120.0,
    "edit": 300.0,
}


def _clean_prompt(text: str) -> str:
    """Collapse all whitespace/newlines into a single line capped at 4,000 chars."""
    return " ".join((text or "").split())[:_MAX_PROMPT]


def _truncate(text: str) -> str:
    """Keep the trailing 6,000 characters of CLI output."""
    cleaned = (text or "").strip()
    if len(cleaned) <= _MAX_OUT:
        return cleaned
    return "…\n" + cleaned[-_MAX_OUT:]


def _recover_plan_from_docs(workspace: Path, *, max_age_s: float = 45 * 60) -> str:
    """Recover a recently written plan from docs/PLANO-LAST-AGENT.md in the workspace."""
    saved = workspace / "docs" / "PLANO-LAST-AGENT.md"
    try:
        if saved.is_file() and (time.time() - saved.stat().st_mtime) <= max_age_s:
            text = saved.read_text(encoding="utf-8", errors="replace")
            if text.strip():
                return text
    except OSError:
        pass
    return ""


def _recover_plan_from_transcripts(
    *,
    projects_root: Path | None = None,
    max_age_minutes: int = 30,
) -> str:
    """Recover CreatePlan or last assistant text from recent Cursor agent transcripts."""
    root = projects_root if projects_root is not None else (Path.home() / ".cursor" / "projects")
    if not root.is_dir():
        return ""

    cutoff_ts = (datetime.now() - timedelta(minutes=max_age_minutes)).timestamp()
    newest: Path | None = None
    newest_mtime = 0.0

    for path in root.rglob("*.jsonl"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime < cutoff_ts:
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
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text" and part.get("text"):
                last_text = str(part["text"])
            if part.get("type") == "tool_use" and part.get("name") == "CreatePlan":
                args = part.get("input") or {}
                overview = str(args.get("overview") or "").strip()
                body = str(args.get("plan") or "").strip()
                title = str(args.get("name") or "plan").strip()
                plan = f"# {title}\n\n{overview}\n\n{body}".strip()
    return plan or last_text


async def _terminate_process_tree(
    proc: asyncio.subprocess.Process,
    *,
    grace_s: float = 1.5,
) -> None:
    """Terminate a subprocess and its entire process tree, leaving zero orphans."""
    if proc.returncode is not None:
        return

    try:
        proc.terminate()
    except (ProcessLookupError, OSError):
        pass

    try:
        await asyncio.wait_for(proc.wait(), timeout=max(0.0, grace_s))
        return
    except asyncio.TimeoutError:
        pass

    if os.name == "nt" and proc.pid:
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(proc.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            await killer.wait()
        except OSError:
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
    else:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass

    try:
        await proc.wait()
    except (ProcessLookupError, OSError):
        pass


class CursorCodeBackend(CodeAgentBackend):
    """Async CodeAgentBackend powered by the local Cursor Agent CLI."""

    name = "cursor"

    def __init__(
        self,
        *,
        script_path: str | Path | None = None,
        ask_model: str | None = None,
        command_builder: Callable[..., list[str]] | None = None,
        cancel_grace_s: float = 1.5,
    ) -> None:
        self._explicit_script_path: Path | None = (
            Path(script_path) if script_path is not None and str(script_path).strip() else None
        )
        self._ask_model: str = (
            ask_model.strip()
            if ask_model is not None
            else os.environ.get("JARVIS_CURSOR_ASK_MODEL", "composer-2.5-fast").strip()
        )
        self._command_builder = command_builder
        self._cancel_grace_s = max(0.0, float(cancel_grace_s))

    def resolve_script_path(self) -> Path | None:
        """Resolve the Cursor Agent CLI executable in priority order."""
        if self._explicit_script_path is not None:
            return self._explicit_script_path

        env_script = os.environ.get("CURSOR_AGENT_PS1", "").strip()
        if env_script:
            return Path(env_script)

        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        if local_appdata:
            base = Path(local_appdata) / "cursor-agent"
            for name in ("agent.ps1", "agent.cmd"):
                candidate = base / name
                if candidate.is_file():
                    return candidate

        for exe in ("agent", "agent.ps1", "agent.cmd"):
            found = shutil.which(exe)
            if found:
                return Path(found)

        return None

    def build_command(self, prompt: str, workspace: Path, mode: str) -> list[str]:
        """Build a single-line-prompt CLI invocation for ask/plan/edit modes."""
        normalized_mode = (mode or "ask").strip().lower()
        if normalized_mode not in {"ask", "plan", "edit"}:
            normalized_mode = "ask"

        single_line = _clean_prompt(prompt)
        if normalized_mode == "ask":
            final_prompt = f"{single_line} {_ASK_SUFFIX}".strip()
        elif normalized_mode == "plan":
            final_prompt = f"{single_line} {_PLAN_SUFFIX}".strip()
        else:
            final_prompt = single_line
        final_prompt = " ".join(final_prompt.split())

        if self._command_builder is not None:
            return [str(part) for part in self._command_builder(final_prompt, workspace, normalized_mode)]

        script = self.resolve_script_path()
        if script is None or not script.is_file():
            raise FileNotFoundError(
                "Cursor Agent CLI is not installed. Install it, then run agent login."
            )

        if script.suffix.lower() == ".ps1":
            cmd: list[str] = [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
            ]
        else:
            cmd = [str(script)]

        cmd += [
            "-p",
            "--trust",
            "--workspace",
            str(workspace),
            "--output-format",
            "text",
        ]

        if normalized_mode == "ask":
            cmd += ["--mode", "ask"]
            if self._ask_model:
                cmd += ["--model", self._ask_model]
        elif normalized_mode == "plan":
            cmd += ["--mode", "plan"]
        else:
            cmd += ["--force"]

        cmd.append(final_prompt)
        return cmd

    async def healthcheck(self) -> HealthStatus:
        """Return healthy if command_builder is injected or the Cursor CLI exists on disk."""
        t0 = time.monotonic()
        if self._command_builder is not None:
            return HealthStatus(
                status="healthy",
                latency_ms=round((time.monotonic() - t0) * 1000.0, 2),
                reason="command_builder_injected",
                details={"backend": self.name, "injected": True},
            )

        script = self.resolve_script_path()
        latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
        if script is None or not script.is_file():
            return HealthStatus(
                status="unavailable",
                latency_ms=latency_ms,
                reason="cursor_cli_not_found",
                details={"backend": self.name},
            )

        return HealthStatus(
            status="healthy",
            latency_ms=latency_ms,
            reason="cursor_cli_ready",
            details={"backend": self.name, "script_path": str(script)},
        )

    async def execute(
        self,
        spec: JobSpec,
        *,
        mode: str,
        read_only: bool,
        emit: EventEmitter,
        cancel_event: asyncio.Event,
    ) -> JobResult:
        """Execute Cursor Agent CLI asynchronously with real process-tree cancellation."""
        normalized_mode = (mode or "ask").strip().lower()
        if normalized_mode not in {"ask", "plan", "edit"}:
            normalized_mode = "ask"

        workspace = self._resolve_workspace(spec)
        base_metrics: dict[str, Any] = {
            "backend_used": self.name,
            "mode": normalized_mode,
            "read_only": read_only,
            "recovered": False,
        }

        if not _clean_prompt(spec.prompt):
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    "Prompt vazio para o Cursor Agent.",
                    error_code="EMPTY_PROMPT",
                    recoverable=True,
                ),
                metrics=base_metrics,
            )

        if not workspace.is_dir():
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    f"Workspace não encontrado: {workspace}",
                    error_code="WORKSPACE_NOT_FOUND",
                    recoverable=True,
                ),
                metrics=base_metrics,
            )

        emit(
            "job_progress",
            {
                "phase": f"cursor_{normalized_mode}",
                "message": f"[cursor] Executando modo '{normalized_mode}' em {workspace.name}.",
            },
        )

        if cancel_event.is_set():
            return JobResult(
                job_id=spec.job_id,
                state=JobState.CANCELLED,
                outcome=Outcome.failed(
                    f"Execução cursor ({normalized_mode}) cancelada.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                ),
                metrics=base_metrics,
            )

        try:
            cmd = self.build_command(spec.prompt, workspace, normalized_mode)
        except FileNotFoundError as exc:
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    str(exc),
                    error_code="CURSOR_CLI_NOT_FOUND",
                    recoverable=False,
                ),
                metrics=base_metrics,
            )

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(workspace),
                creationflags=creationflags,
            )
        except OSError as exc:
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    f"Falha ao iniciar Cursor Agent CLI: {exc}",
                    error_code="CURSOR_SPAWN_ERROR",
                    recoverable=True,
                ),
                metrics=base_metrics,
            )

        grace_s = spec.cancel_grace_s if spec.cancel_grace_s is not None else self._cancel_grace_s
        timeout_s = spec.timeout_s if spec.timeout_s > 0 else _DEFAULT_TIMEOUTS.get(normalized_mode, 300.0)

        comm_task = asyncio.create_task(proc.communicate())
        cancel_task = asyncio.create_task(cancel_event.wait())
        try:
            done_tasks, pending_tasks = await asyncio.wait(
                {comm_task, cancel_task},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if cancel_task in done_tasks:
                comm_task.cancel()
                await _terminate_process_tree(proc, grace_s=grace_s)
                try:
                    await comm_task
                except (asyncio.CancelledError, Exception):
                    pass
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        f"Execução cursor ({normalized_mode}) cancelada.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                    ),
                    metrics=base_metrics,
                )

            if comm_task not in done_tasks:
                for task in pending_tasks:
                    task.cancel()
                await _terminate_process_tree(proc, grace_s=grace_s)
                for task in pending_tasks:
                    try:
                        await task
                    except (asyncio.CancelledError, Exception):
                        pass
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.TIMED_OUT,
                    outcome=Outcome.failed(
                        f"Cursor Agent ({normalized_mode}) excedeu timeout de {timeout_s:.0f}s.",
                        error_code="JOB_TIMEOUT",
                        recoverable=True,
                    ),
                    metrics=base_metrics,
                )

            cancel_task.cancel()
            try:
                await cancel_task
            except asyncio.CancelledError:
                pass

            stdout_bytes, stderr_bytes = comm_task.result()

        except asyncio.CancelledError:
            comm_task.cancel()
            cancel_task.cancel()
            await _terminate_process_tree(proc, grace_s=grace_s)
            for task in (comm_task, cancel_task):
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            return JobResult(
                job_id=spec.job_id,
                state=JobState.CANCELLED,
                outcome=Outcome.failed(
                    f"Execução cursor ({normalized_mode}) cancelada.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                ),
                metrics=base_metrics,
            )

        stdout = (stdout_bytes or b"").decode("utf-8", errors="replace")
        stderr = (stderr_bytes or b"").decode("utf-8", errors="replace")
        exit_code = proc.returncode if proc.returncode is not None else -1
        recovered = False

        if not stdout.strip() and normalized_mode == "plan":
            from_docs = await asyncio.to_thread(_recover_plan_from_docs, workspace)
            if from_docs:
                stdout = from_docs
                recovered = True
            else:
                from_transcript = await asyncio.to_thread(_recover_plan_from_transcripts)
                if from_transcript:
                    stdout = from_transcript
                    recovered = True

        joined = f"{stdout}\n{stderr}"
        if _AUTH_ERROR_RE.search(joined):
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    "Cursor Agent não está autenticado. Execute 'agent login' no terminal.",
                    error_code="AUTH_REQUIRED",
                    recoverable=True,
                ),
                metrics={**base_metrics, "recovered": recovered, "exit_code": exit_code},
            )

        body = _truncate(stdout) or _truncate(stderr)
        if not body and normalized_mode == "plan":
            late = await asyncio.to_thread(_recover_plan_from_docs, workspace, max_age_s=6 * 3600)
            if late:
                body = _truncate(late)
                recovered = True

        metrics = {
            "backend_used": self.name,
            "mode": normalized_mode,
            "read_only": read_only,
            "recovered": recovered,
            "exit_code": exit_code,
        }

        if not body:
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    "Cursor Agent não retornou saída — verifique 'agent login'.",
                    error_code="EMPTY_OUTPUT",
                    recoverable=True,
                ),
                metrics=metrics,
            )

        plan_file = workspace / "docs" / "PLANO-LAST-AGENT.md"
        artifact_uri = (
            str(plan_file.resolve())
            if recovered and plan_file.is_file()
            else f"memory://{self.name}/{spec.job_id}"
        )
        artifact = Artifact(
            kind="diff" if normalized_mode == "edit" else "plan",
            label=f"Saída {normalized_mode} ({self.name})",
            uri=artifact_uri,
            metadata={"mode": normalized_mode, "recovered": recovered, "exit_code": exit_code},
        )

        ok = (exit_code == 0) or recovered
        if not ok:
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=Outcome.failed(
                    f"Cursor Agent ({normalized_mode}) encerrou com erro (código {exit_code}).",
                    error_code="CURSOR_CLI_ERROR",
                    recoverable=True,
                    untrusted_payload=body,
                ),
                artifacts=[artifact],
                metrics=metrics,
            )

        return JobResult(
            job_id=spec.job_id,
            state=JobState.DONE,
            outcome=Outcome.done(
                f"Cursor Agent concluiu '{normalized_mode}'.",
                untrusted_payload=body,
            ),
            artifacts=[artifact],
            metrics=metrics,
        )

    @staticmethod
    def _resolve_workspace(spec: JobSpec) -> Path:
        if spec.workspace_path:
            return Path(spec.workspace_path)
        if spec.workspace_id:
            candidate = Path(spec.workspace_id)
            if candidate.is_dir():
                return candidate
        return Path.cwd()
