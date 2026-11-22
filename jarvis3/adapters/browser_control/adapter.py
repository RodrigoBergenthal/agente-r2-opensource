"""Host-side BrowserControlAdapter for Jarvis 3.0 (P1.2).

Communicates exclusively over local HTTP/RPC with the isolated Dockerized
Playwright browser worker (`jarvis3/containers/browser/`). Never imports
`playwright` on the Windows host.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from jarvis3.adapters.browser_control.rpc_client import (
    DEFAULT_BROWSER_RPC_URL,
    BrowserContainerUnavailableError,
    BrowserRpcClient,
    BrowserRpcError,
    RpcTransport,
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
from jarvis3.ptbr.normalizer import normalize_ptbr

BROWSER_COMMANDS: frozenset[str] = frozenset(
    {
        "open_url",
        "navigate",
        "fill",
        "click",
        "extract_text",
        "read",
        "screenshot",
    }
)

BROWSER_RESOURCE_LOCK = "browser_profile"

_ENV_TEMPLATE_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*))?\}$")
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>'\"`]+", re.IGNORECASE)
_TERMINAL_REMOTE_STATES = frozenset({"done", "failed", "cancelled"})

_CONTAINER_UP_HINT = (
    "Container de navegação (browser_control) indisponível. "
    "Suba o serviço com: docker compose -f jarvis3/containers/browser/docker-compose.yml up -d"
)


def _resolve_rpc_url(team_cfg: dict[str, Any] | None = None) -> str:
    """Resolve browser container RPC URL from team_cfg, BROWSER_RPC_URL env, or default."""
    cfg = team_cfg or {}
    raw = str(cfg.get("rpc_url") or "").strip()
    if raw:
        match = _ENV_TEMPLATE_RE.match(raw)
        if match:
            env_name, fallback = match.group(1), match.group(2)
            env_val = str(os.environ.get(env_name) or "").strip()
            if env_val:
                return env_val.rstrip("/")
            if fallback:
                return fallback.strip().rstrip("/")
        else:
            return raw.rstrip("/")

    env_url = str(os.environ.get("BROWSER_RPC_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")

    return DEFAULT_BROWSER_RPC_URL


def _resolve_command(spec: JobSpec) -> str:
    meta = spec.metadata or {}
    raw = str(meta.get("command") or spec.intent or "").strip().lower()
    return raw


def _extract_url(spec: JobSpec, command: str) -> str:
    meta = spec.metadata or {}
    url = str(meta.get("url") or "").strip()
    if url:
        return url
    if command in {"open_url", "navigate"} and spec.prompt:
        match = _URL_IN_TEXT_RE.search(spec.prompt)
        if match:
            return match.group(0).strip()
        stripped = spec.prompt.strip()
        if stripped.startswith(("http://", "https://")):
            return stripped
    return ""


def _build_voice_summary(command: str, *, summary: str, title: str, url: str) -> str:
    if summary:
        return summary
    target = title or url or "página atual"
    if command in {"open_url", "navigate"}:
        return f"Página aberta no navegador: {target}."
    if command == "fill":
        return f"Campo preenchido no navegador em {target}."
    if command == "click":
        return f"Clique executado no navegador em {target}."
    if command in {"extract_text", "read"}:
        return f"Texto extraído da página: {target}."
    if command == "screenshot":
        return f"Captura de tela realizada: {target}."
    return f"Ação '{command}' concluída no navegador."


def _build_untrusted_body(
    command: str,
    *,
    url: str,
    title: str,
    text: str,
    summary: str,
    screenshot_b64: str,
) -> str:
    parts: list[str] = []
    if title:
        parts.append(f"Title: {title}")
    if url:
        parts.append(f"URL: {url}")
    if text:
        parts.append(text)
    elif screenshot_b64 and command == "screenshot":
        parts.append(f"[screenshot base64 captured ({len(screenshot_b64)} chars)]")
    elif summary:
        parts.append(summary)
    return "\n".join(parts).strip() or f"browser:{command}"


def _captcha_blocked_summary(url: str) -> str:
    """Neutral, user-blame-free CAPTCHA/anti-bot summary (P1.2d).

    Never mentions bypassing ("contornar") so Live does not rephrase it as a
    user refusal; always offers Bing ?q= or web_research as alternatives.
    """
    from urllib.parse import urlparse

    host = (urlparse(url or "").hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        site = "O DuckDuckGo"
    elif host:
        site = f"O site {host}"
    else:
        site = "O site"
    return (
        f"{site} bloqueou o navegador com CAPTCHA/anti-bot; não consigo ler os "
        "resultados. Posso buscar no Bing ou usar a pesquisa web."
    )


@dataclass
class _BrowserRun:
    spec: JobSpec
    handle: JobHandle
    command: str
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)
    remote_job_id: str = ""
    phase: str = "starting"
    last_message: str = ""
    progress_pct: float = 0.0


class BrowserControlAdapter(BaseAdapter):
    """Non-blocking BaseAdapter delegating browser automation to Docker RPC."""

    name = "browser_control"

    def __init__(
        self,
        *,
        rpc_client: BrowserRpcClient | None = None,
        base_url: str = DEFAULT_BROWSER_RPC_URL,
        poll_interval_s: float = 0.1,
        timeout_s: float = 10.0,
        health_timeout_s: float = 1.5,
        transport: RpcTransport | None = None,
    ) -> None:
        self.rpc_client: BrowserRpcClient = rpc_client or BrowserRpcClient(
            base_url=base_url,
            timeout_s=timeout_s,
            health_timeout_s=health_timeout_s,
            transport=transport,
        )
        self.poll_interval_s: float = max(0.01, float(poll_interval_s))
        self._runs: dict[str, _BrowserRun] = {}

    @classmethod
    def from_config(
        cls,
        team_cfg: dict[str, Any] | None = None,
        *,
        rpc_client: BrowserRpcClient | None = None,
        poll_interval_s: float | None = None,
    ) -> BrowserControlAdapter:
        """Instantiate BrowserControlAdapter from teams.yaml core_adapters config."""
        cfg = team_cfg or {}
        resolved_url = _resolve_rpc_url(cfg)
        resolved_poll = (
            float(poll_interval_s)
            if poll_interval_s is not None
            else float(cfg.get("poll_interval_s", 0.1))
        )
        return cls(
            rpc_client=rpc_client,
            base_url=resolved_url,
            poll_interval_s=resolved_poll,
        )

    async def healthcheck(self) -> HealthStatus:
        """Probe GET /health on the browser container. Never raises or crashes boot."""
        t0 = time.monotonic()
        try:
            data = await self.rpc_client.health()
            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            remote_status = str(data.get("status") or "").strip().lower()
            details = {"base_url": self.rpc_client.base_url, **data}
            if remote_status == "healthy":
                return HealthStatus(
                    status="healthy",
                    latency_ms=latency_ms,
                    reason="ready",
                    details=details,
                )
            return HealthStatus(
                status="degraded",
                latency_ms=latency_ms,
                reason=remote_status or "browser_container_degraded",
                details=details,
            )
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            return HealthStatus(
                status="degraded",
                latency_ms=latency_ms,
                reason="browser_container_unavailable",
                details={
                    "base_url": self.rpc_client.base_url,
                    "error": str(exc),
                },
            )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        """Start a browser automation job asynchronously over container RPC."""
        if BROWSER_RESOURCE_LOCK not in spec.resource_locks:
            spec.resource_locks.append(BROWSER_RESOURCE_LOCK)

        command = _resolve_command(spec)
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend="browser_container_rpc",
            external_ref=f"browser:{command or 'unknown'}:{spec.job_id}",
            state=JobState.RUNNING,
            outcome=Outcome.started(
                f"Iniciando ação '{command or 'browser'}' no navegador isolado."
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
            if command not in BROWSER_COMMANDS:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.FAILED,
                    outcome=Outcome.failed(
                        f"Comando de navegador não suportado: '{command or '(vazio)'}'. "
                        f"Use um de: {', '.join(sorted(BROWSER_COMMANDS))}.",
                        error_code="UNSUPPORTED_BROWSER_COMMAND",
                        recoverable=True,
                        meta={"command": command},
                    ),
                    metrics={"command": command},
                )

            meta = spec.metadata or {}
            url = _extract_url(spec, command)
            selector = str(meta.get("selector") or "").strip()
            raw_text = meta.get("text")
            if raw_text is None and command == "fill":
                raw_text = spec.prompt
            text_nfc = normalize_ptbr(str(raw_text or ""))

            rpc_timeout_s = (
                min(float(spec.timeout_s), 20.0)
                if command in {"fill", "click"}
                else float(spec.timeout_s)
            )
            rpc_payload: dict[str, Any] = {
                "job_id": spec.job_id,
                "intent": command,
                "url": url,
                "selector": selector,
                "text": text_nfc,
                "timeout_s": rpc_timeout_s,
            }

            try:
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                _emit_progress(
                    "starting",
                    f"Enviando '{command}' ao container de navegação…",
                    5.0,
                )

                try:
                    start_resp = await self.rpc_client.start_job(rpc_payload)
                except BrowserContainerUnavailableError as exc:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            _CONTAINER_UP_HINT,
                            error_code="BROWSER_CONTAINER_UNAVAILABLE",
                            recoverable=True,
                            meta={
                                "command": command,
                                "base_url": self.rpc_client.base_url,
                                "error": str(exc),
                            },
                        ),
                        metrics={
                            "command": command,
                            "container_unavailable": True,
                        },
                    )
                except BrowserRpcError as exc:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            f"Falha ao iniciar '{command}' no navegador: {exc}",
                            error_code="BROWSER_RPC_ERROR",
                            recoverable=True,
                            meta={
                                "command": command,
                                "status_code": exc.status_code,
                            },
                        ),
                        metrics={"command": command},
                    )

                remote_job_id = str(start_resp.get("job_id") or spec.job_id)
                run = self._runs.get(spec.job_id)
                if run is not None:
                    run.remote_job_id = remote_job_id

                remote_state = str(start_resp.get("state") or "running").strip().lower()
                last_sig: tuple[str, str, float | None] | None = None

                while remote_state not in _TERMINAL_REMOTE_STATES:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()

                    try:
                        status_data = await self.rpc_client.get_status(remote_job_id)
                    except BrowserContainerUnavailableError as exc:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                _CONTAINER_UP_HINT,
                                error_code="BROWSER_CONTAINER_UNAVAILABLE",
                                recoverable=True,
                                meta={
                                    "command": command,
                                    "remote_job_id": remote_job_id,
                                    "error": str(exc),
                                },
                            ),
                            metrics={
                                "command": command,
                                "container_unavailable": True,
                            },
                        )

                    remote_state = str(status_data.get("state") or "running").strip().lower()
                    phase = str(status_data.get("phase") or command)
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
                            "Ação no navegador cancelada.",
                            error_code="JOB_CANCELLED",
                            recoverable=True,
                            meta={
                                "command": command,
                                "remote_job_id": remote_job_id,
                            },
                        ),
                        metrics={"command": command, "cancelled": True},
                    )

                try:
                    res_data = await self.rpc_client.get_result(remote_job_id)
                except BrowserContainerUnavailableError as exc:
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=Outcome.failed(
                            _CONTAINER_UP_HINT,
                            error_code="BROWSER_CONTAINER_UNAVAILABLE",
                            recoverable=True,
                            meta={
                                "command": command,
                                "remote_job_id": remote_job_id,
                                "error": str(exc),
                            },
                        ),
                        metrics={
                            "command": command,
                            "container_unavailable": True,
                        },
                    )

                res_state = str(res_data.get("state") or remote_state or "done").strip().lower()
                summary = str(res_data.get("summary") or "").strip()
                res_url = str(res_data.get("url") or url or "").strip()
                title = str(res_data.get("title") or "").strip()
                page_text = normalize_ptbr(str(res_data.get("text") or ""))
                screenshot_b64 = str(res_data.get("screenshot_b64") or "")
                error_code = str(res_data.get("error_code") or "").strip()

                if res_state == "cancelled":
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.CANCELLED,
                        outcome=Outcome.failed(
                            summary or "Ação no navegador cancelada.",
                            error_code="JOB_CANCELLED",
                            recoverable=True,
                            meta={
                                "command": command,
                                "remote_job_id": remote_job_id,
                            },
                        ),
                        metrics={"command": command, "cancelled": True},
                    )

                if res_state == "failed" or error_code:
                    base_meta = {
                        "command": command,
                        "url": res_url,
                        "title": title,
                        "remote_job_id": remote_job_id,
                    }
                    norm_error_code = error_code.upper()
                    if norm_error_code == "SELECTOR_NOT_FOUND":
                        outcome = Outcome.failed(
                            "Esta página não tem campo de busca ou o seletor não foi encontrado.",
                            error_code="SELECTOR_NOT_FOUND",
                            recoverable=True,
                            meta={**base_meta, "reason": "selector_not_found"},
                        )
                    elif norm_error_code == "BROWSER_BLOCKED_CAPTCHA":
                        outcome = Outcome.failed(
                            _captcha_blocked_summary(res_url or url),
                            error_code="BROWSER_BLOCKED_CAPTCHA",
                            recoverable=True,
                            meta={**base_meta, "reason": "browser_blocked_captcha"},
                        )
                    else:
                        outcome = Outcome.failed(
                            summary or f"Falha ao executar '{command}' no navegador.",
                            error_code=error_code or "BROWSER_ACTION_FAILED",
                            recoverable=True,
                            meta=base_meta,
                        )
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.FAILED,
                        outcome=outcome,
                        metrics={
                            "command": command,
                            "remote_job_id": remote_job_id,
                        },
                    )

                untrusted_body = _build_untrusted_body(
                    command,
                    url=res_url,
                    title=title,
                    text=page_text,
                    summary=summary,
                    screenshot_b64=screenshot_b64,
                )
                wrapped_payload = wrap_untrusted("browser", untrusted_body)
                voice_summary = _build_voice_summary(
                    command,
                    summary=summary,
                    title=title,
                    url=res_url,
                )

                is_screenshot = command == "screenshot" or (
                    bool(screenshot_b64) and not page_text
                )
                artifact_meta: dict[str, Any] = {
                    "command": command,
                    "url": res_url,
                    "title": title,
                }
                if screenshot_b64:
                    artifact_meta["has_screenshot"] = True
                    artifact_meta["screenshot_b64"] = screenshot_b64

                artifact = Artifact(
                    kind="screenshot" if is_screenshot else "browser_page",
                    label=title or res_url or f"Browser ({command})",
                    uri=res_url or f"browser://{command}/{spec.job_id}",
                    metadata=artifact_meta,
                )

                _emit_progress("done", voice_summary, 100.0)
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=Outcome.done(
                        voice_summary=voice_summary,
                        untrusted_payload=wrapped_payload,
                        meta={
                            "command": command,
                            "url": res_url,
                            "title": title,
                            "remote_job_id": remote_job_id,
                        },
                    ),
                    artifacts=[artifact],
                    metrics={
                        "command": command,
                        "remote_job_id": remote_job_id,
                        "has_screenshot": bool(screenshot_b64),
                    },
                )

            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        "Ação no navegador cancelada.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                        meta={"command": command},
                    ),
                    metrics={"command": command, "cancelled": True},
                )
            except BrowserRpcError as exc:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.FAILED,
                    outcome=Outcome.failed(
                        f"Erro de RPC no navegador: {exc}",
                        error_code="BROWSER_RPC_ERROR",
                        recoverable=True,
                        meta={
                            "command": command,
                            "status_code": exc.status_code,
                        },
                    ),
                    metrics={"command": command},
                )

        task = asyncio.create_task(_execute(), name=f"browser_control:{spec.job_id}")
        self._runs[spec.job_id] = _BrowserRun(
            spec=spec,
            handle=handle,
            command=command,
            task=task,
            cancel_event=cancel_event,
            remote_job_id=spec.job_id,
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
        """Return current in-memory status snapshot of the browser job."""
        run = self._runs[handle.job_id]
        if run.task.cancelled():
            state = JobState.CANCELLED
        elif run.task.done():
            res = run.task.result()
            state = res.state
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
        """Request cooperative cancellation locally and on the browser container."""
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)

        run.cancel_event.set()
        remote_id = run.remote_job_id or handle.job_id
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                self.rpc_client.cancel_job(remote_id),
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
            message="Cancelamento solicitado ao BrowserControlAdapter.",
        )

    async def cancel_all_remote(self) -> None:
        """Cancel all local adapter runs and request remote cancel_all on the container."""
        for run in list(self._runs.values()):
            run.cancel_event.set()
            if not run.task.done():
                run.task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.rpc_client.cancel_all_jobs(), timeout=1.5)
        for run in list(self._runs.values()):
            if not run.task.done():
                with contextlib.suppress(asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    await asyncio.wait_for(asyncio.shield(run.task), timeout=0.3)

    async def result(self, handle: JobHandle) -> JobResult:
        """Await and return the final JobResult of the browser job."""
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
                    "Ação no navegador cancelada.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                    meta={"command": run.command},
                ),
                metrics={"command": run.command, "cancelled": True},
            )
