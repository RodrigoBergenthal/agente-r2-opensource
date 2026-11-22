"""Tests for real CodeAgentAdapter backends (Antigravity + Cursor), failover, locks, and policies."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest

from jarvis3.adapters.code_agent import (
    AntigravityCodeBackend,
    CodeAgentAdapter,
    CodeAgentBackend,
    CursorCodeBackend,
    StubCodeAgentBackend,
)
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs import (
    AdapterRegistry,
    HealthStatus,
    JobResult,
    JobRuntime,
    JobSpec,
    JobState,
)
from jarvis3.memory import ProjectContextManager
from jarvis3.orchestrator.confirm_policy import ConfirmPolicy
from jarvis3.orchestrator.outcome import done, unwrap_untrusted

TEAMS_YAML = Path(__file__).resolve().parents[1] / "config" / "teams.yaml"


# ---------------------------------------------------------------------------
# Helpers / Fakes
# ---------------------------------------------------------------------------


class _FakeThought:
    """Minimal stand-in for google.antigravity.types.Thought."""

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeText:
    """Minimal stand-in for google.antigravity.types.Text."""

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeStreamResponse:
    """Async streaming response emulating google-antigravity ChatResponse."""

    def __init__(
        self,
        *,
        tokens: list[str],
        thoughts: list[str] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        delay_s: float = 0.0,
        raise_on_chunks: BaseException | None = None,
    ) -> None:
        self._tokens = list(tokens)
        self._thoughts = list(thoughts or [])
        self._tool_calls = list(tool_calls or [])
        self._delay_s = delay_s
        self._raise_on_chunks = raise_on_chunks
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def __aiter__(self):
        return self._iter_tokens()

    async def _iter_tokens(self):
        for tok in self._tokens:
            if self._delay_s > 0:
                await asyncio.sleep(self._delay_s)
            yield tok

    @property
    def chunks(self):
        """Unified cursor matching real ChatResponse.chunks."""

        async def _gen():
            if self._raise_on_chunks is not None and not (
                self._thoughts or self._tool_calls or self._tokens
            ):
                raise self._raise_on_chunks
            for item in self._thoughts:
                if self._delay_s > 0:
                    await asyncio.sleep(self._delay_s)
                yield _FakeThought(item)
            for item in self._tool_calls:
                if self._delay_s > 0:
                    await asyncio.sleep(self._delay_s)
                yield item
            for tok in self._tokens:
                if self._delay_s > 0:
                    await asyncio.sleep(self._delay_s)
                yield _FakeText(tok)
            if self._raise_on_chunks is not None:
                raise self._raise_on_chunks

        return _gen()

    @property
    def thoughts(self):
        async def _gen():
            for item in self._thoughts:
                if self._delay_s > 0:
                    await asyncio.sleep(self._delay_s)
                yield item

        return _gen()

    @property
    def tool_calls(self):
        async def _gen():
            for item in self._tool_calls:
                if self._delay_s > 0:
                    await asyncio.sleep(self._delay_s)
                yield item

        return _gen()


class _FakeAntigravityAgent:
    """Async context manager recording config and prompt for AntigravityCodeBackend."""

    def __init__(self, config: Any, response: _FakeStreamResponse, state: dict[str, Any]) -> None:
        self.config = config
        self._response = response
        self._state = state

    async def __aenter__(self) -> _FakeAntigravityAgent:
        self._state["entered"] = True
        self._state["configs"].append(self.config)
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._state["exited"] = True
        return False

    def chat(self, prompt: str) -> _FakeStreamResponse:
        self._state["prompts"].append(prompt)
        return self._response


def _normalize_tool_name(tool: Any) -> str:
    name_attr = getattr(tool, "name", None)
    if isinstance(name_attr, str) and name_attr and not name_attr.startswith("<"):
        raw = name_attr
    else:
        raw = str(tool)
    raw = raw.upper().replace("BUILTINTOOLS.", "")
    aliases = {
        "LIST_DIRECTORY": "LIST_DIR",
        "SEARCH_DIRECTORY": "SEARCH_DIR",
    }
    return aliases.get(raw, raw)


def _is_write_disabled(config: Any) -> bool:
    """Return True if LocalAgentConfig / fallback config disables write tools."""
    caps = getattr(config, "capabilities", None)
    if caps is None:
        return True
    enable_subagents = getattr(caps, "enable_subagents", True)
    write = {"CREATE_FILE", "EDIT_FILE", "RUN_COMMAND"}
    enabled = list(getattr(caps, "enabled_tools", None) or [])
    if enabled:
        enabled_names = {_normalize_tool_name(t) for t in enabled}
        # Allowlist path: write tools absent; discovery + FINISH present.
        # FINISH is mandatory — without it the harness ends with ExecutionError.
        required = {"LIST_DIR", "FIND_FILE", "VIEW_FILE", "FINISH"}
        return (
            write.isdisjoint(enabled_names)
            and required <= enabled_names
            and enable_subagents is False
        )
    disabled = list(getattr(caps, "disabled_tools", None) or [])
    disabled_names = {_normalize_tool_name(t) for t in disabled}
    return write <= disabled_names and enable_subagents is False


def _is_pid_alive(pid: int) -> bool:
    """Cross-platform check whether a process ID is still alive."""
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        stdout = (proc.stdout or b"").decode("utf-8", errors="replace")
        return f'"{pid}"' in stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class _ConcurrencyTrackingBackend(CodeAgentBackend):
    """Backend that measures concurrent executions for workspace lock tests."""

    def __init__(self, name: str = "antigravity", *, duration_s: float = 0.15) -> None:
        self.name = name
        self.duration_s = duration_s
        self.active = 0
        self.max_concurrent = 0
        self.order: list[tuple[str, str]] = []

    async def healthcheck(self) -> HealthStatus:
        return HealthStatus(status="healthy", latency_ms=1.0, reason="ready")

    async def execute(
        self,
        spec: JobSpec,
        *,
        mode: str,
        read_only: bool,
        emit: Any,
        cancel_event: asyncio.Event,
    ) -> JobResult:
        self.active += 1
        self.max_concurrent = max(self.max_concurrent, self.active)
        self.order.append(("start", spec.job_id))
        try:
            await asyncio.sleep(self.duration_s)
        finally:
            self.active -= 1
            self.order.append(("end", spec.job_id))
        return JobResult(
            job_id=spec.job_id,
            state=JobState.DONE,
            outcome=done(f"Concluído {spec.job_id}"),
            metrics={"backend_used": self.name, "mode": mode, "read_only": read_only},
        )


# ---------------------------------------------------------------------------
# 1. AntigravityCodeBackend tests (injected async fake agent)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_antigravity_backend_read_only_vs_edit_and_streaming(tmp_path: Path) -> None:
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _FakeStreamResponse(
            tokens=["Linha 1. ", "Linha 2."],
            thoughts=["Analisando módulo", "Verificando imports"],
            tool_calls=[{"name": "read_file"}],
        )
        return _FakeAntigravityAgent(config, resp, state)

    backend = AntigravityCodeBackend(agent_factory=factory, stream_thoughts=True)
    health = await backend.healthcheck()
    assert health.is_healthy is True

    # ask -> read_only=True (write tools disabled)
    ask_events: list[tuple[str, dict[str, Any]]] = []
    res_ask = await backend.execute(
        JobSpec(team="code_repo", intent="ask", prompt="Onde está o router?", workspace_path=str(tmp_path)),
        mode="ask",
        read_only=True,
        emit=lambda et, p: ask_events.append((et, p)),
        cancel_event=asyncio.Event(),
    )
    assert res_ask.state == JobState.DONE
    assert res_ask.metrics["backend_used"] == "antigravity"
    assert res_ask.metrics["read_only"] is True
    assert "Linha 1. Linha 2." in res_ask.outcome.untrusted_payload
    assert state["exited"] is True
    assert _is_write_disabled(state["configs"][-1]) is True

    phases = [p.get("phase") for et, p in ask_events if et == "job_progress"]
    assert "ask_thought" in phases
    assert "ask_tool_call" in phases
    assert "ask_stream" in phases

    # plan -> read_only=True (write tools disabled)
    res_plan = await backend.execute(
        JobSpec(team="code_repo", intent="plan", prompt="Planeja P0.5", workspace_path=str(tmp_path)),
        mode="plan",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    assert res_plan.state == JobState.DONE
    assert _is_write_disabled(state["configs"][-1]) is True
    assert res_plan.artifacts[0].kind == "plan"

    # edit -> read_only=False (write capabilities enabled)
    res_edit = await backend.execute(
        JobSpec(team="code_repo", intent="edit", prompt="Corrige typo", workspace_path=str(tmp_path)),
        mode="edit",
        read_only=False,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    assert res_edit.state == JobState.DONE
    assert _is_write_disabled(state["configs"][-1]) is False
    assert res_edit.artifacts[0].kind == "diff"


@pytest.mark.asyncio
async def test_antigravity_backend_cooperative_cancel(tmp_path: Path) -> None:
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}
    captured_response: list[_FakeStreamResponse] = []

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _FakeStreamResponse(
            tokens=[f"tok-{i}" for i in range(50)],
            thoughts=["pensando..."] * 20,
            delay_s=0.05,
        )
        captured_response.append(resp)
        return _FakeAntigravityAgent(config, resp, state)

    backend = AntigravityCodeBackend(agent_factory=factory)
    cancel_event = asyncio.Event()

    async def _trigger_cancel() -> None:
        await asyncio.sleep(0.06)
        cancel_event.set()

    canceller = asyncio.create_task(_trigger_cancel())
    t0 = time.monotonic()
    res = await backend.execute(
        JobSpec(team="code_repo", intent="ask", prompt="Análise longa", workspace_path=str(tmp_path)),
        mode="ask",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=cancel_event,
    )
    elapsed = time.monotonic() - t0
    await canceller

    assert res.state == JobState.CANCELLED
    assert res.outcome.error_code == "JOB_CANCELLED"
    assert state["exited"] is True
    assert captured_response[0].cancelled is True
    assert elapsed < 1.5


class _HangingSideStreamResponse:
    """Tokens finish, but thoughts/tool_calls hang (SDK quirk that caused false cancels)."""

    def __init__(self, tokens: list[str]) -> None:
        self._tokens = list(tokens)
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def __aiter__(self):
        return self._iter_tokens()

    async def _iter_tokens(self):
        for tok in self._tokens:
            yield tok

    @property
    def thoughts(self):
        async def _gen():
            await asyncio.sleep(30.0)
            yield "never"

        return _gen()

    @property
    def tool_calls(self):
        async def _gen():
            await asyncio.sleep(30.0)
            yield {"name": "never"}

        return _gen()


@pytest.mark.asyncio
async def test_antigravity_completes_when_side_streams_hang(tmp_path: Path) -> None:
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}

    def factory(config: Any) -> _FakeAntigravityAgent:
        return _FakeAntigravityAgent(
            config, _HangingSideStreamResponse(["Main entry: app.py"]), state
        )

    backend = AntigravityCodeBackend(agent_factory=factory, stream_thoughts=True)
    t0 = time.monotonic()
    res = await backend.execute(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="qual o arquivo principal?",
            workspace_path=str(tmp_path),
        ),
        mode="ask",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    elapsed = time.monotonic() - t0
    assert res.state == JobState.DONE
    assert "Main entry: app.py" in (res.outcome.untrusted_payload or "")
    assert elapsed < 2.0


@pytest.mark.asyncio
async def test_antigravity_timeout_via_runtime_is_timed_out_not_cancelled(
    tmp_path: Path,
) -> None:
    """JobRuntime must not mislabel ask timeout as adapter CANCELLED (Golden Path #7)."""

    class _SlowTokens(_HangingSideStreamResponse):
        async def _iter_tokens(self):
            await asyncio.sleep(5.0)
            yield "too late"

    state: dict[str, Any] = {
        "entered": False,
        "exited": False,
        "configs": [],
        "prompts": [],
    }

    def factory(config: Any) -> _FakeAntigravityAgent:
        return _FakeAntigravityAgent(config, _SlowTokens(["x"]), state)

    backend = AntigravityCodeBackend(agent_factory=factory)
    adapter = CodeAgentAdapter(
        backends={"antigravity": backend, "cursor": backend},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )
    registry = AdapterRegistry()
    registry.register_instance("code_agent", adapter)
    registry.register_team("code_repo", primary="code_agent")
    bus = EventBus()
    events: list[BaseEvent] = []
    bus.subscribe(None, events.append)
    runtime = JobRuntime(registry, event_bus=bus, default_cancel_grace_s=0.2)

    handle = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="arquivo principal",
            workspace_path=str(tmp_path),
            timeout_s=0.25,
        )
    )
    res = await runtime.wait(handle.job_id, timeout=3.0)
    assert res.state == JobState.TIMED_OUT
    assert res.outcome.error_code == "JOB_TIMEOUT"
    terminal = [
        e.event_type
        for e in events
        if e.event_type in {"job_cancelled", "job_failed", "job_done"}
    ]
    assert "job_cancelled" not in terminal
    assert "job_failed" in terminal


