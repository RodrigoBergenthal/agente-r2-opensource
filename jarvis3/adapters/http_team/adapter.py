"""Generic HTTP REST BaseAdapter for external Jarvis 3.0 teams (P1.3).

Supports parameterized external teams (e.g. ``hermes_squad``,
``openbot_builder``, ``docs_bot``) communicating over the standard REST job
contract declared in ``jarvis3/config/endpoints.yaml``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import Any

from jarvis3.adapters.http_team.client import (
    DEFAULT_BASE_URL,
    DEFAULT_ROUTES,
    HttpTeamClient,
    HttpTeamClientError,
    HttpTeamUnavailableError,
    HttpTransport,
    resolve_env_template,
)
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
from jarvis3.orchestrator.outcome import Outcome, wrap_untrusted

_TERMINAL_REMOTE_STATES = frozenset({"done", "failed", "cancelled"})
_UNTRUSTED_PREFIX = "<<<UNTRUSTED"


def _ensure_wrapped(source: str, payload: str) -> str:
    text = (payload or "").strip()
    if not text:
        return ""
    if text.lstrip().startswith(_UNTRUSTED_PREFIX):
        return text
    return wrap_untrusted(source, text)


def _parse_artifacts(raw_artifacts: Any, *, default_source: str, job_id: str) -> list[Artifact]:
    artifacts: list[Artifact] = []
    if not isinstance(raw_artifacts, list):
        return artifacts
    for idx, item in enumerate(raw_artifacts):
        if isinstance(item, Artifact):
            artifacts.append(item)
        elif isinstance(item, dict):
            kind = str(item.get("kind") or "team_output").strip() or "team_output"
            label = str(item.get("label") or f"{default_source} artifact #{idx + 1}").strip()
            uri = str(item.get("uri") or f"team://{default_source}/{job_id}/{idx}").strip()
            meta = item.get("metadata")
            artifacts.append(
                Artifact(
                    kind=kind,
                    label=label,
                    uri=uri,
                    metadata=dict(meta) if isinstance(meta, dict) else {},
                )
            )
        elif isinstance(item, str) and item.strip():
            artifacts.append(
                Artifact(
                    kind="team_output",
                    label=item.strip(),
                    uri=item.strip(),
                )
            )
    return artifacts


def _extract_routes(endpoint_cfg: dict[str, Any]) -> dict[str, str]:
    routes = dict(DEFAULT_ROUTES)
    raw_routes = endpoint_cfg.get("routes")
    if isinstance(raw_routes, dict):
        for key, val in raw_routes.items():
            if isinstance(val, str) and val.strip():
                routes[str(key)] = val.strip()
    hc_cfg = endpoint_cfg.get("healthcheck")
    if isinstance(hc_cfg, dict):
        hc_path = hc_cfg.get("path")
        if isinstance(hc_path, str) and hc_path.strip():
            routes["health"] = hc_path.strip()
    return routes


@dataclass
class _HttpTeamRun:
    spec: JobSpec
    handle: JobHandle
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)
    external_ref: str = ""
    phase: str = "starting"
    last_message: str = ""
    progress_pct: float = 0.0


class HttpTeamAdapter(BaseAdapter):
    """Non-blocking BaseAdapter delegating jobs to an external HTTP REST team."""

    name: str = "http_team"

    def __init__(
        self,
        name: str = "http_team",
        *,
        client: HttpTeamClient | None = None,
        base_url: str = DEFAULT_BASE_URL,
        routes: dict[str, str] | None = None,
        auth_cfg: dict[str, Any] | None = None,
        request_timeout_s: float = 15.0,
        health_timeout_s: float = 3.0,
        poll_interval_s: float = 0.15,
        transport: HttpTransport | None = None,
    ) -> None:
        self.name = str(name or "http_team").strip() or "http_team"
        self.client: HttpTeamClient = client or HttpTeamClient(
            base_url=base_url,
            routes=routes,
            auth_cfg=auth_cfg,
            request_timeout_s=request_timeout_s,
            health_timeout_s=health_timeout_s,
            transport=transport,
        )
        self.poll_interval_s: float = max(0.01, float(poll_interval_s))
        self._runs: dict[str, _HttpTeamRun] = {}

    @classmethod
    def from_config(
        cls,
        name: str,
        endpoint_cfg: dict[str, Any] | None = None,
        team_cfg: dict[str, Any] | None = None,
        *,
        client: HttpTeamClient | None = None,
        poll_interval_s: float = 0.15,
    ) -> HttpTeamAdapter:
        """Instantiate an HttpTeamAdapter from ``endpoints.yaml`` and ``teams.yaml`` configs."""
        ep = dict(endpoint_cfg) if isinstance(endpoint_cfg, dict) else {}
        tm = dict(team_cfg) if isinstance(team_cfg, dict) else {}

        raw_url = ep.get("base_url") or tm.get("base_url") or DEFAULT_BASE_URL
        resolved_url = resolve_env_template(str(raw_url), default=DEFAULT_BASE_URL)
        routes = _extract_routes(ep)
        auth_cfg = ep.get("auth") if isinstance(ep.get("auth"), dict) else {}

        timeouts = ep.get("timeouts") if isinstance(ep.get("timeouts"), dict) else {}
        hc_cfg = ep.get("healthcheck") if isinstance(ep.get("healthcheck"), dict) else {}
        request_timeout_s = float(timeouts.get("request_s", 15.0))
        health_timeout_s = float(hc_cfg.get("timeout_s", 3.0))

        return cls(
            name=name,
            client=client,
            base_url=resolved_url,
            routes=routes,
            auth_cfg=auth_cfg,
            request_timeout_s=request_timeout_s,
            health_timeout_s=health_timeout_s,
            poll_interval_s=poll_interval_s,
        )

    async def healthcheck(self) -> HealthStatus:
        """Probe the external team's health endpoint. Never raises on boot."""
        t0 = time.monotonic()
        try:
            data = await self.client.health()
            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            remote_status = str(data.get("status") or "healthy").strip().lower()
            details = {"base_url": self.client.base_url, "team": self.name, **data}
            if remote_status in {"healthy", "ok", "ready"}:
                return HealthStatus(
                    status="healthy",
                    latency_ms=latency_ms,
                    reason="ready",
                    details=details,
                )
            if remote_status == "degraded":
                return HealthStatus(
                    status="degraded",
                    latency_ms=latency_ms,
                    reason=str(data.get("reason") or "endpoint_degraded"),
                    details=details,
                )
            return HealthStatus(
                status="unavailable",
                latency_ms=latency_ms,
                reason=str(data.get("reason") or "endpoint_unhealthy"),
                details=details,
            )
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            return HealthStatus(
                status="unavailable",
                latency_ms=latency_ms,
                reason="endpoint_unreachable",
                details={
                    "base_url": self.client.base_url,
                    "team": self.name,
                    "error": str(exc),
                },
            )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        """Start an external HTTP team job asynchronously and return a handle immediately."""
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend="http_rest",
            external_ref=f"{self.name}:{spec.job_id}",
            state=JobState.RUNNING,
            outcome=Outcome.started(
                f"Job enviado para a equipe '{self.name}' ({spec.intent or 'run'})."
            ),
        )
        cancel_event = asyncio.Event()

        def _emit_progress(phase: str, message: str, pct: float | None) -> None:
            run = self._runs.get(spec.job_id)
            if run is not None:
                run.phase = phase
                run.last_message = message
                if pct is not None:
                    run.progress_pct = float(pct)
            payload: dict[str, Any] = {
                "phase": phase,
                "message": message,
            }
            if pct is not None:
                payload["progress_pct"] = float(pct)
            emit("job_progress", payload)

        async def _execute() -> JobResult:
            start_payload: dict[str, Any] = {
                "job_id": spec.job_id,
                "team": spec.team,
                "intent": spec.intent,
                "prompt": spec.prompt,
                "workspace_id": spec.workspace_id,
                "metadata": dict(spec.metadata or {}),
            }

            try:
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                _emit_progress(
                    "starting",
                    f"Enviando job para '{self.name}'…",
                    5.0,
                )

                try:
                    start_resp = await self.client.start_job(start_payload)
                except HttpTeamUnavailableError as exc:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            f"Equipe '{self.name}' indisponível em {self.client.base_url}.",
                            error_code="HTTP_TEAM_UNAVAILABLE",
                            recoverable=True,
                            meta={
                                "adapter": self.name,
                                "base_url": self.client.base_url,
                                "error": str(exc),
                            },
                        ),
                        metrics={"adapter": self.name, "endpoint_unreachable": True},
                    )
                except HttpTeamClientError as exc:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            f"Falha ao iniciar job em '{self.name}': {exc}",
                            error_code="HTTP_TEAM_START_FAILED",
                            recoverable=True,
                            meta={
                                "adapter": self.name,
                                "status_code": exc.status_code,
                            },
                        ),
                        metrics={"adapter": self.name},
                    )

                external_ref = str(
                    start_resp.get("external_ref")
                    or start_resp.get("job_id")
                    or spec.job_id
                )
                handle.external_ref = external_ref
                run = self._runs.get(spec.job_id)
                if run is not None:
                    run.external_ref = external_ref

                remote_state = str(start_resp.get("state") or "running").strip().lower()
                last_sig: tuple[str, str, float | None] | None = None

                while remote_state not in _TERMINAL_REMOTE_STATES:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()

                    try:
                        status_data = await self.client.get_status(external_ref)
                    except HttpTeamUnavailableError as exc:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                f"Conexão perdida com a equipe '{self.name}'.",
                                error_code="HTTP_TEAM_UNAVAILABLE",
                                recoverable=True,
                                meta={
                                    "adapter": self.name,
                                    "external_ref": external_ref,
                                    "error": str(exc),
                                },
                            ),
                            metrics={"adapter": self.name, "endpoint_unreachable": True},
                        )

                    remote_state = (
                        str(status_data.get("state") or "running").strip().lower()
                    )
                    phase = str(status_data.get("phase") or "running")
                    message = str(status_data.get("message") or "")
                    raw_pct = status_data.get("progress_pct")
                    pct = float(raw_pct) if raw_pct is not None else None

                    sig = (phase, message, pct)
                    if sig != last_sig:
                        _emit_progress(phase, message, pct)
                        last_sig = sig

                    if remote_state in _TERMINAL_REMOTE_STATES:
                        break

                    try:
                        await asyncio.wait_for(
                            cancel_event.wait(),
                            timeout=self.poll_interval_s,
                        )
                        raise asyncio.CancelledError()
                    except asyncio.TimeoutError:
                        continue

                if cancel_event.is_set() or remote_state == "cancelled":
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.CANCELLED,
                        outcome=Outcome.failed(
                            f"Job cancelado na equipe '{self.name}'.",
                            error_code="JOB_CANCELLED",
                            recoverable=True,
                            meta={"adapter": self.name, "external_ref": external_ref},
                        ),
                        metrics={"adapter": self.name, "cancelled": True},
                    )

                try:
                    res_data = await self.client.get_result(external_ref)
                except HttpTeamUnavailableError as exc:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            f"Não foi possível obter o resultado da equipe '{self.name}'.",
                            error_code="HTTP_TEAM_UNAVAILABLE",
                            recoverable=True,
                            meta={
                                "adapter": self.name,
                                "external_ref": external_ref,
                                "error": str(exc),
                            },
                        ),
                        metrics={"adapter": self.name, "endpoint_unreachable": True},
                    )

                res_state = (
                    str(res_data.get("state") or remote_state or "done").strip().lower()
                )
                voice_summary = str(
                    res_data.get("voice_summary") or res_data.get("summary") or ""
                ).strip()
                raw_payload = str(res_data.get("payload") or "").strip()
                error_code = str(res_data.get("error_code") or "").strip()
                artifacts = _parse_artifacts(
                    res_data.get("artifacts"),
                    default_source=self.name,
                    job_id=spec.job_id,
                )

                if res_state == "cancelled":
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.CANCELLED,
                        outcome=Outcome.failed(
                            voice_summary or f"Job cancelado na equipe '{self.name}'.",
                            error_code="JOB_CANCELLED",
                            recoverable=True,
                            meta={"adapter": self.name, "external_ref": external_ref},
                        ),
                        artifacts=artifacts,
                        metrics={"adapter": self.name, "cancelled": True},
                    )

                wrapped_payload = _ensure_wrapped(
                    self.name,
                    raw_payload or voice_summary,
                )

                if res_state == "failed" or error_code:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            voice_summary or f"Job falhou na equipe '{self.name}'.",
                            error_code=error_code or "HTTP_TEAM_FAILED",
                            recoverable=True,
                            untrusted_payload=wrapped_payload,
                            meta={"adapter": self.name, "external_ref": external_ref},
                        ),
                        artifacts=artifacts,
                        metrics={"adapter": self.name, "external_ref": external_ref},
                    )

                final_summary = (
                    voice_summary
                    or f"Tarefa concluída pela equipe '{self.name}'."
                )
                _emit_progress("done", final_summary, 100.0)
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=Outcome.done(
                        voice_summary=final_summary,
                        untrusted_payload=wrapped_payload,
                        meta={"adapter": self.name, "external_ref": external_ref},
                    ),
                    artifacts=artifacts,
                    metrics={
                        "adapter": self.name,
                        "external_ref": external_ref,
                        "artifact_count": len(artifacts),
                    },
                )

            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        f"Job cancelado na equipe '{self.name}'.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                        meta={"adapter": self.name},
                    ),
                    metrics={"adapter": self.name, "cancelled": True},
                )
            except HttpTeamClientError as exc:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.FAILED,
                    outcome=Outcome.failed(
                        f"Erro HTTP na equipe '{self.name}': {exc}",
                        error_code="HTTP_TEAM_ERROR",
                        recoverable=True,
                        meta={
                            "adapter": self.name,
                            "status_code": exc.status_code,
                        },
                    ),
                    metrics={"adapter": self.name},
                )

        task = asyncio.create_task(_execute(), name=f"http_team:{self.name}:{spec.job_id}")
        self._runs[spec.job_id] = _HttpTeamRun(
            spec=spec,
            handle=handle,
            task=task,
            cancel_event=cancel_event,
            external_ref=spec.job_id,
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
        """Return lightweight in-memory status snapshot of the job."""
        run = self._runs[handle.job_id]
        if run.task.cancelled():
            state = JobState.CANCELLED
        elif run.task.done():
            state = run.task.result().state
        else:
            state = JobState.RUNNING
        return JobSnapshot(
            job_id=handle.job_id,
            team=run.spec.team,
            adapter_name=self.name,
            backend=handle.backend,
            state=state,
            phase=run.phase,
            elapsed_s=round(time.monotonic() - run.started_monotonic, 4),
            progress_pct=run.progress_pct,
            last_message=run.last_message,
            workspace_id=run.spec.workspace_id,
        )

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        """Request cooperative cancellation locally and on the remote team (best-effort)."""
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)

        run.cancel_event.set()
        remote_ref = run.external_ref or handle.external_ref or handle.job_id
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                self.client.cancel_job(remote_ref),
                timeout=1.0,
            )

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
            message=f"Cancelamento solicitado à equipe '{self.name}'.",
        )

    async def result(self, handle: JobHandle) -> JobResult:
        """Await and return the final structured JobResult."""
        run = self._runs[handle.job_id]
        try:
            return await run.task
        except asyncio.CancelledError:
            run.cancel_event.set()
            if not run.task.done():
                run.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run.task
            return JobResult(
                job_id=handle.job_id,
                state=JobState.CANCELLED,
                outcome=Outcome.failed(
                    f"Job cancelado na equipe '{self.name}'.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                    meta={"adapter": self.name},
                ),
                metrics={"adapter": self.name, "cancelled": True},
            )
