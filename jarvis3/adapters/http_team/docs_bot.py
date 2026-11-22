"""DocsBotAdapter with HTTP delegation and safe local summarize/read fallback (P1.3).

When the configured ``docs_bot`` HTTP endpoint is healthy, delegates jobs to
:class:`HttpTeamAdapter`. When the HTTP server is offline, executes locally in
``summarize``/``read`` mode over inline text or safe ``.md``/``.txt`` files
while strictly blocking ``.env`` and key/credential files.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis3.adapters.http_team.adapter import HttpTeamAdapter
from jarvis3.adapters.http_team.client import HttpTeamClient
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

DEFAULT_DOCS_BOT_URL = "http://127.0.0.1:8782"
_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".md", ".markdown", ".txt", ".rst"})
_FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset(
    {".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".crt", ".cer", ".der", ".ppk"}
)
_FORBIDDEN_NAME_MARKERS: tuple[str, ...] = (
    ".env",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "secret",
    "credential",
    "token.json",
    "client_secret",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "kubeconfig",
)
_MAX_FILE_CHARS = 200_000
_SUMMARY_MAX_CHARS = 220


def _is_forbidden_path(path: Path) -> tuple[bool, str]:
    """Return ``(True, reason)`` if ``path`` points to a sensitive or disallowed file."""
    name_lower = path.name.lower()
    suffix_lower = path.suffix.lower()

    if name_lower == ".env" or name_lower.startswith(".env.") or name_lower.endswith(".env"):
        return True, "Leitura de arquivos .env é bloqueada por segurança."

    if suffix_lower in _FORBIDDEN_EXTENSIONS:
        return True, f"Leitura de arquivo sensível ('{suffix_lower}') é bloqueada por segurança."

    for marker in _FORBIDDEN_NAME_MARKERS:
        if marker in name_lower:
            return True, f"Leitura de arquivo potencialmente sensível ('{path.name}') é bloqueada por segurança."

    if suffix_lower not in _ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(_ALLOWED_EXTENSIONS))
        return True, (
            f"Extensão '{suffix_lower or '(sem extensão)'}' não permitida no modo local do docs_bot. "
            f"Permitidas: {allowed}."
        )

    return False, ""


def _read_text_file(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if len(raw) > _MAX_FILE_CHARS:
        return raw[:_MAX_FILE_CHARS]
    return raw


def _summarize_text(text: str, *, mode: str, source_label: str) -> str:
    """Build a short, natural pt-BR voice summary from a document or text snippet."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    heading = ""
    body_lines: list[str] = []
    for ln in lines:
        if not heading and ln.startswith("#"):
            heading = ln.lstrip("#").strip()
            continue
        cleaned = re.sub(r"^[-*•]\s+", "", ln).strip()
        if cleaned:
            body_lines.append(cleaned)

    excerpt_source = " ".join(body_lines) if body_lines else (heading or text.strip())
    excerpt_source = re.sub(r"\s+", " ", excerpt_source).strip()
    if len(excerpt_source) > _SUMMARY_MAX_CHARS:
        excerpt = excerpt_source[:_SUMMARY_MAX_CHARS].rstrip(" ,;:-") + "…"
    else:
        excerpt = excerpt_source

    title_part = f" '{heading or source_label}'" if (heading or source_label) else ""
    if mode == "read":
        return f"Leitura concluída{title_part} ({len(lines)} linhas): {excerpt}"
    return f"Resumo{title_part} ({len(lines)} linhas): {excerpt}"


@dataclass
class _DocsBotRun:
    spec: JobSpec
    handle: JobHandle
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)
    phase: str = "starting"
    last_message: str = ""
    progress_pct: float = 0.0
    delegated_handle: JobHandle | None = None