# ---------------------------------------------------------------------------
# 2. CursorCodeBackend tests
# ---------------------------------------------------------------------------


def test_cursor_build_command_single_line_and_modes(tmp_path: Path) -> None:
    fake_script = tmp_path / "agent.ps1"
    fake_script.write_text("# stub", encoding="utf-8")

    backend = CursorCodeBackend(script_path=fake_script)
    multiline = "Linha 1\n\nLinha 2\r\n  Linha 3  "

    # ask -> composer-2.5-fast + single-line prompt
    cmd_ask = backend.build_command(multiline, tmp_path, "ask")
    assert cmd_ask[0].lower() == "powershell.exe"
    assert "--mode" in cmd_ask and "ask" in cmd_ask
    assert "--model" in cmd_ask
    model_idx = cmd_ask.index("--model")
    assert cmd_ask[model_idx + 1] == "composer-2.5-fast"
    assert "\n" not in cmd_ask[-1] and "\r" not in cmd_ask[-1]
    assert "Linha 1 Linha 2 Linha 3" in cmd_ask[-1]

    # plan -> single-line prompt including docs/PLANO-LAST-AGENT.md instruction
    cmd_plan = backend.build_command(multiline, tmp_path, "plan")
    assert "--mode" in cmd_plan and "plan" in cmd_plan
    assert "\n" not in cmd_plan[-1] and "\r" not in cmd_plan[-1]
    assert "docs/PLANO-LAST-AGENT.md" in cmd_plan[-1]

    # edit -> --force + single-line prompt
    cmd_edit = backend.build_command(multiline, tmp_path, "edit")
    assert "--force" in cmd_edit
    assert "\n" not in cmd_edit[-1] and "\r" not in cmd_edit[-1]


