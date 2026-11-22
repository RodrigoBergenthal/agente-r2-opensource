"""Append-only JSONL Session Ledger store and deterministic state projection."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from jarvis3.ledger.models import (
    EventType,
    JobLedgerRecord,
    LedgerEvent,
    LedgerState,
)

CRITICAL_EVENTS: frozenset[str] = frozenset(
    {
        EventType.JOB_STARTED.value,
        EventType.JOB_DONE.value,
        EventType.JOB_FAILED.value,
        EventType.JOB_CANCELLED.value,
        EventType.DISCONNECT.value,
        EventType.RECONNECT.value,
        EventType.CONFIRM_REQUESTED.value,
        EventType.CONFIRM_RESOLVED.value,
    }
)

MAX_RETAINED_TURNS = 6


def project_events(events: list[LedgerEvent]) -> LedgerState:
    """Pure, deterministic state projection over an ordered list of LedgerEvents."""
    state = LedgerState()
    turns: list[dict[str, Any]] = []
    pending_confirms: dict[str, str] = {}
    user_waiting_reply = False
    pending_ask = False

    for ev in events:
        etype = ev.event_type
        payload = ev.payload

        if etype == EventType.USER_SAID.value:
            text = str(payload.get("text", "")).strip()
            if text:
                turns.append(
                    {
                        "role": "user",
                        "text": text,
                        "turn_id": str(payload.get("turn_id", "")),
                        "mode": str(payload.get("mode", "")),
                        "ts": ev.ts,
                    }
                )
            user_waiting_reply = True
            pending_ask = False

        elif etype == EventType.JARVIS_SPOKE.value:
            text = str(payload.get("text", "")).strip()
            if text:
                turns.append(
                    {
                        "role": "assistant",
                        "text": text,
                        "turn_id": str(payload.get("turn_id", "")),
                        "interrupted": bool(payload.get("interrupted", False)),
                        "ts": ev.ts,
                    }
                )
            user_waiting_reply = False
            announced_ids = payload.get("announced_job_ids")
            if isinstance(announced_ids, list):
                for jid in announced_ids:
                    jid_str = str(jid)
                    if jid_str in state.jobs:
                        state.jobs[jid_str].announced = True
                        state.jobs[jid_str].updated_at = ev.ts

        elif etype == EventType.JOB_STARTED.value:
            job_id = str(payload.get("job_id", "")).strip()
            if job_id:
                state.jobs[job_id] = JobLedgerRecord(
                    job_id=job_id,
                    adapter=str(payload.get("adapter", "")),
                    intent=str(payload.get("intent", "")),
                    status="running",
                    workspace_id=str(payload.get("workspace_id", "")),
                    phase=str(payload.get("phase", "")),
                    short_summary=str(payload.get("short_summary", "")),
                    announced=False,
                    updated_at=ev.ts,
                )

        elif etype == EventType.JOB_PROGRESS.value:
            job_id = str(payload.get("job_id", "")).strip()
            if job_id:
                rec = state.jobs.get(job_id)
                if rec is None:
                    rec = JobLedgerRecord(
                        job_id=job_id,
                        adapter=str(payload.get("adapter", "")),
                        intent=str(payload.get("intent", "")),
                        status="running",
                        workspace_id=str(payload.get("workspace_id", "")),
                    )
                    state.jobs[job_id] = rec
                if "phase" in payload:
                    rec.phase = str(payload.get("phase", ""))
                summary = payload.get("summary") or payload.get("short_summary")
                if summary is not None:
                    rec.short_summary = str(summary)
                rec.updated_at = ev.ts

        elif etype in (
            EventType.JOB_DONE.value,
            EventType.JOB_FAILED.value,
            EventType.JOB_CANCELLED.value,
        ):
            job_id = str(payload.get("job_id", "")).strip()
            status_map = {
                EventType.JOB_DONE.value: "done",
                EventType.JOB_FAILED.value: "failed",
                EventType.JOB_CANCELLED.value: "cancelled",
            }
            new_status = status_map[etype]
            if job_id:
                rec = state.jobs.get(job_id)
                if rec is None:
                    rec = JobLedgerRecord(
                        job_id=job_id,
                        adapter=str(payload.get("adapter", "")),
                        intent=str(payload.get("intent", "")),
                        status=new_status,
                        workspace_id=str(payload.get("workspace_id", "")),
                    )
                    state.jobs[job_id] = rec
                else:
                    rec.status = new_status
                if "short_summary" in payload or "summary" in payload:
                    rec.short_summary = str(
                        payload.get("short_summary") or payload.get("summary") or ""
                    )
                if "announced" in payload:
                    rec.announced = bool(payload["announced"])
                else:
                    rec.announced = False
                rec.updated_at = ev.ts
                pending_confirms.pop(job_id, None)

            if (
                etype == EventType.JOB_DONE.value
                and str(payload.get("outcome_status", "")).lower() == "ask"
            ):
                pending_ask = True

        elif etype == EventType.JOB_ANNOUNCED.value:
            job_id = str(payload.get("job_id", "")).strip()
            if job_id and job_id in state.jobs:
                state.jobs[job_id].announced = True
                state.jobs[job_id].updated_at = ev.ts
            job_ids = payload.get("job_ids")
            if isinstance(job_ids, list):
                for jid in job_ids:
                    jid_str = str(jid)
                    if jid_str in state.jobs:
                        state.jobs[jid_str].announced = True
                        state.jobs[jid_str].updated_at = ev.ts

        elif etype == EventType.CONFIRM_REQUESTED.value:
            job_id = str(payload.get("job_id", "")).strip()
            summary = str(
                payload.get("summary")
                or payload.get("short_summary")
                or payload.get("action")
                or ""
            ).strip()
            if job_id:
                pending_confirms[job_id] = summary
                if job_id in state.jobs:
                    state.jobs[job_id].status = "awaiting_confirm"
                    state.jobs[job_id].updated_at = ev.ts

        elif etype == EventType.CONFIRM_RESOLVED.value:
            job_id = str(payload.get("job_id", "")).strip()
            if job_id:
                pending_confirms.pop(job_id, None)
                if job_id in state.jobs and state.jobs[job_id].status == "awaiting_confirm":
                    approved = bool(payload.get("approved", False))
                    state.jobs[job_id].status = "running" if approved else "cancelled"
                    if not approved:
                        state.jobs[job_id].announced = True
                    state.jobs[job_id].updated_at = ev.ts

        elif etype == EventType.DISCONNECT.value:
            state.last_disconnect_reason = str(payload.get("reason", "unknown"))

        elif etype == EventType.RECONNECT.value:
            state.reconnect_count += 1

        elif etype == EventType.PROJECT_CHANGED.value:
            project = (
                payload.get("project")
                or payload.get("project_name")
                or payload.get("name")
                or payload.get("workspace_id")
                or ""
            )
            state.active_project = str(project).strip()

    state.turns = turns[-MAX_RETAINED_TURNS:]

    if pending_confirms:
        last_job_id, last_summary = next(reversed(pending_confirms.items()))
        state.pending_confirm_job_id = last_job_id
        state.pending_confirm_summary = last_summary

    has_unannounced_done_or_failed = any(
        job.status in ("done", "failed") and not job.announced
        for job in state.jobs.values()
    )
    state.awaiting_speak = user_waiting_reply or has_unannounced_done_or_failed
    state.awaiting_user = bool(pending_confirms) or pending_ask

    return state


class SessionLedger:
    """Thread-safe append-only JSONL Session Ledger with crash tolerance."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0
        if self.path.exists():
            self._ensure_trailing_newline()
            events = self._read_all_unlocked()
            if events:
                self._seq = max(ev.seq for ev in events)

    def _ensure_trailing_newline(self) -> None:
        """If a prior crash left a partial line without LF, terminate it append-only."""
        size = self.path.stat().st_size
        if size == 0:
            return
        with self.path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            last_byte = fh.read(1)
        if last_byte != b"\n":
            with self.path.open("ab") as fh:
                fh.write(b"\n")
                fh.flush()
                os.fsync(fh.fileno())

    def append(
        self,
        event_type: str | EventType,
        payload: dict[str, Any] | None = None,
        *,
        fsync: bool | None = None,
    ) -> LedgerEvent:
        """Append a single event line to the JSONL file in a thread-safe manner."""
        etype = (
            event_type.value
            if isinstance(event_type, EventType)
            else str(event_type)
        )
        should_fsync = (etype in CRITICAL_EVENTS) if fsync is None else bool(fsync)

        with self._lock:
            self._seq += 1
            event = LedgerEvent(
                seq=self._seq,
                event_type=etype,
                ts=time.time(),
                payload=dict(payload) if payload is not None else {},
            )
            line = json.dumps(event.to_dict(), ensure_ascii=False) + "\n"
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                if should_fsync:
                    os.fsync(fh.fileno())
            return event

    def mark_job_announced(self, job_id: str) -> LedgerEvent:
        """Append a durable job_announced event so terminal jobs are never re-nudged."""
        return self.append(
            EventType.JOB_ANNOUNCED,
            {"job_id": str(job_id)},
            fsync=True,
        )

    def read_all(self) -> list[LedgerEvent]:
        """Read all valid events from the ledger, tolerating truncated/corrupt tail lines."""
        with self._lock:
            return self._read_all_unlocked()

    def _read_all_unlocked(self) -> list[LedgerEvent]:
        if not self.path.exists():
            return []
        events: list[LedgerEvent] = []
        with self.path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                    events.append(LedgerEvent.from_dict(parsed))
                except (json.JSONDecodeError, ValueError, TypeError):
                    # Tolerate truncated or corrupted line left by an abrupt crash.
                    continue
        return events

    def project_state(self) -> LedgerState:
        """Project current session state deterministically from all persisted events."""
        return project_events(self.read_all())
