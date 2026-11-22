"""Data models for the Jarvis 3.0 append-only Session Ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class EventType(str, Enum):
    """Supported append-only ledger event types."""

    USER_SAID = "user_said"
    JARVIS_SPOKE = "jarvis_spoke"
    JOB_STARTED = "job_started"
    JOB_PROGRESS = "job_progress"
    JOB_DONE = "job_done"
    JOB_FAILED = "job_failed"
    JOB_CANCELLED = "job_cancelled"
    JOB_ANNOUNCED = "job_announced"
    CONFIRM_REQUESTED = "confirm_requested"
    CONFIRM_RESOLVED = "confirm_resolved"
    DISCONNECT = "disconnect"
    RECONNECT = "reconnect"
    PROJECT_CHANGED = "project_changed"


RUNNING_JOB_STATUSES = frozenset({"running", "started", "queued", "awaiting_confirm"})
TERMINAL_JOB_STATUSES = frozenset({"done", "failed", "cancelled", "timed_out"})


@dataclass
class LedgerEvent:
    """Single immutable event line persisted in the Session Ledger JSONL."""

    seq: int
    event_type: str
    ts: float
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "event_type": self.event_type,
            "ts": self.ts,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LedgerEvent:
        if not isinstance(data, dict):
            raise ValueError("LedgerEvent data must be a dict")
        if "seq" not in data or "event_type" not in data or "ts" not in data:
            raise ValueError("LedgerEvent missing required fields")
        payload = data.get("payload", {})
        if not isinstance(payload, dict):
            raise ValueError("LedgerEvent payload must be a dict")
        return cls(
            seq=int(data["seq"]),
            event_type=str(data["event_type"]),
            ts=float(data["ts"]),
            payload=dict(payload),
        )


@dataclass
class JobLedgerRecord:
    """Projected state of a single job reconstructed from the ledger."""

    job_id: str
    adapter: str
    intent: str
    status: str
    workspace_id: str = ""
    phase: str = ""
    short_summary: str = ""
    announced: bool = False
    updated_at: float = 0.0


@dataclass
class LedgerState:
    """Deterministic state projection derived from all ledger events."""

    active_project: str = ""
    turns: list[dict[str, Any]] = field(default_factory=list)
    jobs: dict[str, JobLedgerRecord] = field(default_factory=dict)
    awaiting_speak: bool = False
    awaiting_user: bool = False
    pending_confirm_job_id: str = ""
    pending_confirm_summary: str = ""
    last_disconnect_reason: str = ""
    reconnect_count: int = 0

    def running_jobs(self) -> list[JobLedgerRecord]:
        """Return all jobs currently in a non-terminal active state."""
        return [
            job
            for job in self.jobs.values()
            if job.status.lower() in RUNNING_JOB_STATUSES
        ]

    def unannounced_terminal_jobs(self) -> list[JobLedgerRecord]:
        """Return all terminal jobs that have not yet been announced."""
        return [
            job
            for job in self.jobs.values()
            if job.status.lower() in TERMINAL_JOB_STATUSES and not job.announced
        ]