@pytest.mark.asyncio
async def test_cursor_plan_recovers_from_docs_when_stdout_empty(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    plan_file = docs_dir / "PLANO-LAST-AGENT.md"
    plan_file.write_text("# Plano Real\n\n1. Passo um\n2. Passo dois\n", encoding="utf-8")

    # Command exits 0 with empty stdout
    backend = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [sys.executable, "-c", "pass"]
    )
    res = await backend.execute(
        JobSpec(team="code_repo", intent="plan", prompt="Cria plano", workspace_path=str(tmp_path)),
        mode="plan",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    assert res.state == JobState.DONE
    assert res.metrics["recovered"] is True
    assert "Plano Real" in res.outcome.untrusted_payload
    assert Path(res.artifacts[0].uri) == plan_file.resolve()


@pytest.mark.asyncio
async def test_cursor_detects_auth_required(tmp_path: Path) -> None:
    backend = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('Authentication required. Please run agent login.'); sys.exit(1)",
        ]
    )
    res = await backend.execute(
        JobSpec(team="code_repo", intent="ask", prompt="Oi", workspace_path=str(tmp_path)),
        mode="ask",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_cursor_real_subprocess_cancel_via_job_runtime_no_orphan(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    child_code = (
        f"import os, pathlib, time; "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8'); "
        f"time.sleep(30)"
    )

    cursor_backend = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [sys.executable, "-c", child_code],
        cancel_grace_s=0.3,
    )
    ag_down = AntigravityCodeBackend(
        check_auth_fn=lambda: HealthStatus(status="unavailable", reason="auth_error")
    )
    adapter = CodeAgentAdapter(
        backends={"antigravity": ag_down, "cursor": cursor_backend},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=EventBus(), default_cancel_grace_s=1.0)

    handle = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="Dorme 30s",
            workspace_id="ws-cancel",
            workspace_path=str(tmp_path),
        )
    )

    # Wait until child Python process actually started and wrote its PID
    deadline = time.monotonic() + 5.0
    while not pid_file.is_file() and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert pid_file.is_file(), "Subprocesso Python filho não iniciou a tempo"
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert _is_pid_alive(child_pid) is True

    t0 = time.monotonic()
    acks = await runtime.cancel(handle.job_id, reason="user_voice")
    res = await runtime.wait(handle.job_id, timeout=3.0)
    cancel_elapsed = time.monotonic() - t0

    assert len(acks) == 1 and acks[0].accepted is True
    assert res.state == JobState.CANCELLED
    assert cancel_elapsed < 3.0, f"Cancelamento demorou {cancel_elapsed:.2f}s (>= 3s)"

    # Confirm child PID is dead (zero orphan process)
    await asyncio.sleep(0.1)
    assert _is_pid_alive(child_pid) is False, f"Processo órfão ainda vivo: PID={child_pid}"


