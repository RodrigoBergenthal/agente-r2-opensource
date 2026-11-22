"""Drive sync adapter — upload sanitized cold-memory / research artifacts (P1.1)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from jarvis3.google.config import load_google_config
from jarvis3.google.drive import DriveClient
from jarvis3.google.oauth import GoogleOAuthStore
from jarvis3.google.sanitize import sanitize_text_for_drive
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

DriveFactory = Callable[[], DriveClient]
OAuthFactory = Callable[[], GoogleOAuthStore]


@dataclass
class _Run:
    spec: JobSpec
    handle: JobHandle
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event
    started_monotonic: float = field(default_factory=time.monotonic)
    phase: str = "starting"
    progress_pct: float = 0.0
    last_message: str = ""


class DriveSyncAdapter(BaseAdapter):
    """Async adapter: save_text / status against Google Drive (drive.file)."""

    name = "drive_sync"

    def __init__(
        self,
        *,
        oauth_store: GoogleOAuthStore | None = None,
        drive_factory: DriveFactory | None = None,
        cfg: dict[str, Any] | None = None,
    ) -> None:
        self._cfg = cfg or load_google_config()
        self._oauth = oauth_store or GoogleOAuthStore(cfg=self._cfg)
        self._drive_factory = drive_factory
        self._runs: dict[str, _Run] = {}

    def _drive(self) -> DriveClient:
        if self._drive_factory is not None:
            return self._drive_factory()
        creds = self._oauth.get_valid_credentials(interactive=False)
        return DriveClient(credentials=creds, cfg=self._cfg)

    async def healthcheck(self) -> HealthStatus:
        drive_cfg = self._cfg.get("drive") or {}
        oauth_cfg = self._cfg.get("oauth") or {}
        if not drive_cfg.get("enabled", True) or not oauth_cfg.get("enabled", True):
            return HealthStatus(
                status="unavailable",
                latency_ms=0.0,
                reason="drive_disabled",
            )
        st = self._oauth.status()
        if not st.configured:
            return HealthStatus(
                status="degraded",
                latency_ms=0.0,
                reason="missing_oauth_client_json",
                details={"client_secrets_path": st.client_secrets_path},
            )
        if not st.authorized:
            return HealthStatus(
                status="degraded",
                latency_ms=0.0,
                reason="oauth_not_authorized",
                details={"token_path": st.token_path},
            )
        return HealthStatus(status="healthy", latency_ms=0.0, reason="ready")

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend="google_drive",
            state=JobState.RUNNING,
            outcome=Outcome.started("Sincronizando com o Google Drive…"),
        )
        cancel_event = asyncio.Event()

        def _progress(phase: str, message: str, pct: float) -> None:
            run = self._runs.get(spec.job_id)
            if run is not None:
                run.phase = phase
                run.last_message = message
                run.progress_pct = pct
            emit("job_progress", {"phase": phase, "message": message, "progress_pct": pct})

        async def _execute() -> JobResult:
            try:
                _progress("prepare", "Preparando upload…", 10.0)
                command = str(
                    (spec.metadata or {}).get("command")
                    or spec.intent
                    or "save_text"
                ).strip().lower()
                if command in {"status", "show"}:
                    st = self._oauth.status()
                    root_name = str(
                        (self._cfg.get("drive") or {}).get("root_folder_name")
                        or "Jarvis 3.0"
                    )
                    summary = (
                        f"Drive pronto (pasta dedicada: {root_name})."
                        if st.authorized
                        else f"Drive não autorizado ({st.reason})."
                    )
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.DONE,
                        outcome=Outcome.done(
                            summary,
                            meta={
                                "command": "status",
                                "configured": st.configured,
                                "authorized": st.authorized,
                                "reason": st.reason,
                                "root_folder_name": root_name,
                            },
                        ),
                    )

                if command in {"ensure_folders", "ensure", "init_folders"}:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()
                    drive = self._drive()
                    _progress("ensure_folders", f"Verificando árvore '{drive.root_folder_name}'…", 50.0)
                    tree = await asyncio.to_thread(drive.ensure_folder_tree)
                    _progress("done", "Árvore de pastas pronta.", 100.0)
                    sub_names = ", ".join(
                        info["name"] for info in (tree.get("subfolders") or {}).values()
                    )
                    tree_lines = [
                        f"root={tree['root_name']} ({tree['root_id']})",
                        *[
                            f"{k}={v['name']} ({v['id']})"
                            for k, v in (tree.get("subfolders") or {}).items()
                        ],
                    ]
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.DONE,
                        outcome=Outcome.done(
                            f"Pasta dedicada pronta no Drive → {tree['root_name']} ({sub_names}).",
                            untrusted_payload=wrap_untrusted("drive", "\n".join(tree_lines)),
                            meta={
                                "command": "ensure_folders",
                                **tree,
                            },
                        ),
                    )

                filename = str(
                    (spec.metadata or {}).get("filename")
                    or f"jarvis_note_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.md"
                )
                subfolder = str((spec.metadata or {}).get("subfolder") or "artifacts")
                text = str((spec.metadata or {}).get("text") or spec.prompt or "").strip()
                if not text:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            "Nada para enviar ao Drive.",
                            error_code="EMPTY_TEXT",
                            recoverable=True,
                        ),
                    )

                drive_cfg = self._cfg.get("drive") or {}
                check = sanitize_text_for_drive(
                    text,
                    filename=filename,
                    deny_basenames=drive_cfg.get("deny_basenames") or None,
                    deny_substrings=drive_cfg.get("deny_substrings") or None,
                )
                if not check.ok:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            f"Upload bloqueado por segurança: {check.reason}",
                            error_code="DRIVE_SECRET_BLOCKED",
                            recoverable=False,
                            meta={"reason": check.reason, "filename": filename},
                        ),
                    )

                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                drive = self._drive()
                resolved_sub = drive.resolve_subfolder_key(subfolder)
                _progress("upload", f"Enviando {filename}…", 55.0)
                result = await asyncio.to_thread(
                    drive.upload_text,
                    filename=filename,
                    text=text,
                    subfolder=resolved_sub,
                )
                _progress("done", "Upload concluído.", 100.0)
                link = result.web_view_link or result.file_id
                artifact = Artifact(
                    kind="drive_file",
                    label=result.name,
                    uri=link or f"drive://{result.file_id}",
                    metadata={
                        "file_id": result.file_id,
                        "folder_id": result.folder_id,
                        "root_folder_name": drive.root_folder_name,
                        "subfolder": resolved_sub,
                    },
                )
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=Outcome.done(
                        f"Salvei em Drive → {drive.root_folder_name} / {resolved_sub} / {result.name}.",
                        untrusted_payload=wrap_untrusted(
                            "drive",
                            f"file_id={result.file_id} name={result.name} path={drive.root_folder_name}/{resolved_sub}/{result.name} link={link}",
                        ),
                        meta={
                            "command": "save_text",
                            "file_id": result.file_id,
                            "filename": result.name,
                            "root_folder_name": drive.root_folder_name,
                            "subfolder": resolved_sub,
                        },
                    ),
                    artifacts=[artifact],
                )
            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        "Sync com Drive cancelado.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                    ),
                )
            except Exception as exc:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.FAILED,
                    outcome=Outcome.failed(
                        f"Falha no Drive: {type(exc).__name__}: {exc}",
                        error_code="DRIVE_ERROR",
                        recoverable=True,
                        untrusted_payload=wrap_untrusted("drive", str(exc)),
                    ),
                )

        task = asyncio.create_task(_execute(), name=f"drive_sync:{spec.job_id}")
        self._runs[spec.job_id] = _Run(
            spec=spec, handle=handle, task=task, cancel_event=cancel_event
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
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

    async def result(self, handle: JobHandle) -> JobResult:
        run = self._runs[handle.job_id]
        return await run.task

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(
                job_id=handle.job_id,
                accepted=False,
                reason=reason,
                message="unknown job",
            )
        run.cancel_event.set()
        run.task.cancel()
        return CancelAck(
            job_id=handle.job_id,
            accepted=True,
            reason=reason,
            message="cancel requested",
        )
