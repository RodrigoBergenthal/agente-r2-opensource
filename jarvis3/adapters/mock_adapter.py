"""Configurable mock adapter for deterministic JobRuntime and Registry testing."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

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
from jarvis3.orchestrator.outcome import done, failed


@dataclass
class _MockRun:
    spec: JobSpec
    handle: JobHandle
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)
    phase: str = "running"
    last_message: str = ""
    progress_pct: float = 0.0


class MockAdapter(BaseAdapter):
    """In-memory async adapter supporting duration, progress, cancel, errors, and untrusted output."""

    def __init__(
        self,
        *,
        name: str = "mock_adapter",
        backend: str = "mock",
        duration_s: float = 0.05,
        progress_steps: list[tuple[str, str, float]] | None = None,
        cooperative_cancel: bool = True,
        should_fail: bool = False,
        error_code: str = "MOCK_ERROR",
        error_message: str = "Erro simulado pelo MockAdapter.",
        untrusted_payload: str = "raw untrusted payload",
        voice_summary: str = "Mock job concluído.",
        health: HealthStatus | None = None,
        artifacts: list[Artifact] | None = None,
    ) -> None:
        self.name = name
        self.backend = backend
        self.duration_s = duration_s
        self.progress_steps = list(progress_steps or [])
        self.cooperative_cancel = cooperative_cancel
        self.should_fail = should_fail
        self.error_code = error_code
        self.error_message = error_message
        self.untrusted_payload = untrusted_payload
        self.voice_summary = voice_summary
        self.health = health or HealthStatus(status="healthy", latency_ms=1.0, reason="ok")
        self.artifacts = list(artifacts or [])

        self._runs: dict[str, _MockRun] = {}
        self.started_jobs: list[str] = []
        self.cancelled_jobs: list[str] = []
        self.active_count: int = 0
        self.max_concurrent_observed: int = 0
        self.execution_log: list[tuple[str, str, float]] = []

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend=self.backend,
            external_ref=f"mock-{spec.job_id}",
            state=JobState.RUNNING,
        )
        cancel_event = asyncio.Event()
        self.started_jobs.append(spec.job_id)

        async def _execute() -> JobResult:
            self.active_count += 1
            if self.active_count > self.max_concurrent_observed:
                self.max_concurrent_observed = self.active_count
            self.execution_log.append((spec.job_id, "start", time.monotonic()))
            run = self._runs[spec.job_id]
            try:
                steps = self.progress_steps or [("working", "Executando passo mock", 50.0)]
                step_delay = self.duration_s / max(len(steps), 1)
                for phase, msg, pct in steps:
                    run.phase = phase
                    run.last_message = msg
                    run.progress_pct = pct
                    emit(
                        "job_progress",
                        {"phase": phase, "message": msg, "progress_pct": pct},
                    )
                    if step_delay > 0:
                        if self.cooperative_cancel:
                            try:
                                await asyncio.wait_for(cancel_event.wait(), timeout=step_delay)
                                # Cooperative cancel triggered
                                return JobResult(
                                    job_id=spec.job_id,
                                    state=JobState.CANCELLED,
                                    outcome=failed(
                                        f"Mock job {spec.job_id} cancelado cooperativamente.",
                                        error_code="JOB_CANCELLED",
                                        recoverable=True,
                                    ),
                                    metrics={"backend_used": self.backend, "cooperative": True},
                                )
                            except asyncio.TimeoutError:
                                pass
                        else:
                            await asyncio.sleep(step_delay)

                if self.should_fail:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=failed(
                            self.error_message,
                            error_code=self.error_code,
                            recoverable=True,
                            untrusted_payload=self.untrusted_payload,
                        ),
                        metrics={"backend_used": self.backend},
                    )

                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=done(
                        self.voice_summary,
                        untrusted_payload=self.untrusted_payload,
                    ),
                    artifacts=list(self.artifacts),
                    metrics={"backend_used": self.backend},
                )
            finally:
                self.active_count -= 1
                self.execution_log.append((spec.job_id, "end", time.monotonic()))

        task = asyncio.create_task(_execute(), name=f"mock:{spec.job_id}")
        self._runs[spec.job_id] = _MockRun(
            spec=spec,
            handle=handle,
            task=task,
            cancel_event=cancel_event,
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
        run = self._runs[handle.job_id]
        state = JobState.DONE if run.task.done() and not run.task.cancelled() else JobState.RUNNING
        if run.task.cancelled():
            state = JobState.CANCELLED
        return JobSnapshot(
            job_id=handle.job_id,
            team=run.spec.team,
            adapter_name=self.name,
            backend=self.backend,
            state=state,
            phase=run.phase,
            elapsed_s=round(time.monotonic() - run.started_monotonic, 4),
            progress_pct=run.progress_pct,
            last_message=run.last_message,
            workspace_id=run.spec.workspace_id,
        )

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        self.cancelled_jobs.append(handle.job_id)
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)
        if self.cooperative_cancel:
            run.cancel_event.set()
            return CancelAck(
                job_id=handle.job_id,
                accepted=True,
                forced=False,
                reason=reason,
                message="Cancelamento cooperativo aceito.",
            )
        # Simulate a stuck adapter that ignores cooperative cancel
        return CancelAck(
            job_id=handle.job_id,
            accepted=False,
            forced=False,
            reason=reason,
            message="Adapter travado ignorou cancelamento cooperativo.",
        )

    async def result(self, handle: JobHandle) -> JobResult:
        run = self._runs[handle.job_id]
        return await run.task

    async def healthcheck(self) -> HealthStatus:
        return self.health