# ---------------------------------------------------------------------------
# 3. Automatic failover antigravity -> cursor behind CodeAgentAdapter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_antigravity_auth_error_failover_to_cursor(tmp_path: Path) -> None:
    ag_unauth = AntigravityCodeBackend(
        check_auth_fn=lambda: HealthStatus(status="unavailable", reason="auth_error")
    )
    cursor_ok = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [
            sys.executable,
            "-c",
            "print('Resposta real do cursor fallback')",
        ]
    )
    adapter = CodeAgentAdapter(
        backends={"antigravity": ag_unauth, "cursor": cursor_ok},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )

    health = await adapter.healthcheck()
    assert health.status == "degraded"
    assert health.is_available is True
    assert health.details.get("active_backend") == "cursor"
    assert health.details.get("fallback_triggered") is True

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=EventBus())

    handle = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="Explica a arquitetura",
            workspace_id="jarvis-3.0",
            workspace_path=str(tmp_path),
        )
    )
    res = await runtime.wait(handle.job_id, timeout=5.0)
    assert res.state == JobState.DONE
    assert res.metrics["backend_used"] == "cursor"
    assert res.metrics["fallback_triggered"] is True
    assert "Resposta real do cursor fallback" in unwrap_untrusted(res.outcome.untrusted_payload)


class _AntigravityExecutionError(RuntimeError):
    """Stand-in for google.antigravity.types.AntigravityExecutionError."""

    pass


# Alias so type(exc).__name__ matches production class name in summaries.
_AntigravityExecutionError.__name__ = "AntigravityExecutionError"


