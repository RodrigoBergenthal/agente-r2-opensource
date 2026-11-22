"""Google Antigravity SDK backend for Jarvis 3.0 CodeAgentAdapter.

Lazy-imports ``google.antigravity`` so importing this module never fails when
the SDK is absent. Enforces read-only safety for ``ask``/``plan`` modes by
never passing ``CapabilitiesConfig()`` unless ``read_only=False`` (``edit``).
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import inspect
import os
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from jarvis3.adapters.code_agent.adapter import CodeAgentBackend
from jarvis3.jobs.contracts import (
    Artifact,
    EventEmitter,
    HealthStatus,
    JobResult,
    JobSpec,
    JobState,
)
from jarvis3.orchestrator.outcome import Outcome, failed

_SDK_MODULE_NAME = "google.antigravity"


@dataclass
class _FallbackCapabilitiesConfig:
    """Lightweight stand-in used only when agent_factory is injected without the SDK."""

    enabled: bool = True
    enable_subagents: bool = True
    enabled_tools: list[str] | None = None
    disabled_tools: list[str] | None = None


@dataclass
class _FallbackLocalAgentConfig:
    """Lightweight stand-in used only when agent_factory is injected without the SDK."""

    system_instructions: str | None = None
    capabilities: Any = None
    workspaces: list[str] | None = None


def _is_sdk_installed() -> bool:
    """Return True if google.antigravity is discoverable without importing it."""
    try:
        return importlib.util.find_spec(_SDK_MODULE_NAME) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def _lazy_import_sdk() -> Any:
    """Lazy-import google.antigravity on demand."""
    return importlib.import_module(_SDK_MODULE_NAME)


def _has_default_auth() -> bool:
    """Check whether required credentials for LocalAgentConfig are present in env.

    Smoke-tested against google-antigravity 0.1.24: LocalAgentConfig requires
    GEMINI_API_KEY (or explicit Vertex configuration via GOOGLE_CLOUD_PROJECT
    when vertex mode is used). Without GEMINI_API_KEY, Agent.__aenter__ raises
    AntigravityValidationError.
    """
    return bool((os.environ.get("GEMINI_API_KEY") or "").strip())


def _format_tool_call(tool_call: Any) -> str:
    """Format a tool_call event from SDK or mock into a concise progress string."""
    if isinstance(tool_call, str):
        return tool_call
    if isinstance(tool_call, dict):
        name = tool_call.get("name") or tool_call.get("tool") or "tool"
        return f"tool_call:{name}"
    name = getattr(tool_call, "name", None) or getattr(tool_call, "tool_name", None)
    if name:
        return f"tool_call:{name}"
    return str(tool_call)


def _format_chunk(chunk: Any) -> str:
    """Extract text from a streamed response chunk."""
    if chunk is None:
        return ""
    if isinstance(chunk, str):
        return chunk
    text = getattr(chunk, "text", None)
    if isinstance(text, str):
        return text
    return str(chunk)


def _format_exception_detail(exc: BaseException, *, limit: int = 240) -> str:
    """Compact single-line exception detail for voice_summary / meta."""
    raw = str(exc).strip() or type(exc).__name__
    compact = " ".join(raw.split())
    if len(compact) > limit:
        return compact[: limit - 1] + "…"
    return compact


def _classify_stream_chunk(chunk: Any) -> tuple[str, Any]:
    """Classify an SDK/mock stream chunk as text, thought, or tool_call."""
    if chunk is None:
        return "text", ""
    if isinstance(chunk, str):
        return "text", chunk
    if isinstance(chunk, dict) and ("name" in chunk or "tool" in chunk):
        return "tool_call", chunk

    type_name = type(chunk).__name__
    # Match SDK Thought/Text and test doubles (_FakeThought / _FakeText).
    if "Thought" in type_name:
        return "thought", _format_chunk(chunk)
    if type_name == "Text" or type_name.endswith("Text"):
        return "text", _format_chunk(chunk)
    if type_name in {"ToolCall", "ToolResult"} or type_name.endswith("ToolCall"):
        return "tool_call", chunk

    # Duck-typed ToolCall (has name, no conversational text payload).
    if getattr(chunk, "name", None) and not hasattr(chunk, "text"):
        return "tool_call", chunk
    if hasattr(chunk, "text"):
        return "text", _format_chunk(chunk)
    return "text", _format_chunk(chunk)


_READ_ONLY_TOOL_NAMES: tuple[str, ...] = (
    "VIEW_FILE",
    "LIST_DIR",
    "FIND_FILE",
    "SEARCH_DIR",
    "SEARCH_WEB",
    "READ_URL_CONTENT",
    # enabled_tools is a full allowlist (replaces harness defaults). Without
    # FINISH the agent cannot end the turn and the harness raises
    # AntigravityExecutionError after a long tool loop.
    "FINISH",
)

_DEFAULT_ASK_INSTRUCTIONS = (
    "Modo leitura (ask): responda em pt-BR em 1 a 3 frases curtas, citando o "
    "caminho exato do arquivo. No workspace Jarvis 3.0 o entrypoint é "
    "jarvis3/app.py (py -m jarvis3.app). IGNORE pastas legado jarvis2.0/ e "
    "Jarvis_base/ — NÃO use Mark-LVI-main/main.py como arquivo principal. "
    "Finalize imediatamente com FINISH assim que confirmar."
)


class AntigravityCodeBackend(CodeAgentBackend):
    """Primary code_agent backend powered by the google-antigravity Python SDK."""

    name: str = "antigravity"

    def __init__(
        self,
        *,
        agent_factory: Callable[..., Any] | None = None,
        system_instructions: str = "",
        stream_thoughts: bool = True,
        progress_stall_s: float | None = 30.0,
        check_auth_fn: Callable[[], Awaitable[HealthStatus] | HealthStatus] | None = None,
    ) -> None:
        self._agent_factory = agent_factory
        self._system_instructions = system_instructions
        self._stream_thoughts = stream_thoughts
        self._progress_stall_s = (
            float(progress_stall_s)
            if progress_stall_s is not None and float(progress_stall_s) > 0
            else None
        )
        self._check_auth_fn = check_auth_fn

    async def healthcheck(self) -> HealthStatus:
        """Report SDK and authentication readiness; triggers failover when unavailable."""
        started = time.monotonic()

        if self._check_auth_fn is not None:
            result = self._check_auth_fn()
            if inspect.isawaitable(result):
                result = await result
            if isinstance(result, HealthStatus):
                return result
            return HealthStatus(
                status="healthy" if result else "unavailable",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                reason="custom_auth_check" if result else "auth_error",
            )

        if self._agent_factory is not None:
            return HealthStatus(
                status="healthy",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                reason="injected_factory",
            )

        if not _is_sdk_installed():
            return HealthStatus(
                status="unavailable",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                reason="sdk_not_installed",
            )

        if not _has_default_auth():
            return HealthStatus(
                status="unavailable",
                latency_ms=round((time.monotonic() - started) * 1000.0, 2),
                reason="auth_error",
                details={"missing_env": "GEMINI_API_KEY"},
            )

        return HealthStatus(
            status="healthy",
            latency_ms=round((time.monotonic() - started) * 1000.0, 2),
            reason="sdk_ready",
        )

    def _build_config(self, spec: JobSpec, *, read_only: bool) -> Any:
        """Build LocalAgentConfig with strict read-only capability gating.

        SDK note (google-antigravity): ``enabled_tools`` is a **full allowlist**
        that replaces harness defaults. Defaults already exclude LIST_DIR,
        SEARCH_DIR, and FIND_FILE — those must be listed explicitly. But an
        allowlist that omits FINISH (present in defaults) prevents the agent
        from ending the turn and surfaces as AntigravityExecutionError.
        ``disabled_tools`` alone cannot re-enable discovery tools, and must not
        be combined with ``enabled_tools`` (mutually exclusive).
        """
        workspaces = [spec.workspace_path] if spec.workspace_path else None
        sys_inst = self._system_instructions or None
        if sys_inst is None and read_only and (spec.intent or "").strip().lower() == "ask":
            sys_inst = _DEFAULT_ASK_INSTRUCTIONS

        if _is_sdk_installed():
            sdk = _lazy_import_sdk()
            kwargs: dict[str, Any] = {}
            if sys_inst is not None:
                kwargs["system_instructions"] = sys_inst
            if workspaces is not None:
                kwargs["workspaces"] = workspaces
            if read_only:
                read_tools = [
                    tool
                    for attr in _READ_ONLY_TOOL_NAMES
                    if (tool := getattr(sdk.BuiltinTools, attr, None)) is not None
                ]
                kwargs["capabilities"] = sdk.CapabilitiesConfig(
                    enable_subagents=False,
                    enabled_tools=read_tools,
                )
            else:
                kwargs["capabilities"] = sdk.CapabilitiesConfig()
            return sdk.LocalAgentConfig(**kwargs)

        if read_only:
            capabilities = _FallbackCapabilitiesConfig(
                enabled=True,
                enable_subagents=False,
                enabled_tools=list(_READ_ONLY_TOOL_NAMES),
            )
        else:
            capabilities = _FallbackCapabilitiesConfig()
        return _FallbackLocalAgentConfig(
            system_instructions=sys_inst,
            capabilities=capabilities,
            workspaces=workspaces,
        )

    def _create_agent_cm(self, config: Any) -> Any:
        """Create the Agent async context manager via factory or lazy SDK import."""
        if self._agent_factory is not None:
            return self._agent_factory(config)
        sdk = _lazy_import_sdk()
        return sdk.Agent(config)

    async def _cancel_response(self, response: Any) -> None:
        """Best-effort cancellation on the underlying SDK response object."""
        cancel_fn = getattr(response, "cancel", None)
        if callable(cancel_fn):
            try:
                res = cancel_fn()
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass

    def _cancelled_result(
        self,
        spec: JobSpec,
        *,
        mode: str,
        read_only: bool,
    ) -> JobResult:
        return JobResult(
            job_id=spec.job_id,
            state=JobState.CANCELLED,
            outcome=failed(
                "Execução antigravity cancelada.",
                error_code="JOB_CANCELLED",
                recoverable=True,
            ),
            metrics={
                "backend_used": self.name,
                "mode": mode,
                "read_only": read_only,
            },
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
        """Execute a code_agent job with real-time streaming and cooperative cancellation."""
        if cancel_event.is_set():
            return self._cancelled_result(spec, mode=mode, read_only=read_only)

        emit(
            "job_progress",
            {
                "phase": f"{mode}_start",
                "message": f"[antigravity] Iniciando '{mode}' (read_only={read_only}).",
            },
        )

        config = self._build_config(spec, read_only=read_only)
        chunks: list[str] = []
        thoughts_count = 0
        tool_calls_count = 0
        last_progress_ts = time.monotonic()
        last_phase = f"{mode}_start"
        progress_event = asyncio.Event()
        response_holder: list[Any] = []

        def _mark_progress(phase: str, message: str) -> None:
            nonlocal last_progress_ts, last_phase
            last_progress_ts = time.monotonic()
            last_phase = phase
            progress_event.set()
            emit("job_progress", {"phase": phase, "message": message})

        async def _emit_classified(kind: str, payload: Any) -> None:
            nonlocal thoughts_count, tool_calls_count
            if kind == "thought":
                if not self._stream_thoughts:
                    return
                msg = _format_chunk(payload) if not isinstance(payload, str) else payload
                if msg:
                    thoughts_count += 1
                    _mark_progress(f"{mode}_thought", msg)
                return
            if kind == "tool_call":
                msg = _format_tool_call(payload)
                if msg:
                    tool_calls_count += 1
                    _mark_progress(f"{mode}_tool_call", msg)
                return
            text = _format_chunk(payload) if not isinstance(payload, str) else payload
            if text:
                chunks.append(text)
                _mark_progress(f"{mode}_stream", text)

        async def _consume_unified(response: Any) -> None:
            """Single-cursor drain of ChatResponse.chunks (real SDK).

            The SDK shares one upstream buffer across ``.chunks`` /
            ``.thoughts`` / ``.tool_calls`` / ``__aiter__``. Cancelling a
            sibling cursor mid-``__anext__`` finalizes the whole stream
            with CancelledError and surfaces as AntigravityExecutionError.
            One cursor avoids that race and still ends when the turn ends
            (no hang on open side-streams).
            """
            chunks_prop = getattr(response, "chunks", None)
            if chunks_prop is not None and hasattr(chunks_prop, "__aiter__"):
                async for raw in chunks_prop:
                    if cancel_event.is_set():
                        break
                    kind, payload = _classify_stream_chunk(raw)
                    await _emit_classified(kind, payload)
                return

            # Legacy / injected fakes without .chunks
            if hasattr(response, "__aiter__"):
                async for raw_chunk in response:
                    if cancel_event.is_set():
                        break
                    text = _format_chunk(raw_chunk)
                    if text:
                        chunks.append(text)
                        _mark_progress(f"{mode}_stream", text)
            elif isinstance(response, str):
                chunks.append(response)
                _mark_progress(f"{mode}_stream", response)
            else:
                text_fn = getattr(response, "text", None)
                if callable(text_fn):
                    res_text = text_fn()
                    if inspect.isawaitable(res_text):
                        res_text = await res_text
                    text = _format_chunk(res_text)
                    if text:
                        chunks.append(text)
                        _mark_progress(f"{mode}_stream", text)

            # Best-effort side channels only when no unified .chunks
            # (injected fakes). Do not gather forever — race cancel.
            async def _drain_side(stream: Any, *, kind: str) -> None:
                if stream is None:
                    return
                if hasattr(stream, "__aiter__"):
                    async for item in stream:
                        if cancel_event.is_set():
                            break
                        await _emit_classified(kind, item)
                elif isinstance(stream, (list, tuple)):
                    for item in stream:
                        if cancel_event.is_set():
                            break
                        await _emit_classified(kind, item)

            side_coros: list[Awaitable[None]] = []
            if self._stream_thoughts:
                side_coros.append(
                    _drain_side(getattr(response, "thoughts", None), kind="thought")
                )
            side_coros.append(
                _drain_side(getattr(response, "tool_calls", None), kind="tool_call")
            )
            if side_coros:
                # Bound side drains so a hanging fake stream cannot
                # block completion after tokens already finished.
                side_tasks = [asyncio.create_task(coro) for coro in side_coros]
                _done, pending = await asyncio.wait(side_tasks, timeout=0.05)
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)

        async def _execute_session() -> None:
            agent_cm = self._create_agent_cm(config)
            async with agent_cm as agent:
                if cancel_event.is_set():
                    return
                chat_fn = getattr(agent, "chat", None) or getattr(agent, "ask", None)
                if chat_fn is None:
                    raise AttributeError(
                        "Antigravity agent does not expose 'chat' or 'ask'."
                    )
                response = chat_fn(spec.prompt)
                if inspect.isawaitable(response) and not hasattr(response, "__aiter__"):
                    response = await response
                response_holder.append(response)
                await _consume_unified(response)

        stall_s = self._progress_stall_s
        stalled = False

        async def _stall_watchdog() -> None:
            nonlocal stalled
            if stall_s is None:
                return
            while True:
                remaining = stall_s - (time.monotonic() - last_progress_ts)
                if remaining <= 0:
                    stalled = True
                    return
                progress_event.clear()
                try:
                    await asyncio.wait_for(progress_event.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    if (time.monotonic() - last_progress_ts) >= stall_s:
                        stalled = True
                        return

        session_task = asyncio.create_task(_execute_session())
        cancel_task = asyncio.create_task(cancel_event.wait())
        watchdog_task = (
            asyncio.create_task(_stall_watchdog()) if stall_s is not None else None
        )
        wait_set: set[asyncio.Task[Any]] = {session_task, cancel_task}
        if watchdog_task is not None:
            wait_set.add(watchdog_task)

        try:
            done_tasks, _ = await asyncio.wait(
                wait_set,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if cancel_task in done_tasks or cancel_event.is_set():
                if watchdog_task is not None and not watchdog_task.done():
                    watchdog_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await watchdog_task
                if response_holder:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(
                            self._cancel_response(response_holder[0]),
                            timeout=0.5,
                        )
                if not session_task.done():
                    session_task.cancel()
                with contextlib.suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        asyncio.gather(session_task, return_exceptions=True),
                        timeout=1.0,
                    )
                if not cancel_task.done():
                    cancel_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await cancel_task
                return self._cancelled_result(spec, mode=mode, read_only=read_only)

            if watchdog_task is not None and watchdog_task in done_tasks and stalled:
                cancel_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cancel_task
                emit(
                    "job_progress",
                    {
                        "phase": f"{mode}_stall",
                        "message": (
                            f"[antigravity] Sem progresso há {stall_s:.0f}s "
                            f"(fase: {last_phase}, tools: {tool_calls_count})."
                        ),
                    },
                )
                if response_holder:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(
                            self._cancel_response(response_holder[0]),
                            timeout=0.5,
                        )
                if not session_task.done():
                    session_task.cancel()
                with contextlib.suppress(asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(
                        asyncio.gather(session_task, return_exceptions=True),
                        timeout=1.0,
                    )
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.TIMED_OUT,
                    outcome=failed(
                        (
                            f"Antigravity ficou sem progresso por {stall_s:.0f}s "
                            f"em '{mode}' (fase: {last_phase})."
                        ),
                        error_code="ANTIGRAVITY_STALL",
                        recoverable=True,
                        meta={
                            "stalled": True,
                            "stall_s": stall_s,
                            "last_phase": last_phase,
                            "thoughts_count": thoughts_count,
                            "tool_calls_count": tool_calls_count,
                        },
                    ),
                    metrics={
                        "backend_used": self.name,
                        "mode": mode,
                        "read_only": read_only,
                        "stalled": True,
                        "stall_s": stall_s,
                        "last_phase": last_phase,
                        "thoughts": thoughts_count,
                        "tool_calls": tool_calls_count,
                    },
                )

            # session_task completed normally or with an exception.
            cancel_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_task
            if watchdog_task is not None:
                watchdog_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watchdog_task

            await session_task

        except asyncio.CancelledError:
            for t in (cancel_task, watchdog_task, session_task):
                if t is not None and not t.done():
                    t.cancel()
            if response_holder:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        self._cancel_response(response_holder[0]),
                        timeout=0.3,
                    )
            await asyncio.gather(
                *[t for t in (cancel_task, watchdog_task, session_task) if t is not None],
                return_exceptions=True,
            )
            return self._cancelled_result(spec, mode=mode, read_only=read_only)
        except Exception as exc:
            err_name = type(exc).__name__
            err_detail = _format_exception_detail(exc)
            is_auth = "ValidationError" in err_name or "api key" in str(exc).lower()
            is_exec = "ExecutionError" in err_name
            if err_detail and err_detail != err_name:
                summary = f"Antigravity falhou em '{mode}': {err_name}: {err_detail}."
            else:
                summary = f"Antigravity falhou em '{mode}': {err_name}."
            return JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=failed(
                    summary,
                    error_code="ANTIGRAVITY_AUTH_ERROR" if is_auth else "ANTIGRAVITY_ERROR",
                    recoverable=True,
                    untrusted_payload=str(exc),
                    meta={
                        "exception_type": err_name,
                        "exception_message": str(exc),
                        "execution_error": is_exec,
                    },
                ),
                metrics={
                    "backend_used": self.name,
                    "mode": mode,
                    "read_only": read_only,
                },
            )

        raw_output = "".join(chunks)
        artifact = Artifact(
            kind="diff" if mode == "edit" else "plan",
            label=f"Saída {mode} ({self.name})",
            uri=f"memory://{self.name}/{spec.job_id}",
            metadata={
                "mode": mode,
                "read_only": read_only,
                "thoughts_count": thoughts_count,
                "tool_calls_count": tool_calls_count,
            },
        )
        return JobResult(
            job_id=spec.job_id,
            state=JobState.DONE,
            outcome=Outcome.done(
                f"Code agent ({self.name}) concluiu '{mode}'.",
                untrusted_payload=raw_output,
            ),
            artifacts=[artifact],
            metrics={
                "backend_used": self.name,
                "mode": mode,
                "read_only": read_only,
                "chunks": len(chunks),
                "thoughts": thoughts_count,
                "tool_calls": tool_calls_count,
            },
        )
