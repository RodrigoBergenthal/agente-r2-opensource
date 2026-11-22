"""Asynchronous Job Runtime with non-blocking start, locks, cancellation, and unique nudges."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.contracts import (
    BaseAdapter,
    CancelAck,
    JobHandle,
    JobResult,
    JobSnapshot,
    JobSpec,
    JobState,
)
from jarvis3.jobs.locks import LockManager
from jarvis3.jobs.registry import AdapterRegistry, AdapterUnavailableError
from jarvis3.orchestrator.outcome import (
    Outcome,
    failed,
    started,
    unwrap_untrusted,
    wrap_untrusted,
)

_UNTRUSTED_MARKER = "<<<UNTRUSTED"


@dataclass
class _JobRecord:
    spec: JobSpec
    adapter: BaseAdapter
    handle: JobHandle
    snapshot: JobSnapshot
    lock_keys: list[str]
    started_monotonic: float = field(default_factory=time.monotonic)
    last_progress_monotonic: float = field(default_factory=time.monotonic)
    finished_monotonic: float | None = None
    adapter_handle: JobHandle | None = None
    result: JobResult | None = None
    task: asyncio.Task[None] | None = None
    done_event: asyncio.Event = field(default_factory=asyncio.Event)
    announced: bool = False
    cancel_requested: bool = False
    cancel_reason: str = "user_voice"
    cancel_forced: bool = False


class JobRuntime:
    """Manages asynchronous job lifecycle without blocking the voice loop."""

    def __init__(
        self,
        registry: AdapterRegistry,
        *,
        event_bus: EventBus | None = None,
        ledger: Any | None = None,
        default_cancel_grace_s: float = 2.0,
    ) -> None:
        self._registry = registry
        self._event_bus = event_bus
        self._ledger = ledger
        self._default_cancel_grace_s = default_cancel_grace_s
        self._locks = LockManager()
        self._lock = threading.Lock()
        self._jobs: dict[str, _JobRecord] = {}
        self._order: list[str] = []
        self._pending_nudges: list[str] = []

    @property
    def locks(self) -> LockManager:
        return self._locks

    def _apply_team_defaults(self, spec: JobSpec) -> None:
        team_cfg = self._registry.get_team_config(spec.team)
        if not team_cfg:
            return

        # Mode-specific overrides (e.g. code_repo modes ask/plan/edit)
        modes = team_cfg.get("modes") or {}
        mode_cfg = modes.get(spec.intent) if isinstance(modes, dict) else None
        if isinstance(mode_cfg, dict):
            if "read_only" in mode_cfg and not spec.read_only:
                spec.read_only = bool(mode_cfg["read_only"])
            if not spec.workspace_lock and "workspace_lock" in mode_cfg:
                spec.workspace_lock = str(mode_cfg["workspace_lock"])
            if spec.timeout_s == 600.0 and "timeout_s" in mode_cfg:
                spec.timeout_s = float(mode_cfg["timeout_s"])

        if not spec.workspace_lock and "workspace_lock" in team_cfg:
            spec.workspace_lock = str(team_cfg["workspace_lock"])

        res_lock = team_cfg.get("resource_lock")
        if isinstance(res_lock, str) and res_lock and res_lock not in spec.resource_locks:
            spec.resource_locks.append(res_lock)

        if spec.timeout_s == 600.0 and "timeout_s" in team_cfg:
            spec.timeout_s = float(team_cfg["timeout_s"])

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._event_bus is not None:
            self._event_bus.publish(BaseEvent(event_type=event_type, payload=payload))

    def _ledger_append(self, event_type: str, payload: dict[str, Any]) -> None:
        if self._ledger is not None:
            self._ledger.append(event_type, payload)

    @staticmethod
    def _ensure_untrusted_wrapped(result: JobResult, source: str) -> JobResult:
        payload = result.outcome.untrusted_payload
        if payload and _UNTRUSTED_MARKER not in payload:
            result.outcome.untrusted_payload = wrap_untrusted(source, payload)
        return result

    def _enqueue_nudge(self, record: _JobRecord) -> None:
        with self._lock:
            if record.announced:
                return
            if record.spec.notify == "silent_until_asked":
                return
            if record.spec.job_id not in self._pending_nudges:
                self._pending_nudges.append(record.spec.job_id)

    async def start(self, spec: JobSpec) -> JobHandle:
        """Schedule a job asynchronously and return a JobHandle in < 200 ms."""
        self._apply_team_defaults(spec)

        try:
            adapter = await self._registry.resolve(spec.team)
        except AdapterUnavailableError as exc:
            # Allow reserved slots (e.g. colab slot_reserved_p0) to return their
            # structured Outcome(status="failed", error_code="SLOT_RESERVED") via start().
            if exc.primary_adapter is not None and any(
                "slot_reserved" in reason for reason in exc.reasons.values()
            ):
                adapter = exc.primary_adapter
            else:
                raise

        lock_keys = self._locks.keys_for_spec(spec)
        initial_state = (
            JobState.QUEUED
            if any(self._locks.is_locked(k) for k in lock_keys)
            else JobState.RUNNING
        )

        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=adapter.name,
            state=initial_state,
            outcome=started(f"Job {spec.job_id} iniciado em {spec.team}."),
        )
        snapshot = JobSnapshot(
            job_id=spec.job_id,
            team=spec.team,
            adapter_name=adapter.name,
            state=initial_state,
            phase="queued" if initial_state == JobState.QUEUED else "starting",
            elapsed_s=0.0,
            workspace_id=spec.workspace_id,
            announced=False,
        )
        record = _JobRecord(
            spec=spec,
            adapter=adapter,
            handle=handle,
            snapshot=snapshot,
            lock_keys=lock_keys,
        )
        with self._lock:
            self._jobs[spec.job_id] = record
            self._order.append(spec.job_id)

        start_payload = {
            "job_id": spec.job_id,
            "team": spec.team,
            "adapter": adapter.name,
            "intent": spec.intent,
            "workspace_id": spec.workspace_id,
            "state": initial_state.value,
        }
        self._publish("job_started", start_payload)
        self._ledger_append("job_started", start_payload)

        record.task = asyncio.create_task(self._run_job(record), name=f"job:{spec.job_id}")
        return handle

    async def _run_job(self, record: _JobRecord) -> None:
        spec = record.spec

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            enriched = {"job_id": spec.job_id, **payload}
            if event_type == "job_progress":
                with self._lock:
                    record.last_progress_monotonic = time.monotonic()
                    if payload.get("backend"):
                        backend_str = str(payload["backend"])
                        record.snapshot.backend = backend_str
                        record.handle.backend = backend_str
                    record.snapshot.phase = str(payload.get("phase", record.snapshot.phase))
                    record.snapshot.last_message = str(
                        payload.get("message", payload.get("summary", record.snapshot.last_message))
                    )
                    if "progress_pct" in payload and payload["progress_pct"] is not None:
                        record.snapshot.progress_pct = float(payload["progress_pct"])
                    phase_val = record.snapshot.phase
                    summary_val = record.snapshot.last_message
                self._ledger_append(
                    "job_progress",
                    {
                        "job_id": spec.job_id,
                        "phase": phase_val,
                        "summary": summary_val,
                    },
                )
            self._publish(event_type, enriched)

        try:
            async with self._locks.acquire(record.lock_keys):
                if record.cancel_requested:
                    self._finalize_cancelled(record, reason=record.cancel_reason, forced=False)
                    return

                with self._lock:
                    record.snapshot.state = JobState.RUNNING
                    record.handle.state = JobState.RUNNING
                    record.snapshot.phase = "running"

                adapter_handle = await record.adapter.start(spec, emit)
                with self._lock:
                    record.adapter_handle = adapter_handle
                    record.handle.backend = adapter_handle.backend
                    record.handle.external_ref = adapter_handle.external_ref
                    record.snapshot.backend = adapter_handle.backend
                    backend_name = record.handle.backend
                    phase_name = record.snapshot.phase
                    state_val = record.snapshot.state.value

                if backend_name:
                    self._publish(
                        "job_progress",
                        {
                            "job_id": spec.job_id,
                            "backend": backend_name,
                            "phase": phase_name,
                            "state": state_val,
                        },
                    )

                if adapter_handle.state == JobState.FAILED and adapter_handle.outcome is not None:
                    res = await record.adapter.result(adapter_handle)
                    self._finalize_terminal(record, res)
                    return

                # Do NOT use asyncio.wait_for here: cancelling adapter.result()
                # races with backends that swallow CancelledError and return
                # CANCELLED, which mislabels timeouts as user cancels.
                result_task = asyncio.create_task(
                    record.adapter.result(adapter_handle),
                    name=f"job-result:{spec.job_id}",
                )
                try:
                    done_set, _ = await asyncio.wait(
                        {result_task},
                        timeout=spec.timeout_s,
                    )
                    if result_task not in done_set:
                        with contextlib.suppress(Exception):
                            await record.adapter.cancel(
                                adapter_handle, reason="timeout"
                            )
                        grace_s = (
                            record.spec.cancel_grace_s
                            if record.spec.cancel_grace_s is not None
                            else self._default_cancel_grace_s
                        )
                        try:
                            await asyncio.wait_for(
                                asyncio.shield(result_task),
                                timeout=max(0.05, float(grace_s)),
                            )
                        except (asyncio.TimeoutError, Exception):
                            if not result_task.done():
                                result_task.cancel()
                                with contextlib.suppress(
                                    asyncio.CancelledError, Exception
                                ):
                                    await result_task
                        timeout_outcome = failed(
                            f"Job {spec.job_id} excedeu o tempo limite de {spec.timeout_s}s.",
                            error_code="JOB_TIMEOUT",
                            recoverable=True,
                        )
                        res = JobResult(
                            job_id=spec.job_id,
                            state=JobState.TIMED_OUT,
                            outcome=timeout_outcome,
                            metrics={
                                "duration_ms": int(
                                    (time.monotonic() - record.started_monotonic) * 1000
                                ),
                                "timed_out": True,
                            },
                        )
                        self._finalize_terminal(record, res)
                        return

                    res = result_task.result()
                except asyncio.CancelledError:
                    if not result_task.done():
                        result_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await result_task
                    raise

                if record.cancel_requested:
                    self._finalize_cancelled(record, reason=record.cancel_reason, forced=False)
                    return

                self._finalize_terminal(record, res)

        except asyncio.CancelledError:
            if record.result is None:
                self._finalize_cancelled(
                    record,
                    reason=record.cancel_reason,
                    forced=record.cancel_forced,
                )
            raise
        except Exception as exc:
            err_outcome = failed(
                f"Falha inesperada no job {spec.job_id}: {exc}",
                error_code="JOB_RUNTIME_ERROR",
                recoverable=False,
            )
            res = JobResult(
                job_id=spec.job_id,
                state=JobState.FAILED,
                outcome=err_outcome,
                metrics={
                    "duration_ms": int((time.monotonic() - record.started_monotonic) * 1000),
                },
            )
            self._finalize_terminal(record, res)

    def _finalize_terminal(self, record: _JobRecord, result: JobResult) -> None:
        with self._lock:
            if record.result is not None:
                return

            backend = record.handle.backend
            source = f"{record.spec.team}:{backend or record.adapter.name}"
            result = self._ensure_untrusted_wrapped(result, source)

            record.finished_monotonic = time.monotonic()
            duration_ms = int((record.finished_monotonic - record.started_monotonic) * 1000)
            result.metrics.setdefault("duration_ms", duration_ms)
            result.announced = record.announced

            record.result = result
            record.snapshot.state = result.state
            record.handle.state = result.state
            record.snapshot.elapsed_s = round(record.finished_monotonic - record.started_monotonic, 4)
            record.snapshot.last_message = result.outcome.voice_summary
            record.snapshot.announced = record.announced
            if result.state == JobState.DONE:
                record.snapshot.progress_pct = 100.0
                record.snapshot.phase = "done"
            elif result.state == JobState.TIMED_OUT:
                record.snapshot.phase = "timed_out"
            elif result.state == JobState.CANCELLED:
                record.snapshot.phase = "cancelled"
            else:
                record.snapshot.phase = "failed"
            announced = record.announced

        has_artifact = bool(result.artifacts)
        if result.state == JobState.DONE:
            payload = {
                "job_id": record.spec.job_id,
                "backend": backend,
                "has_artifact": has_artifact,
                "outcome_status": result.outcome.status,
                "short_summary": result.outcome.voice_summary,
                "announced": announced,
                "duration_ms": duration_ms,
            }
            self._publish("job_done", payload)
            self._ledger_append("job_done", payload)
            if result.artifacts:
                first_art = result.artifacts[0]
                markdown_body = (
                    unwrap_untrusted(result.outcome.untrusted_payload)
                    or result.outcome.voice_summary
                )
                self._publish(
                    "content_ready",
                    {
                        "job_id": record.spec.job_id,
                        "title": first_art.label,
                        "kind": first_art.kind,
                        "markdown_body": markdown_body,
                        "metadata": {
                            "job_id": record.spec.job_id,
                            "uri": first_art.uri,
                            "backend": backend,
                            **first_art.metadata,
                        },
                    },
                )
        elif result.state == JobState.CANCELLED:
            payload = {
                "job_id": record.spec.job_id,
                "by": "adapter",
                "forced": False,
                "outcome_status": result.outcome.status,
                "short_summary": result.outcome.voice_summary,
                "announced": announced,
            }
            self._publish("job_cancelled", payload)
            self._ledger_append("job_cancelled", payload)
        else:
            payload = {
                "job_id": record.spec.job_id,
                "backend": backend,
                "has_artifact": has_artifact,
                "error_code": result.outcome.error_code or ("JOB_TIMEOUT" if result.state == JobState.TIMED_OUT else "JOB_FAILED"),
                "message": result.outcome.voice_summary,
                "recoverable": result.outcome.recoverable,
                "outcome_status": result.outcome.status,
                "short_summary": result.outcome.voice_summary,
                "announced": announced,
            }
            self._publish("job_failed", payload)
            self._ledger_append("job_failed", payload)

        self._enqueue_nudge(record)
        record.done_event.set()

    def _finalize_cancelled(
        self,
        record: _JobRecord,
        *,
        reason: str,
        forced: bool,
    ) -> None:
        with self._lock:
            if record.result is not None:
                return

            record.finished_monotonic = time.monotonic()
            duration_ms = int((record.finished_monotonic - record.started_monotonic) * 1000)
            cancel_outcome = failed(
                f"Job {record.spec.job_id} cancelado ({reason}).",
                error_code="JOB_CANCELLED",
                recoverable=True,
            )
            result = JobResult(
                job_id=record.spec.job_id,
                state=JobState.CANCELLED,
                outcome=cancel_outcome,
                metrics={"duration_ms": duration_ms, "forced": forced, "reason": reason},
                announced=record.announced,
            )
            record.result = result
            record.snapshot.state = JobState.CANCELLED
            record.handle.state = JobState.CANCELLED
            record.snapshot.phase = "cancelled"
            record.snapshot.elapsed_s = round(record.finished_monotonic - record.started_monotonic, 4)
            record.snapshot.last_message = cancel_outcome.voice_summary
            record.snapshot.announced = record.announced
            announced = record.announced

        payload = {
            "job_id": record.spec.job_id,
            "by": reason,
            "forced": forced,
            "outcome_status": cancel_outcome.status,
            "short_summary": cancel_outcome.voice_summary,
            "announced": announced,
        }
        self._publish("job_cancelled", payload)
        self._ledger_append("job_cancelled", payload)

        self._enqueue_nudge(record)
        record.done_event.set()

    def status(self, job_id: str = "all") -> list[JobSnapshot]:
        """Instant synchronous in-memory status read (never blocks voice)."""
        now = time.monotonic()

        def _make_view(rec: _JobRecord) -> JobSnapshot:
            elapsed = (
                rec.finished_monotonic - rec.started_monotonic
                if rec.finished_monotonic is not None
                else now - rec.started_monotonic
            )
            progress_age = (
                0.0
                if rec.finished_monotonic is not None
                else max(0.0, now - rec.last_progress_monotonic)
            )
            return JobSnapshot(
                job_id=rec.snapshot.job_id,
                team=rec.snapshot.team,
                adapter_name=rec.snapshot.adapter_name,
                backend=rec.snapshot.backend,
                state=rec.snapshot.state,
                phase=rec.snapshot.phase,
                elapsed_s=round(elapsed, 4),
                progress_pct=rec.snapshot.progress_pct,
                last_message=rec.snapshot.last_message,
                workspace_id=rec.snapshot.workspace_id,
                announced=rec.announced,
                last_progress_age_s=round(progress_age, 2),
            )

        with self._lock:
            if job_id == "all":
                return [_make_view(self._jobs[jid]) for jid in self._order if jid in self._jobs]

            rec = self._jobs.get(job_id)
            return [_make_view(rec)] if rec is not None else []

    def _resolve_cancel_targets(self, target: str) -> list[_JobRecord]:
        with self._lock:
            if target == "all":
                return [
                    self._jobs[jid]
                    for jid in self._order
                    if jid in self._jobs and not self._jobs[jid].snapshot.state.is_terminal
                ]
            if target == "latest":
                for jid in reversed(self._order):
                    rec = self._jobs.get(jid)
                    if rec is not None and not rec.snapshot.state.is_terminal:
                        return [rec]
                return []
            rec = self._jobs.get(target)
            return [rec] if rec is not None else []

    async def cancel(
        self,
        target: str = "latest",
        reason: str = "user_voice",
    ) -> list[CancelAck]:
        """Cancel a job_id, 'latest', or 'all' (cooperative first, then forced after grace)."""
        targets = self._resolve_cancel_targets(target)
        acks: list[CancelAck] = []

        for record in targets:
            jid = record.spec.job_id
            if record.snapshot.state.is_terminal:
                acks.append(
                    CancelAck(
                        job_id=jid,
                        accepted=False,
                        forced=False,
                        reason=reason,
                        message="Job já finalizado.",
                    )
                )
                continue

            record.cancel_requested = True
            record.cancel_reason = reason
            grace_s = (
                record.spec.cancel_grace_s
                if record.spec.cancel_grace_s is not None
                else self._default_cancel_grace_s
            )

            forced = False
            if record.adapter_handle is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        record.adapter.cancel(record.adapter_handle, reason=reason),
                        timeout=max(grace_s, 0.05),
                    )
                try:
                    await asyncio.wait_for(record.done_event.wait(), timeout=grace_s)
                except asyncio.TimeoutError:
                    forced = True
                    record.cancel_forced = True
                    if record.task is not None and not record.task.done():
                        record.task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await record.task
                    self._finalize_cancelled(record, reason=reason, forced=True)
            else:
                # Still queued waiting on lock (adapter.start not called yet)
                record.cancel_forced = False
                if record.task is not None and not record.task.done():
                    record.task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await record.task
                self._finalize_cancelled(record, reason=reason, forced=False)

            acks.append(
                CancelAck(
                    job_id=jid,
                    accepted=True,
                    forced=forced,
                    reason=reason,
                    message="Cancelamento forçado após timeout de graça."
                    if forced
                    else "Job cancelado.",
                )
            )

        return acks

    async def result(self, job_id: str) -> JobResult | None:
        """Return the JobResult if the job has reached a terminal state, else None."""
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            return rec.result

    async def wait(self, job_id: str, timeout: float | None = None) -> JobResult:
        """Await completion of a job and return its JobResult."""
        with self._lock:
            rec = self._jobs.get(job_id)
        if rec is None:
            raise KeyError(f"Unknown job_id: '{job_id}'")
        await asyncio.wait_for(rec.done_event.wait(), timeout=timeout)
        with self._lock:
            assert rec.result is not None
            return rec.result

    def mark_announced(self, job_id: str) -> bool:
        """Idempotently mark a job as announced, discarding any pending nudge."""
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return False
            if rec.announced:
                return False

            rec.announced = True
            rec.snapshot.announced = True
            if rec.result is not None:
                rec.result.announced = True
            if job_id in self._pending_nudges:
                self._pending_nudges.remove(job_id)

        if self._ledger is not None and hasattr(self._ledger, "mark_job_announced"):
            self._ledger.mark_job_announced(job_id)
        return True

    def peek_pending_nudges(self) -> list[JobResult]:
        """Return pending terminal job nudges without marking them announced."""
        with self._lock:
            nudges: list[JobResult] = []
            for jid in self._pending_nudges:
                rec = self._jobs.get(jid)
                if rec is None or rec.announced or rec.result is None:
                    continue
                nudges.append(rec.result)
            return nudges

    def consume_pending_nudges(self) -> list[JobResult]:
        """Drain and mark announced all pending terminal job nudges (at most once per job)."""
        with self._lock:
            pending = list(self._pending_nudges)
            self._pending_nudges.clear()
        nudges: list[JobResult] = []
        for jid in pending:
            with self._lock:
                rec = self._jobs.get(jid)
                if rec is None or rec.announced or rec.result is None:
                    continue
                res = rec.result
            if self.mark_announced(jid):
                nudges.append(res)
        return nudges