@pytest.mark.asyncio
async def test_antigravity_execution_error_surfaces_real_message(tmp_path: Path) -> None:
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _FakeStreamResponse(
            tokens=[],
            raise_on_chunks=_AntigravityExecutionError(
                "finish tool is not enabled in capabilities"
            ),
        )
        return _FakeAntigravityAgent(config, resp, state)

    backend = AntigravityCodeBackend(agent_factory=factory)
    res = await backend.execute(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="qual o arquivo principal?",
            workspace_path=str(tmp_path),
        ),
        mode="ask",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "ANTIGRAVITY_ERROR"
    assert res.outcome.recoverable is True
    assert "AntigravityExecutionError" in res.outcome.voice_summary
    assert "finish tool is not enabled" in res.outcome.voice_summary
    assert "finish tool is not enabled" in (res.outcome.untrusted_payload or "")
    assert res.outcome.meta.get("execution_error") is True
    assert _is_write_disabled(state["configs"][-1]) is True


@pytest.mark.asyncio
async def test_antigravity_execution_error_failover_to_cursor(tmp_path: Path) -> None:
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _FakeStreamResponse(
            tokens=["partial"],
            tool_calls=[{"name": "find_file"}],
            raise_on_chunks=_AntigravityExecutionError("Turn failed after tools"),
        )
        return _FakeAntigravityAgent(config, resp, state)

    ag = AntigravityCodeBackend(agent_factory=factory)
    cursor_ok = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [
            sys.executable,
            "-c",
            "print('Arquivo principal: app.py / testes em tests/')",
        ]
    )
    adapter = CodeAgentAdapter(
        backends={"antigravity": ag, "cursor": cursor_ok},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )
    # Primary is healthy at select time — failure happens mid-execute.
    health = await adapter.healthcheck()
    assert health.status == "healthy"

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=EventBus())

    handle = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="ler os testes da aplicação",
            workspace_id="jarvis-3.0",
            workspace_path=str(tmp_path),
        )
    )
    res = await runtime.wait(handle.job_id, timeout=5.0)
    assert res.state == JobState.DONE
    assert res.metrics["backend_used"] == "cursor"
    assert res.metrics["fallback_triggered"] is True
    assert res.metrics.get("failover_reason") == "ANTIGRAVITY_ERROR"
    assert "Arquivo principal" in unwrap_untrusted(res.outcome.untrusted_payload)


@pytest.mark.asyncio
async def test_antigravity_edit_execution_error_failover_to_cursor(
    tmp_path: Path,
) -> None:
    """Edit mode must also fail over on Antigravity ExecutionError (Golden Path #7)."""
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _FakeStreamResponse(
            tokens=["editing"],
            tool_calls=[{"name": "edit_file"}],
            raise_on_chunks=_AntigravityExecutionError("Edit turn failed"),
        )
        return _FakeAntigravityAgent(config, resp, state)

    ag = AntigravityCodeBackend(agent_factory=factory)
    cursor_ok = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [
            sys.executable,
            "-c",
            "print('Edit aplicada via cursor failover')",
        ]
    )
    adapter = CodeAgentAdapter(
        backends={"antigravity": ag, "cursor": cursor_ok},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=EventBus())

    handle = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="edit",
            prompt="adicione comentario aceito na linha 2",
            workspace_id="jarvis-3.0",
            workspace_path=str(tmp_path),
            metadata={"confirmed": True},
        )
    )
    res = await runtime.wait(handle.job_id, timeout=5.0)
    assert res.state == JobState.DONE
    assert res.metrics["backend_used"] == "cursor"
    assert res.metrics["fallback_triggered"] is True
    assert res.metrics.get("mode") == "edit"
    assert "Edit aplicada" in unwrap_untrusted(res.outcome.untrusted_payload)


def test_read_only_allowlist_includes_finish(tmp_path: Path) -> None:
    backend = AntigravityCodeBackend(agent_factory=lambda config: config)
    cfg = backend._build_config(
        JobSpec(team="code_repo", intent="ask", prompt="ping", workspace_path=str(tmp_path)),
        read_only=True,
    )
    assert _is_write_disabled(cfg) is True
    enabled = list(getattr(cfg.capabilities, "enabled_tools", None) or [])
    names = {_normalize_tool_name(t) for t in enabled}
    assert "FINISH" in names
    assert "FIND_FILE" in names
    assert "VIEW_FILE" in names
    assert "CREATE_FILE" not in names
    assert "EDIT_FILE" not in names
    assert "RUN_COMMAND" not in names


def test_from_config_builds_real_or_stub_backends() -> None:
    registry = AdapterRegistry(TEAMS_YAML)
    team_cfg = registry.get_team_config("code_repo")
    assert team_cfg is not None

    real_adapter = CodeAgentAdapter.from_config(team_cfg, use_real_backends=True)
    assert isinstance(real_adapter._backends["antigravity"], AntigravityCodeBackend)
    assert isinstance(real_adapter._backends["cursor"], CursorCodeBackend)

    stub_adapter = CodeAgentAdapter.from_config(team_cfg, use_real_backends=False)
    assert isinstance(stub_adapter._backends["antigravity"], StubCodeAgentBackend)
    assert isinstance(stub_adapter._backends["cursor"], StubCodeAgentBackend)


