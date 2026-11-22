"""Core contracts for the Jarvis 3.0 Job Runtime and Adapters."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable

from jarvis3.orchestrator.outcome import Outcome


def _default_job_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"job_{stamp}_{uuid.uuid4().hex[:6]}"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class JobState(str, Enum):
    """Lifecycle states of a managed job."""

    QUEUED = "queued"
    AWAITING_CONFIRM = "awaiting_confirm"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"

    @property
    def is_terminal(self) -> bool:
        return self in {
            JobState.DONE,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMED_OUT,
        }


EventEmitter = Callable[[str, dict[str, Any]], None]


@dataclass
class JobSpec:
    """Specification passed to JobRuntime.start() and BaseAdapter.start()."""

    team: str
    intent: str
    prompt: str
    job_id: str = field(default_factory=_default_job_id)
    workspace_id: str = ""
    workspace_path: str = ""
    read_only: bool = False
    workspace_lock: str = ""  # "", "none", "exclusive"
    resource_locks: list[str] = field(default_factory=list)
    risk_level: int = 0
    notify: str = "voice+hud"  # "hud_only" | "voice+hud" | "silent_until_asked"
    timeout_s: float = 600.0
    cancel_grace_s: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class JobHandle:
    """Immediate non-blocking handle returned by start()."""

    job_id: str
    adapter_name: str
    backend: str = ""
    external_ref: str = ""
    state: JobState = JobState.QUEUED
    started_at: str = field(default_factory=_utc_now_iso)
    outcome: Outcome | None = None


@dataclass
class JobSnapshot:
    """Point-in-time in-memory view of a job for status queries and HUD."""

    job_id: str
    team: str
    adapter_name: str
    backend: str = ""
    state: JobState = JobState.QUEUED
    phase: str = ""
    elapsed_s: float = 0.0
    progress_pct: float | None = None
    last_message: str = ""
    workspace_id: str = ""
    announced: bool = False
    last_progress_age_s: float | None = None


@dataclass
class Artifact:
    """Structured artifact produced by a job (diff, plan, url, file, log)."""

    kind: str
    label: str
    uri: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class JobResult:
    """Final structured result of a terminal job."""

    job_id: str
    state: JobState
    outcome: Outcome
    artifacts: list[Artifact] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    announced: bool = False


@dataclass
class CancelAck:
    """Acknowledgement returned by cancel()."""

    job_id: str
    accepted: bool
    forced: bool = False
    reason: str = ""
    message: str = ""


@dataclass
class HealthStatus:
    """Readiness status returned by adapter/backend healthcheck()."""

    status: str  # "healthy" | "degraded" | "unavailable"
    latency_ms: float = 0.0
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def is_healthy(self) -> bool:
        return self.status == "healthy"

    @property
    def is_available(self) -> bool:
        return self.status in {"healthy", "degraded"}


class BaseAdapter(ABC):
    """Unified execution contract for local tools, teams, code_agent, and colab."""

    name: str = "base"

    @abstractmethod
    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        """Start job execution asynchronously and return a handle promptly."""

    @abstractmethod
    async def status(self, handle: JobHandle) -> JobSnapshot:
        """Return lightweight current status of the job."""

    @abstractmethod
    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        """Request cooperative cancellation of the job."""

    @abstractmethod
    async def result(self, handle: JobHandle) -> JobResult:
        """Await/return the final structured result of the job."""

    @abstractmethod
    async def healthcheck(self) -> HealthStatus:
        """Report readiness of this adapter for registry routing and failover."""
