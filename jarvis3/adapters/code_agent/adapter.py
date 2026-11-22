"""Code Agent adapter with Google-first (antigravity) primary and cursor fallback."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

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
from jarvis3.orchestrator.outcome import ask, done, failed, wrap_untrusted

if TYPE_CHECKING:
    from jarvis3.memory.projects import ProjectContextManager
    from jarvis3.orchestrator.confirm_policy import ConfirmPolicy

CODE_AGENT_MODES: dict[str, dict[str, Any]] = {
    "ask": {"read_only": True, "workspace_lock": "none", "risk_level": 0},
    "plan": {"read_only": True, "workspace_lock": "none", "risk_level": 0},
    "edit": {"read_only": False, "workspace_lock": "exclusive", "risk_level": 1},
}


class CodeAgentBackend(ABC):
    """Pluggable backend interface behind CodeAgentAdapter (antigravity / cursor / mock)."""

    name: str = "backend"

    @abstractmethod
    async def healthcheck(self) -> HealthStatus:
        """Return backend readiness."""

    @abstractmethod
    async def execute(
        self,
        spec: JobSpec,
        *,
        mode: str,
        read_only: bool,
        emit: EventEmitter,
        cancel_event: asyncio.Event,
    ) -> JobResult:
        """Execute a code_agent request in the selected mode."""


class StubCodeAgentBackend(CodeAgentBackend):
    """Clean P0.1 stub backend (no real SDK/CLI calls) for antigravity or cursor."""

    def __init__(
        self,
        name: str,
        *,
        healthy: bool = True,
        unhealthy_reason: str = "backend_unavailable",
        duration_s: float = 0.01,
    ) -> None:
        self.name = name
        self.healthy = healthy
        self.unhealthy_reason = unhealthy_reason
        self.duration_s = duration_s
        self.calls: list[dict[str, Any]] = []

    async def healthcheck(self) -> HealthStatus:
        if self.healthy:
            return HealthStatus(status="healthy", latency_ms=1.0, reason="stub_ready")
        return HealthStatus(status="unavailable", latency_ms=1.0, reason=self.unhealthy_reason)

    async def execute(
        self,
        spec: JobSpec,
        *,
        mode: str,
        read_only: bool,
        emit: EventEmitter,
        cancel_event: asyncio.Event,
    ) -> JobResult:
        self.calls.append(
            {
                "job_id": spec.job_id,
                "mode": mode,
                "read_only": read_only,
                "workspace_id": spec.workspace_id,
                "prompt": spec.prompt,
            }
        )
        emit(
            "job_progress",
            {
                "phase": f"{mode}_analysis",
                "message": f"[{self.name}] Executando modo '{mode}' (read_only={read_only}).",
                "progress_pct": 50.0,
            },
        )
        if self.duration_s > 0:
            try:
                await asyncio.wait_for(cancel_event.wait(), timeout=self.duration_s)
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=failed(
                        f"Execução {self.name} cancelada.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                    ),
                    metrics={"backend_used": self.name, "mode": mode, "read_only": read_only},
                )
            except asyncio.TimeoutError:
                pass

        raw_output = f"[{self.name}:{mode}] workspace={spec.workspace_id or 'default'} prompt={spec.prompt}"
        artifact = Artifact(
            kind="diff" if mode == "edit" else "plan",
            label=f"Saída {mode} ({self.name})",
            uri=f"memory://{self.name}/{spec.job_id}",
        )
        return JobResult(
            job_id=spec.job_id,
            state=JobState.DONE,
            outcome=done(
                f"Code agent ({self.name}) concluiu '{mode}'.",
                untrusted_payload=raw_output,
            ),
            artifacts=[artifact],
            metrics={"backend_used": self.name, "mode": mode, "read_only": read_only},
        )


@dataclass
class _CodeRun:
    spec: JobSpec
    handle: JobHandle
    backend_name: str
    mode: str
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)


class CodeAgentAdapter(BaseAdapter):
    """Unified code_agent adapter supporting ask/plan/edit and antigravity -> cursor failover."""

    name = "code_agent"

    def __init__(
        self,
        *,
        backends: dict[str, CodeAgentBackend] | None = None,
        primary_backend: str = "antigravity",
        fallback_backend: str = "cursor",
        project_manager: ProjectContextManager | None = None,
        confirm_policy: ConfirmPolicy | None = None,
    ) -> None:
        self.primary_backend = primary_backend
        self.fallback_backend = fallback_backend
        self.project_manager = project_manager
        self.confirm_policy = confirm_policy
        self._backends: dict[str, CodeAgentBackend] = (
            dict(backends)
            if backends is not None
            else {
                "antigravity": StubCodeAgentBackend("antigravity", healthy=True),
                "cursor": StubCodeAgentBackend("cursor", healthy=True),
            }
        )
        self._runs: dict[str, _CodeRun] = {}
        self._immediate_results: dict[str, tuple[JobSpec, JobResult]] = {}

    @classmethod
    def from_config(
        cls,
        team_cfg: dict[str, Any] | None = None,
        *,
        project_manager: ProjectContextManager | None = None,
        confirm_policy: ConfirmPolicy | None = None,
        use_real_backends: bool = True,
    ) -> CodeAgentAdapter:
        """Build a CodeAgentAdapter from teams.yaml ``code_repo`` configuration."""
        cfg = team_cfg or {}
        primary = str(cfg.get("primary_backend") or cfg.get("primary") or "antigravity")
        fallback = str(cfg.get("fallback_backend") or cfg.get("fallback") or "cursor")
        backends_cfg = cfg.get("backends") or {}
        if not isinstance(backends_cfg, dict):
            backends_cfg = {}

        if use_real_backends:
            from jarvis3.adapters.code_agent.backend_antigravity import AntigravityCodeBackend
            from jarvis3.adapters.code_agent.backend_cursor import CursorCodeBackend

            ag_cfg = backends_cfg.get("antigravity") or {}
            cur_cfg = backends_cfg.get("cursor") or {}

            ag_stall_raw = ag_cfg.get("progress_stall_s", 30.0)
            ag_stall_s = float(ag_stall_raw) if ag_stall_raw is not None else None
            backends: dict[str, CodeAgentBackend] = {
                "antigravity": AntigravityCodeBackend(
                    system_instructions=str(ag_cfg.get("system_instructions") or ""),
                    stream_thoughts=bool(ag_cfg.get("stream_thoughts", True)),
                    progress_stall_s=ag_stall_s,
                ),
                "cursor": CursorCodeBackend(
                    script_path=cur_cfg.get("script_path") or None,
                    ask_model=cur_cfg.get("ask_model") or None,
                ),
            }
        else:
            backends = {
                "antigravity": StubCodeAgentBackend("antigravity", healthy=True),
                "cursor": StubCodeAgentBackend("cursor", healthy=True),
            }

        return cls(
            backends=backends,
            primary_backend=primary,
            fallback_backend=fallback,
            project_manager=project_manager,
            confirm_policy=confirm_policy,
        )

    @staticmethod
    def mode_config(mode: str) -> dict[str, Any]:
        normalized = (mode or "ask").strip().lower()
        if normalized not in CODE_AGENT_MODES:
            raise ValueError(
                f"Modo code_agent inválido: '{mode}'. Use: {', '.join(CODE_AGENT_MODES)}."
            )
        return dict(CODE_AGENT_MODES[normalized])

    async def select_backend(self) -> tuple[CodeAgentBackend, bool]:
        """Select primary backend if available, else failover to fallback backend."""
        order: list[str] = []
        for candidate in (self.primary_backend, self.fallback_backend):
            if candidate and candidate not in order:
                order.append(candidate)

        reasons: list[str] = []
        for idx, name in enumerate(order):
            backend = self._backends.get(name)
            if backend is None:
                reasons.append(f"{name}=not_registered")
                continue
            health = await backend.healthcheck()
            if health.is_available:
                return backend, idx > 0
            reasons.append(f"{name}={health.reason or health.status}")

        raise RuntimeError(f"Nenhum backend code_agent disponível ({', '.join(reasons)}).")

    async def healthcheck(self) -> HealthStatus:
        primary = self._backends.get(self.primary_backend)
        if primary is not None:
            p_health = await primary.healthcheck()
            if p_health.is_available:
                return HealthStatus(
                    status="healthy",
                    latency_ms=p_health.latency_ms,
                    reason=f"primary:{self.primary_backend}",
                    details={"active_backend": self.primary_backend},
                )

        fallback = self._backends.get(self.fallback_backend)
        if fallback is not None:
            f_health = await fallback.healthcheck()
            if f_health.is_available:
                return HealthStatus(
                    status="degraded",
                    latency_ms=f_health.latency_ms,
                    reason=f"fallback:{self.fallback_backend}",
                    details={"active_backend": self.fallback_backend, "fallback_triggered": True},
                )

        return HealthStatus(
            status="unavailable",
            reason="all_code_agent_backends_unavailable",
        )

    def _immediate_handle(
        self,
        spec: JobSpec,
        *,
        result_state: JobState,
        outcome: Any,
        metrics: dict[str, Any],
    ) -> JobHandle:
        res = JobResult(
            job_id=spec.job_id,
            state=result_state,
            outcome=outcome,
            metrics=metrics,
        )
        self._immediate_results[spec.job_id] = (spec, res)
        return JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            state=JobState.FAILED,
            outcome=outcome,
        )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        mode = (spec.intent or "ask").strip().lower()
        cfg = self.mode_config(mode)
        read_only = bool(cfg["read_only"])
        spec.read_only = read_only
        if not spec.workspace_lock:
            spec.workspace_lock = str(cfg["workspace_lock"])

        base_metrics = {
            "mode": mode,
            "read_only": read_only,
            "workspace_lock": cfg["workspace_lock"],
        }

        # 1. Workspace resolution via ProjectContextManager (zero silent active_fallback)
        if self.project_manager is not None:
            meta_ws = str(spec.metadata.get("workspace") or "").strip()
            has_resolved_path = bool(spec.workspace_path) and Path(spec.workspace_path).is_dir()
            if meta_ws or not has_resolved_path:
                raw = meta_ws or spec.workspace_path or spec.workspace_id or ""
                resolved = self.project_manager.resolve(raw)
                if resolved.candidates:
                    choices = " | ".join(str(p) for p in resolved.candidates)
                    outcome = ask(
                        f"Encontrei {len(resolved.candidates)} projetos parecidos. Qual deles você quer usar?",
                        untrusted_payload=wrap_untrusted("projects", choices),
                        meta={
                            "candidates": [str(p) for p in resolved.candidates],
                            "error": resolved.error,
                        },
                    )
                    return self._immediate_handle(
                        spec,
                        result_state=JobState.DONE,
                        outcome=outcome,
                        metrics=base_metrics,
                    )
                if resolved.path is None:
                    outcome = failed(
                        resolved.error or "Projeto não encontrado.",
                        error_code="PROJECT_NOT_FOUND",
                        recoverable=True,
                        meta={"query": raw, "error": resolved.error},
                    )
                    return self._immediate_handle(
                        spec,
                        result_state=JobState.FAILED,
                        outcome=outcome,
                        metrics=base_metrics,
                    )
                spec.workspace_path = str(resolved.path)
                spec.workspace_id = spec.workspace_id or resolved.path.name

        # 2. Level 1 confirmation gate on mutating edit mode
        if (
            self.confirm_policy is not None
            and mode == "edit"
            and not spec.metadata.get("confirmed")
        ):
            ws_label = (
                spec.workspace_id
                or (Path(spec.workspace_path).name if spec.workspace_path else "projeto atual")
            )
            outcome = self.confirm_policy.request_voice_confirm(
                job_id=spec.job_id,
                summary=f"editar o código em {ws_label}: {spec.prompt[:120]}",
            )
            return self._immediate_handle(
                spec,
                result_state=JobState.DONE,
                outcome=outcome,
                metrics={**base_metrics, "confirmation_required": True},
            )

        backend, fallback_triggered = await self.select_backend()

        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend=backend.name,
            external_ref=f"{backend.name}:{spec.job_id}",
            state=JobState.RUNNING,
        )
        cancel_event = asyncio.Event()

        async def _run() -> JobResult:
            res = await backend.execute(
                spec,
                mode=mode,
                read_only=read_only,
                emit=emit,
                cancel_event=cancel_event,
            )
            res.metrics.setdefault("backend_used", backend.name)
            res.metrics["fallback_triggered"] = fallback_triggered
            res.metrics["mode"] = mode
            res.metrics["read_only"] = read_only
            res.metrics["workspace_lock"] = cfg["workspace_lock"]

            # Healthcheck failover covers auth/sdk-missing. Runtime ExecutionError
            # (e.g. AntigravityExecutionError mid-ask) must also fail over for
            # ask/plan so Golden Path is not blocked by a recoverable primary fault.
            if (
                not fallback_triggered
                and not cancel_event.is_set()
                and self._should_runtime_failover(res, mode=mode, backend_name=backend.name)
            ):
                fb = self._backends.get(self.fallback_backend)
                if fb is not None and fb.name != backend.name:
                    fb_health = await fb.healthcheck()
                    if fb_health.is_available:
                        primary_err = res.outcome.error_code or "ANTIGRAVITY_ERROR"
                        primary_summary = res.outcome.voice_summary
                        handle.backend = fb.name
                        handle.external_ref = f"{fb.name}:{spec.job_id}"
                        run = self._runs.get(spec.job_id)
                        if run is not None:
                            run.backend_name = fb.name
                        emit(
                            "job_progress",
                            {
                                "phase": f"{mode}_failover",
                                "backend": fb.name,
                                "message": (
                                    f"[{backend.name}] falhou ({primary_err}); "
                                    f"failover para {fb.name}."
                                ),
                            },
                        )
                        res2 = await fb.execute(
                            spec,
                            mode=mode,
                            read_only=read_only,
                            emit=emit,
                            cancel_event=cancel_event,
                        )
                        res2.metrics.setdefault("backend_used", fb.name)
                        res2.metrics["fallback_triggered"] = True
                        res2.metrics["failover_reason"] = primary_err
                        res2.metrics["primary_backend"] = backend.name
                        res2.metrics["primary_error_summary"] = primary_summary
                        res2.metrics["mode"] = mode
                        res2.metrics["read_only"] = read_only
                        res2.metrics["workspace_lock"] = cfg["workspace_lock"]
                        return res2
            return res

        task = asyncio.create_task(_run(), name=f"code_agent:{spec.job_id}")
        self._runs[spec.job_id] = _CodeRun(
            spec=spec,
            handle=handle,
            backend_name=backend.name,
            mode=mode,
            task=task,
            cancel_event=cancel_event,
        )
        return handle

    def _should_runtime_failover(
        self,
        result: JobResult,
        *,
        mode: str,
        backend_name: str,
    ) -> bool:
        """Return True when a failed primary ask/plan/edit should retry on cursor."""
        if backend_name != self.primary_backend:
            return False
        if mode not in {"ask", "plan", "edit"}:
            return False
        if result.state not in {JobState.FAILED, JobState.TIMED_OUT}:
            return False
        outcome = result.outcome
        if outcome is None:
            return False
        if not outcome.recoverable and result.state != JobState.TIMED_OUT:
            return False
        code = str(outcome.error_code or "").upper()
        if code == "ANTIGRAVITY_STALL":
            if mode in {"ask", "plan"}:
                return True
            meta = getattr(outcome, "meta", None) or {}
            return int(meta.get("tool_calls_count", 0)) == 0
        if code in {
            "ANTIGRAVITY_ERROR",
            "ANTIGRAVITY_AUTH_ERROR",
            "AUTH_REQUIRED",
            "JOB_TIMEOUT",
        }:
            return True
        meta = getattr(outcome, "meta", None) or {}
        if meta.get("execution_error"):
            return True
        exc_type = str(meta.get("exception_type") or "")
        return "ExecutionError" in exc_type

    async def status(self, handle: JobHandle) -> JobSnapshot:
        immediate = self._immediate_results.get(handle.job_id)
        if immediate is not None:
            spec, res = immediate
            return JobSnapshot(
                job_id=handle.job_id,
                team=spec.team,
                adapter_name=self.name,
                backend="",
                state=res.state,
                phase=str(res.metrics.get("mode", spec.intent)),
                elapsed_s=0.0,
                last_message=res.outcome.voice_summary,
                workspace_id=spec.workspace_id,
            )

        run = self._runs[handle.job_id]
        state = JobState.DONE if run.task.done() and not run.task.cancelled() else JobState.RUNNING
        if run.task.cancelled():
            state = JobState.CANCELLED
        return JobSnapshot(
            job_id=handle.job_id,
            team=run.spec.team,
            adapter_name=self.name,
            backend=run.backend_name,
            state=state,
            phase=run.mode,
            elapsed_s=round(time.monotonic() - run.started_monotonic, 4),
            workspace_id=run.spec.workspace_id,
        )

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        if handle.job_id in self._immediate_results:
            return CancelAck(
                job_id=handle.job_id,
                accepted=False,
                reason=reason,
                message="Job já finalizado.",
            )
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)
        run.cancel_event.set()
        forced = False
        if not run.task.done():
            grace = run.spec.cancel_grace_s if run.spec.cancel_grace_s is not None else 0.5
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
            message=f"Cancelamento solicitado ao backend {run.backend_name}.",
        )

    async def result(self, handle: JobHandle) -> JobResult:
        immediate = self._immediate_results.get(handle.job_id)
        if immediate is not None:
            return immediate[1]
        run = self._runs[handle.job_id]
        try:
            return await run.task
        except asyncio.CancelledError:
            run.cancel_event.set()
            if not run.task.done():
                run.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run.task
            raise