# ---------------------------------------------------------------------------
# 4. Exclusive workspace lock (2 edits same ws vs 2 asks / distinct ws)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workspace_lock_two_edits_same_ws_serialize_vs_parallel_asks_and_distinct_ws() -> None:
    # A) Two edits on the SAME workspace serialize (max_concurrent == 1)
    tracker_same = _ConcurrencyTrackingBackend("antigravity", duration_s=0.14)
    adapter_same = CodeAgentAdapter(backends={"antigravity": tracker_same})
    reg_same = AdapterRegistry(TEAMS_YAML)
    reg_same.register_instance("code_agent", adapter_same)
    rt_same = JobRuntime(reg_same, event_bus=EventBus())

    h1 = await rt_same.start(
        JobSpec(team="code_repo", intent="edit", prompt="Edit 1", workspace_id="repo-lock")
    )
    await asyncio.sleep(0.02)
    h2 = await rt_same.start(
        JobSpec(team="code_repo", intent="edit", prompt="Edit 2", workspace_id="repo-lock")
    )
    assert h2.state == JobState.QUEUED

    r1, r2 = await asyncio.gather(
        rt_same.wait(h1.job_id, timeout=2.0),
        rt_same.wait(h2.job_id, timeout=2.0),
    )
    assert r1.state == JobState.DONE and r2.state == JobState.DONE
    assert tracker_same.max_concurrent == 1
    assert not rt_same.locks.locked_keys()

    # B) Two asks on the SAME workspace run in PARALLEL (max_concurrent == 2)
    tracker_ask = _ConcurrencyTrackingBackend("antigravity", duration_s=0.14)
    adapter_ask = CodeAgentAdapter(backends={"antigravity": tracker_ask})
    reg_ask = AdapterRegistry(TEAMS_YAML)
    reg_ask.register_instance("code_agent", adapter_ask)
    rt_ask = JobRuntime(reg_ask, event_bus=EventBus())

    ha1 = await rt_ask.start(
        JobSpec(team="code_repo", intent="ask", prompt="Ask 1", workspace_id="repo-lock")
    )
    ha2 = await rt_ask.start(
        JobSpec(team="code_repo", intent="ask", prompt="Ask 2", workspace_id="repo-lock")
    )
    await asyncio.gather(
        rt_ask.wait(ha1.job_id, timeout=2.0),
        rt_ask.wait(ha2.job_id, timeout=2.0),
    )
    assert tracker_ask.max_concurrent == 2

    # C) Two edits on DISTINCT workspaces run in PARALLEL (max_concurrent == 2)
    tracker_diff = _ConcurrencyTrackingBackend("antigravity", duration_s=0.14)
    adapter_diff = CodeAgentAdapter(backends={"antigravity": tracker_diff})
    reg_diff = AdapterRegistry(TEAMS_YAML)
    reg_diff.register_instance("code_agent", adapter_diff)
    rt_diff = JobRuntime(reg_diff, event_bus=EventBus())

    hd1 = await rt_diff.start(
        JobSpec(team="code_repo", intent="edit", prompt="Edit A", workspace_id="repo-a")
    )
    hd2 = await rt_diff.start(
        JobSpec(team="code_repo", intent="edit", prompt="Edit B", workspace_id="repo-b")
    )
    await asyncio.gather(
        rt_diff.wait(hd1.job_id, timeout=2.0),
        rt_diff.wait(hd2.job_id, timeout=2.0),
    )
    assert tracker_diff.max_concurrent == 2