class DocsBotAdapter(BaseAdapter):
    """Document reading/summarization adapter with HTTP delegation and local fallback."""

    name: str = "docs_bot"

    def __init__(
        self,
        *,
        http_adapter: HttpTeamAdapter | None = None,
        http_client: HttpTeamClient | None = None,
        endpoint_cfg: dict[str, Any] | None = None,
        team_cfg: dict[str, Any] | None = None,
        poll_interval_s: float = 0.15,
    ) -> None:
        if http_adapter is not None:
            self._http_adapter: HttpTeamAdapter | None = http_adapter
        elif http_client is not None:
            self._http_adapter = HttpTeamAdapter(
                name=self.name,
                client=http_client,
                poll_interval_s=poll_interval_s,
            )
        elif endpoint_cfg:
            self._http_adapter = HttpTeamAdapter.from_config(
                self.name,
                endpoint_cfg=endpoint_cfg,
                team_cfg=team_cfg,
                poll_interval_s=poll_interval_s,
            )
        else:
            self._http_adapter = None

        self._runs: dict[str, _DocsBotRun] = {}

    @classmethod
    def from_config(
        cls,
        endpoint_cfg: dict[str, Any] | None = None,
        team_cfg: dict[str, Any] | None = None,
        *,
        http_client: HttpTeamClient | None = None,
        poll_interval_s: float = 0.15,
    ) -> DocsBotAdapter:
        """Instantiate DocsBotAdapter from ``endpoints.yaml`` and ``teams.yaml`` configs."""
        ep = dict(endpoint_cfg) if isinstance(endpoint_cfg, dict) else {}
        if not ep and http_client is None:
            ep = {"base_url": DEFAULT_DOCS_BOT_URL}
        return cls(
            http_client=http_client,
            endpoint_cfg=ep if http_client is None else None,
            team_cfg=team_cfg,
            poll_interval_s=poll_interval_s,
        )

    async def _probe_http(self) -> HealthStatus | None:
        if self._http_adapter is None:
            return None
        try:
            return await self._http_adapter.healthcheck()
        except Exception as exc:
            return HealthStatus(
                status="unavailable",
                reason="endpoint_unreachable",
                details={"error": str(exc)},
            )

    async def healthcheck(self) -> HealthStatus:
        """Return ``healthy`` if HTTP endpoint is up, else ``degraded`` (local fallback ready)."""
        t0 = time.monotonic()
        http_health = await self._probe_http()
        latency_ms = round((time.monotonic() - t0) * 1000.0, 2)

        if http_health is not None and http_health.is_healthy:
            return HealthStatus(
                status="healthy",
                latency_ms=http_health.latency_ms or latency_ms,
                reason="http_ready",
                details={"mode": "http", **http_health.details},
            )

        details: dict[str, Any] = {"mode": "local_fallback"}
        if http_health is not None:
            details["http_reason"] = http_health.reason
            if "base_url" in http_health.details:
                details["base_url"] = http_health.details["base_url"]
        return HealthStatus(
            status="degraded",
            latency_ms=latency_ms,
            reason="local_fallback_ready",
            details=details,
        )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        """Start a docs_bot job (HTTP when healthy, local summarize/read fallback otherwise)."""
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend="docs_bot",
            external_ref=f"docs_bot:{spec.job_id}",
            state=JobState.RUNNING,
            outcome=Outcome.started("Iniciando leitura/resumo de documento com docs_bot."),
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
            try:
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                # 1. Delegate to HTTP endpoint when healthy
                http_health = await self._probe_http()
                if (
                    self._http_adapter is not None
                    and http_health is not None
                    and http_health.is_healthy
                ):
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()
                    handle.backend = "http_rest"
                    delegated = await self._http_adapter.start(spec, emit)
                    run = self._runs.get(spec.job_id)
                    if run is not None:
                        run.delegated_handle = delegated
                    if cancel_event.is_set():
                        await self._http_adapter.cancel(delegated, reason="cancelled")
                        raise asyncio.CancelledError()
                    return await self._http_adapter.result(delegated)

                # 2. Local fallback (summarize / read)
                handle.backend = "local_fallback"
                mode = str(spec.intent or "summarize").strip().lower()
                if mode not in {"summarize", "read"}:
                    mode = "summarize"

                meta = spec.metadata or {}
                raw_path = str(meta.get("path") or meta.get("file_path") or "").strip()
                source_label = ""
                uri = f"docs_bot://inline/{spec.job_id}"
                text_content = ""

                _emit_progress("reading", "Carregando documento localmente…", 20.0)
                await asyncio.sleep(0)
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                if raw_path:
                    doc_path = Path(raw_path)
                    forbidden, block_reason = _is_forbidden_path(doc_path)
                    if forbidden:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                block_reason,
                                error_code="FORBIDDEN_PATH",
                                recoverable=True,
                                meta={"adapter": self.name, "path": raw_path},
                            ),
                            metrics={"adapter": self.name, "blocked": True},
                        )

                    if not doc_path.exists() or not doc_path.is_file():
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                f"Arquivo não encontrado: {raw_path}",
                                error_code="FILE_NOT_FOUND",
                                recoverable=True,
                                meta={"adapter": self.name, "path": raw_path},
                            ),
                            metrics={"adapter": self.name},
                        )

                    text_content = await asyncio.to_thread(_read_text_file, doc_path)
                    source_label = doc_path.name
                    uri = doc_path.resolve().as_uri()
                else:
                    text_content = str(meta.get("text") or spec.prompt or "").strip()
                    source_label = str(meta.get("title") or "texto").strip()

                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                if not text_content.strip():
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            "Nenhum texto ou arquivo válido fornecido ao docs_bot.",
                            error_code="EMPTY_DOCUMENT",
                            recoverable=True,
                            meta={"adapter": self.name},
                        ),
                        metrics={"adapter": self.name},
                    )

                _emit_progress("summarizing", "Gerando resumo do documento…", 65.0)
                await asyncio.sleep(0)
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                voice_summary = _summarize_text(
                    text_content,
                    mode=mode,
                    source_label=source_label,
                )
                wrapped = wrap_untrusted("docs_bot", text_content)
                line_count = len([ln for ln in text_content.splitlines() if ln.strip()])

                artifact = Artifact(
                    kind="doc_summary",
                    label=f"Resumo: {source_label or spec.job_id}",
                    uri=uri,
                    metadata={
                        "mode": mode,
                        "source": source_label,
                        "chars": len(text_content),
                        "lines": line_count,
                        "local_fallback": True,
                    },
                )

                _emit_progress("done", voice_summary, 100.0)
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=Outcome.done(
                        voice_summary=voice_summary,
                        untrusted_payload=wrapped,
                        meta={
                            "adapter": self.name,
                            "mode": mode,
                            "local_fallback": True,
                            "source": source_label,
                        },
                    ),
                    artifacts=[artifact],
                    metrics={
                        "adapter": self.name,
                        "local_fallback": True,
                        "chars": len(text_content),
                        "lines": line_count,
                    },
                )
            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        "Leitura/resumo de documento cancelado.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                        meta={"adapter": self.name},
                    ),
                    metrics={"adapter": self.name, "cancelled": True},
                )

        task = asyncio.create_task(_execute(), name=f"docs_bot:{spec.job_id}")
        self._runs[spec.job_id] = _DocsBotRun(
            spec=spec,
            handle=handle,
            task=task,
            cancel_event=cancel_event,
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
        """Return lightweight in-memory status snapshot of the docs_bot job."""
        run = self._runs[handle.job_id]
        if run.delegated_handle is not None and self._http_adapter is not None:
            with contextlib.suppress(Exception):
                return await self._http_adapter.status(run.delegated_handle)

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
        """Request cooperative cancellation (local or delegated HTTP)."""
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)

        run.cancel_event.set()
        if run.delegated_handle is not None and self._http_adapter is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    self._http_adapter.cancel(run.delegated_handle, reason=reason),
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
            message="Cancelamento solicitado ao DocsBotAdapter.",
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
                    "Leitura/resumo de documento cancelado.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                    meta={"adapter": self.name},
                ),
                metrics={"adapter": self.name, "cancelled": True},
            )
