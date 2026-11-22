"""Reserved Google Colab remote_notebook slot adapter for P0."""

from __future__ import annotations

from jarvis3.jobs.contracts import (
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
from jarvis3.orchestrator.outcome import Outcome

SLOT_RESERVED_MESSAGE = (
    "O slot do Google Colab está reservado no contrato, "
    "mas ainda não foi ativado nesta fase."
)


class ColabSlotAdapter(BaseAdapter):
    """P0 placeholder implementing BaseAdapter for remote_notebook jobs."""

    name = "colab"
    job_type = "remote_notebook"

    def __init__(self) -> None:
        self._results: dict[str, JobResult] = {}

    async def healthcheck(self) -> HealthStatus:
        return HealthStatus(
            status="unavailable",
            latency_ms=0.0,
            reason="slot_reserved_p0",
            details={"job_type": self.job_type, "enabled": False},
        )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        outcome = Outcome(
            status="failed",
            error_code="SLOT_RESERVED",
            recoverable=False,
            voice_summary=SLOT_RESERVED_MESSAGE,
        )
        res = JobResult(
            job_id=spec.job_id,
            state=JobState.FAILED,
            outcome=outcome,
            metrics={
                "backend_used": self.name,
                "job_type": self.job_type,
                "slot_reserved": True,
            },
        )
        self._results[spec.job_id] = res
        emit(
            "job_failed",
            {
                "error_code": "SLOT_RESERVED",
                "message": SLOT_RESERVED_MESSAGE,
                "recoverable": False,
            },
        )
        return JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend=self.name,
            external_ref=f"colab-reserved:{spec.job_id}",
            state=JobState.FAILED,
            outcome=outcome,
        )

    async def status(self, handle: JobHandle) -> JobSnapshot:
        return JobSnapshot(
            job_id=handle.job_id,
            team="remote_compute",
            adapter_name=self.name,
            backend=self.name,
            state=JobState.FAILED,
            phase="slot_reserved",
            last_message=SLOT_RESERVED_MESSAGE,
        )

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        return CancelAck(
            job_id=handle.job_id,
            accepted=False,
            forced=False,
            reason=reason,
            message=SLOT_RESERVED_MESSAGE,
        )

    async def result(self, handle: JobHandle) -> JobResult:
        existing = self._results.get(handle.job_id)
        if existing is not None:
            return existing
        outcome = Outcome(
            status="failed",
            error_code="SLOT_RESERVED",
            recoverable=False,
            voice_summary=SLOT_RESERVED_MESSAGE,
        )
        return JobResult(
            job_id=handle.job_id,
            state=JobState.FAILED,
            outcome=outcome,
            metrics={"backend_used": self.name, "job_type": self.job_type, "slot_reserved": True},
        )