# ---------------------------------------------------------------------------
# 5. ProjectContextManager + ConfirmPolicy Level 1 integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_project_context_no_active_fallback_and_confirm_policy_level1(tmp_path: Path) -> None:
    roots = tmp_path / "workspace_root"
    proj_real = roots / "jarvis_app"
    proj_amb_1 = roots / "alpha_web"
    proj_amb_2 = roots / "alpha_api"
    for d in (proj_real, proj_amb_1, proj_amb_2):
        d.mkdir(parents=True, exist_ok=True)

    bus = EventBus()
    events: list[BaseEvent] = []
    bus.subscribe(None, events.append)

    pm = ProjectContextManager(
        tmp_path / "projects.json",
        search_roots=[roots],
        allowed_roots=[roots],
        event_bus=bus,
    )
    # Set an active project to prove unknown names do NOT fall back to active
    assert pm.set_project("jarvis_app").status == "done"

    confirm_policy = ConfirmPolicy(event_bus=bus)
    stub = StubCodeAgentBackend("antigravity", healthy=True)
    adapter = CodeAgentAdapter(
        backends={"antigravity": stub},
        project_manager=pm,
        confirm_policy=confirm_policy,
    )

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=bus)

    # 1) Unknown project -> PROJECT_NOT_FOUND (ZERO active_fallback!)
    h_missing = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="Lê README",
            workspace_id="projeto_inexistente_xyz",
        )
    )
    r_missing = await runtime.wait(h_missing.job_id, timeout=2.0)
    assert r_missing.state == JobState.FAILED
    assert r_missing.outcome.status == "failed"
    assert r_missing.outcome.error_code == "PROJECT_NOT_FOUND"
    assert len(stub.calls) == 0

    # 2) Ambiguous project -> Outcome.ask requesting disambiguation
    h_amb = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="Lê README",
            workspace_id="alpha",
        )
    )
    r_amb = await runtime.wait(h_amb.job_id, timeout=2.0)
    assert r_amb.state == JobState.DONE
    assert r_amb.outcome.status == "ask"
    assert len(r_amb.outcome.meta.get("candidates", [])) == 2
    assert len(stub.calls) == 0

    # 3) Valid project + ask (Level 0) -> executes immediately without confirmation
    h_ask = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="Lista arquivos",
            workspace_id="jarvis_app",
        )
    )
    r_ask = await runtime.wait(h_ask.job_id, timeout=2.0)
    assert r_ask.state == JobState.DONE
    assert r_ask.outcome.status == "done"
    assert len(stub.calls) == 1

    # 4) Valid project + edit WITHOUT confirmed=True -> blocked by ConfirmPolicy Level 1
    h_edit_blocked = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="edit",
            prompt="Refatora main.py",
            workspace_id="jarvis_app",
        )
    )
    r_edit_blocked = await runtime.wait(h_edit_blocked.job_id, timeout=2.0)
    assert r_edit_blocked.state == JobState.DONE
    assert r_edit_blocked.outcome.status == "ask"
    assert "editar o código em jarvis_app" in r_edit_blocked.outcome.voice_summary
    assert len(stub.calls) == 1  # backend NOT called!
    assert any(ev.event_type == "confirm_requested" for ev in events)

    # Voice approval resolves the pending Level 1 confirmation
    resolved = confirm_policy.resolve_voice_reply("sim")
    assert resolved is not None and resolved[1] is True

    # 5) Valid project + edit WITH confirmed=True -> executes backend cleanly
    h_edit_ok = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="edit",
            prompt="Refatora main.py",
            workspace_id="jarvis_app",
            metadata={"confirmed": True},
        )
    )
    r_edit_ok = await runtime.wait(h_edit_ok.job_id, timeout=2.0)
    assert r_edit_ok.state == JobState.DONE
    assert r_edit_ok.outcome.status == "done"
    assert len(stub.calls) == 2


# ---------------------------------------------------------------------------
# 6. Progress stall watchdog + failover + HUD/status visibility (code_agent)
# ---------------------------------------------------------------------------


class _SilentHangingResponse:
    """Simulates SDK hanging before the first chunk (never yields)."""

    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    @property
    def chunks(self):
        async def _gen():
            await asyncio.sleep(60.0)
            yield _FakeText("never")

        return _gen()


@pytest.mark.asyncio
async def test_antigravity_stall_at_start_triggers_failover_to_cursor(tmp_path: Path) -> None:
    """Silent hang after ask_start must stall-out and fail over to cursor in << 360s."""
    from jarvis3.hud.bridge import HudRuntimeWiring, NullUiBridge
    from jarvis3.hud.events import JobUpdated

    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}
    captured: list[_SilentHangingResponse] = []

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _SilentHangingResponse()
        captured.append(resp)
        return _FakeAntigravityAgent(config, resp, state)

    ag = AntigravityCodeBackend(agent_factory=factory, progress_stall_s=0.15)
    cursor_ok = CursorCodeBackend(
        command_builder=lambda _p, _w, _m: [
            sys.executable,
            "-c",
            "print('O arquivo principal é jarvis3/app.py (função main).')",
        ]
    )
    adapter = CodeAgentAdapter(
        backends={"antigravity": ag, "cursor": cursor_ok},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )

    bus = EventBus()
    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(bridge=bridge, event_bus=bus)
    events: list[BaseEvent] = []
    bus.subscribe(None, events.append)

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=bus)

    t0 = time.monotonic()
    handle = await runtime.start(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="qual o arquivo principal do projeto?",
            workspace_id="jarvis-3.0",
            workspace_path=str(tmp_path),
        )
    )
    res = await runtime.wait(handle.job_id, timeout=5.0)
    elapsed = time.monotonic() - t0
    wiring.close()

    assert elapsed < 3.0
    assert res.state == JobState.DONE
    assert res.metrics["backend_used"] == "cursor"
    assert res.metrics["fallback_triggered"] is True
    assert res.metrics.get("failover_reason") == "ANTIGRAVITY_STALL"
    assert "jarvis3/app.py" in unwrap_untrusted(res.outcome.untrusted_payload)
    assert captured and captured[0].cancelled is True

    progress_phases = [
        e.payload.get("phase") for e in events if e.event_type == "job_progress"
    ]
    assert "ask_start" in progress_phases
    assert "ask_stall" in progress_phases
    assert "ask_failover" in progress_phases

    hud_job_events = [ev for ev in bridge.events if isinstance(ev, JobUpdated)]
    assert any("Sem progresso" in ev.stage for ev in hud_job_events)
    assert any(ev.backend == "cursor" for ev in hud_job_events)


@pytest.mark.asyncio
async def test_antigravity_stall_when_aenter_hangs_returns_timed_out_stall(tmp_path: Path) -> None:
    """Even if __aenter__ hangs before chat(), stall watchdog must fire cleanly."""

    class _HangingEnterAgent:
        async def __aenter__(self):
            await asyncio.sleep(60.0)
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    backend = AntigravityCodeBackend(
        agent_factory=lambda _cfg: _HangingEnterAgent(),
        progress_stall_s=0.12,
    )
    emitted: list[tuple[str, dict[str, Any]]] = []

    t0 = time.monotonic()
    res = await backend.execute(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="arquivo principal?",
            workspace_path=str(tmp_path),
        ),
        mode="ask",
        read_only=True,
        emit=lambda et, p: emitted.append((et, p)),
        cancel_event=asyncio.Event(),
    )
    elapsed = time.monotonic() - t0

    assert elapsed < 1.5
    assert res.state == JobState.TIMED_OUT
    assert res.outcome.error_code == "ANTIGRAVITY_STALL"
    assert res.outcome.recoverable is True
    assert res.outcome.meta.get("stalled") is True
    assert any(p.get("phase") == "ask_stall" for et, p in emitted if et == "job_progress")


@pytest.mark.asyncio
async def test_antigravity_progress_resets_stall_watchdog(tmp_path: Path) -> None:
    """Streaming thoughts/tool_calls/tokens faster than progress_stall_s must NOT false-stall."""
    state: dict[str, Any] = {"entered": False, "exited": False, "configs": [], "prompts": []}

    def factory(config: Any) -> _FakeAntigravityAgent:
        resp = _FakeStreamResponse(
            thoughts=["Listando raiz", "Lendo app.py"],
            tool_calls=[{"name": "LIST_DIR"}, {"name": "VIEW_FILE"}],
            tokens=["Entrypoint: ", "jarvis3/app.py"],
            delay_s=0.06,
        )
        return _FakeAntigravityAgent(config, resp, state)

    # Total runtime ~0.36s > progress_stall_s=0.20s, but each step is 0.06s < 0.20s.
    backend = AntigravityCodeBackend(agent_factory=factory, progress_stall_s=0.20)
    res = await backend.execute(
        JobSpec(
            team="code_repo",
            intent="ask",
            prompt="arquivo principal?",
            workspace_path=str(tmp_path),
        ),
        mode="ask",
        read_only=True,
        emit=lambda _et, _p: None,
        cancel_event=asyncio.Event(),
    )
    assert res.state == JobState.DONE
    assert "jarvis3/app.py" in (res.outcome.untrusted_payload or "")


def test_from_config_reads_progress_stall_s_from_teams_yaml() -> None:
    registry = AdapterRegistry(TEAMS_YAML)
    team_cfg = registry.get_team_config("code_repo")
    assert team_cfg is not None
    real_adapter = CodeAgentAdapter.from_config(team_cfg, use_real_backends=True)
    ag = real_adapter._backends["antigravity"]
    assert isinstance(ag, AntigravityCodeBackend)
    assert ag._progress_stall_s == 30.0


@pytest.mark.asyncio
async def test_status_query_achou_and_narrator_reports_phase_and_stall_age() -> None:
    """'Achou?' routes to status_query and Narrator exposes backend, phase, and stall age."""
    from jarvis3.orchestrator.narrator import Narrator
    from jarvis3.orchestrator.router import OrchestratorRouter

    bus = EventBus()
    stub = StubCodeAgentBackend("antigravity", healthy=True, duration_s=5.0)
    adapter = CodeAgentAdapter(backends={"antigravity": stub})
    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter)
    runtime = JobRuntime(registry, event_bus=bus)
    narrator = Narrator(event_bus=bus, job_runtime=runtime)
    router = OrchestratorRouter(job_runtime=runtime, narrator=narrator)

    handle = await runtime.start(
        JobSpec(team="code_repo", intent="ask", prompt="qual o arquivo principal?")
    )
    await asyncio.sleep(0.05)

    # Simulate 25s without progress in ask_start phase.
    rec = runtime._jobs[handle.job_id]
    rec.snapshot.phase = "ask_start"
    rec.last_progress_monotonic = time.monotonic() - 25.0

    action_status = router.classify_utterance("Achou?")
    assert action_status.kind == "status_query"
    assert "code_repo:antigravity" in action_status.reply_text
    assert "fase ask_start" in action_status.reply_text
    assert "sem progresso há" in action_status.reply_text

    # No false positive on normal conversation containing 'achou'.
    action_chat = router.classify_utterance("Você achou legal esse filme?")
    assert action_chat.kind == "companion"

    await runtime.cancel(handle.job_id, reason="test_cleanup")
    narrator.close()
