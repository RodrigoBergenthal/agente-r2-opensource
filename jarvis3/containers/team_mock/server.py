"""Stdlib-only mock HTTP server for Jarvis 3.0 external teams (P1.3).

Implements the standard REST contract from ``jarvis3/config/endpoints.yaml``
strictly bound to ``127.0.0.1`` with zero external dependencies and zero
hardcoded secrets.

CLI usage::

    py -m jarvis3.containers.team_mock.server --role hermes_squad --port 8780
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import signal
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

ALLOWED_DOC_EXTENSIONS = {".md", ".txt"}
BLOCKED_FILENAME_TOKENS = (
    ".env",
    "secret",
    "credential",
    "token",
    "id_rsa",
    "id_ed25519",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
)
MAX_DOC_BYTES = 256 * 1024  # 256 KiB safety cap

DEFAULT_ROLE_PORTS: dict[str, int] = {
    "hermes_squad": 8780,
    "openbot_builder": 8781,
    "docs_bot": 8782,
}


@dataclass
class _MockJob:
    external_ref: str
    job_id: str
    team: str
    intent: str
    prompt: str
    workspace_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    state: str = "running"  # running | done | failed | cancelled
    phase: str = "queued"
    message: str = "Job aceito."
    progress_pct: float = 0.0
    voice_summary: str = ""
    payload: str = ""
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    error_code: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event)
    created_at: float = field(default_factory=time.monotonic)


def _is_safe_doc_path(raw_path: str) -> tuple[bool, str, Path | None]:
    """Validate that ``raw_path`` points to a safe ``.md`` or ``.txt`` file."""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return False, "INVALID_PATH", None

    path = Path(cleaned)
    lower_name = path.name.lower()
    lower_full = cleaned.lower().replace("\\", "/")

    for token in BLOCKED_FILENAME_TOKENS:
        if token in lower_name or f"/{token}" in lower_full:
            return False, "BLOCKED_PATH", None

    if path.suffix.lower() not in ALLOWED_DOC_EXTENSIONS:
        return False, "BLOCKED_PATH", None

    try:
        resolved = path.resolve()
    except OSError:
        return False, "INVALID_PATH", None

    resolved_lower = resolved.name.lower()
    for token in BLOCKED_FILENAME_TOKENS:
        if token in resolved_lower:
            return False, "BLOCKED_PATH", None

    if resolved.suffix.lower() not in ALLOWED_DOC_EXTENSIONS:
        return False, "BLOCKED_PATH", None

    if not resolved.exists() or not resolved.is_file():
        return False, "FILE_NOT_FOUND", None

    return True, "", resolved


def _summarize_text(text: str, *, source_label: str = "texto recebido") -> tuple[str, str, dict[str, Any]]:
    """Produce a real concise summary from plain text or Markdown using stdlib only."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        summary = f"Nenhum conteúdo textual encontrado em {source_label}."
        return summary, summary, {"word_count": 0, "char_count": 0, "line_count": 0}

    raw_lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    clean_lines: list[str] = []
    for line in raw_lines:
        stripped = re.sub(r"^#{1,6}\s*", "", line)
        stripped = re.sub(r"^[-*•]\s+", "", stripped)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if stripped:
            clean_lines.append(stripped)

    joined = " ".join(clean_lines)
    words = joined.split()
    word_count = len(words)
    char_count = len(normalized)
    line_count = len(raw_lines)

    # Extract up to 2 leading sentences for voice_summary
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", joined) if s.strip()]
    lead = " ".join(sentences[:2]) if sentences else joined
    if len(lead) > 200:
        lead = lead[:197].rstrip() + "..."

    voice_summary = f"Resumo de {source_label} ({word_count} palavras): {lead}"
    if len(voice_summary) > 260:
        voice_summary = voice_summary[:257].rstrip() + "..."

    key_points = clean_lines[:5]
    bullet_block = "\n".join(f"- {pt}" for pt in key_points)
    excerpt = normalized[:800] + ("..." if len(normalized) > 800 else "")
    payload = (
        f"Fonte: {source_label}\n"
        f"Estatísticas: {word_count} palavras, {line_count} linhas, {char_count} caracteres.\n\n"
        f"Pontos principais:\n{bullet_block}\n\n"
        f"Trecho analisado:\n{excerpt}"
    )
    meta = {
        "word_count": word_count,
        "char_count": char_count,
        "line_count": line_count,
    }
    return voice_summary, payload, meta


class _TeamJobStore:
    """Thread-safe in-memory job store and simulator for a mock team."""

    def __init__(
        self,
        *,
        role: str,
        job_duration_s: float = 0.4,
        require_token_env: str | None = None,
        auth_header_name: str | None = None,
    ) -> None:
        self.role = role
        self.job_duration_s = max(0.01, float(job_duration_s))
        self.require_token_env = (require_token_env or "").strip() or None
        self.auth_header_name = (auth_header_name or "").strip() or None
        self._lock = threading.Lock()
        self._jobs: dict[str, _MockJob] = {}

    def check_auth(self, headers: Any) -> bool:
        """Validate auth header against the configured env var, if enabled."""
        if not self.require_token_env:
            return True

        expected = os.environ.get(self.require_token_env, "").strip()
        if not expected:
            return False

        candidates: list[str] = []
        if self.auth_header_name:
            val = headers.get(self.auth_header_name)
            if val:
                candidates.append(val.strip())
        else:
            auth_val = headers.get("Authorization")
            if auth_val:
                parts = auth_val.strip().split(None, 1)
                if len(parts) == 2 and parts[0].lower() == "bearer":
                    candidates.append(parts[1].strip())
                else:
                    candidates.append(auth_val.strip())
            for fallback_header in ("X-OpenBot-Key", "X-API-Key"):
                val = headers.get(fallback_header)
                if val:
                    candidates.append(val.strip())

        return any(hmac.compare_digest(cand, expected) for cand in candidates)

    def active_jobs_count(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j.state == "running")

    def create_job(self, body: dict[str, Any]) -> _MockJob:
        prefix = re.sub(r"[^a-z0-9]+", "_", self.role.lower()).strip("_")[:10] or "team"
        external_ref = f"{prefix}_{uuid.uuid4().hex[:8]}"
        job = _MockJob(
            external_ref=external_ref,
            job_id=str(body.get("job_id") or external_ref),
            team=str(body.get("team") or self.role),
            intent=str(body.get("intent") or "run"),
            prompt=str(body.get("prompt") or ""),
            workspace_id=str(body.get("workspace_id") or ""),
            metadata=dict(body.get("metadata") or {}) if isinstance(body.get("metadata"), dict) else {},
            state="running",
            phase="iniciando",
            message=f"{self.role} recebeu o job.",
            progress_pct=5.0,
        )
        with self._lock:
            self._jobs[external_ref] = job

        worker = threading.Thread(
            target=self._run_job,
            args=(job,),
            name=f"team-mock-{external_ref}",
            daemon=True,
        )
        worker.start()
        return job

    def get_job(self, external_ref: str) -> _MockJob | None:
        with self._lock:
            return self._jobs.get(external_ref)

    def cancel_job(self, external_ref: str) -> tuple[bool, _MockJob | None]:
        with self._lock:
            job = self._jobs.get(external_ref)
            if job is None:
                return False, None
            if job.state in {"done", "failed"}:
                return False, job
            job.cancel_event.set()
            job.state = "cancelled"
            job.phase = "cancelled"
            job.message = "Job cancelado pelo solicitante."
            job.error_code = "CANCELLED"
            job.voice_summary = f"Job de {self.role} cancelado."
            return True, job

    def cancel_all(self) -> None:
        with self._lock:
            for job in self._jobs.values():
                if job.state == "running":
                    job.cancel_event.set()
                    job.state = "cancelled"
                    job.phase = "cancelled"
                    job.message = "Servidor mock encerrado."
                    job.error_code = "CANCELLED"

    def _phases_for_role(self) -> list[tuple[str, str, float]]:
        if self.role == "hermes_squad":
            return [
                ("planejamento", "Hermes Squad analisando requisitos do projeto.", 25.0),
                ("construcao", "Hermes Squad gerando módulos e estrutura.", 65.0),
                ("verificacao", "Hermes Squad validando build e entregáveis.", 90.0),
            ]
        if self.role == "openbot_builder":
            return [
                ("arquitetura", "OpenBot Builder definindo arquitetura da solução.", 25.0),
                ("implementacao", "OpenBot Builder implementando componentes.", 65.0),
                ("empacotamento", "OpenBot Builder finalizando artefatos.", 90.0),
            ]
        if self.role == "docs_bot":
            return [
                ("leitura", "Docs Bot lendo conteúdo do documento.", 35.0),
                ("sintese", "Docs Bot sintetizando pontos principais.", 80.0),
            ]
        return [
            ("processamento", f"{self.role} executando tarefa.", 45.0),
            ("finalizacao", f"{self.role} consolidando saída.", 85.0),
        ]

    def _wait_step(self, job: _MockJob, duration_s: float) -> bool:
        """Sleep up to ``duration_s`` while waking immediately on cancel.

        Returns True if cancelled.
        """
        if job.cancel_event.is_set():
            return True
        return job.cancel_event.wait(timeout=max(0.005, duration_s))

    def _run_job(self, job: _MockJob) -> None:
        phases = self._phases_for_role()
        # Allow per-job duration override via metadata for tests, bounded safely
        raw_dur = job.metadata.get("mock_duration_s", self.job_duration_s)
        try:
            total_duration = max(0.01, min(30.0, float(raw_dur)))
        except (TypeError, ValueError):
            total_duration = self.job_duration_s

        step_s = total_duration / max(1, len(phases))

        for phase_name, msg, pct in phases:
            if job.cancel_event.is_set():
                self._mark_cancelled(job)
                return
            with self._lock:
                if job.state == "cancelled":
                    return
                job.phase = phase_name
                job.message = msg
                job.progress_pct = pct
            if self._wait_step(job, step_s):
                self._mark_cancelled(job)
                return

        if job.cancel_event.is_set():
            self._mark_cancelled(job)
            return

        if job.metadata.get("simulate_error"):
            err_code = str(job.metadata.get("simulate_error_code") or "SIMULATED_FAILURE")
            with self._lock:
                if job.state == "cancelled":
                    return
                job.state = "failed"
                job.phase = "failed"
                job.progress_pct = 100.0
                job.message = f"Falha simulada em {self.role}."
                job.error_code = err_code
                job.voice_summary = f"Falha ao executar job em {self.role}."
                job.payload = f"Erro simulado ({err_code}) para prompt: {job.prompt}"
            return

        if self.role == "docs_bot":
            self._finish_docs_bot(job)
        elif self.role == "openbot_builder":
            self._finish_builder(job, label="Build OpenBot", kind="build")
        else:
            self._finish_builder(job, label=f"Plano {self.role}", kind="plan")

    def _mark_cancelled(self, job: _MockJob) -> None:
        with self._lock:
            job.state = "cancelled"
            job.phase = "cancelled"
            job.message = "Job cancelado."
            job.error_code = "CANCELLED"
            if not job.voice_summary:
                job.voice_summary = f"Job de {self.role} cancelado."

    def _finish_docs_bot(self, job: _MockJob) -> None:
        raw_path = job.metadata.get("path")
        source_text = ""
        source_label = "texto recebido"
        source_uri = f"mock://docs_bot/{job.external_ref}/summary.md"

        if raw_path:
            ok, err_code, resolved = _is_safe_doc_path(str(raw_path))
            if not ok or resolved is None:
                with self._lock:
                    if job.state == "cancelled":
                        return
                    job.state = "failed"
                    job.phase = "failed"
                    job.progress_pct = 100.0
                    job.error_code = err_code
                    if err_code == "BLOCKED_PATH":
                        job.message = "Caminho bloqueado por política de segurança."
                        job.voice_summary = "Acesso bloqueado: apenas arquivos .md e .txt seguros são permitidos."
                    else:
                        job.message = "Arquivo não encontrado."
                        job.voice_summary = "Não encontrei o arquivo informado para leitura."
                    job.payload = job.message
                return

            try:
                data = resolved.read_bytes()[:MAX_DOC_BYTES]
                source_text = data.decode("utf-8", errors="replace")
                source_label = resolved.name
                source_uri = resolved.as_uri()
            except OSError as exc:
                with self._lock:
                    if job.state == "cancelled":
                        return
                    job.state = "failed"
                    job.phase = "failed"
                    job.progress_pct = 100.0
                    job.error_code = "READ_ERROR"
                    job.message = f"Erro ao ler arquivo: {exc}"
                    job.voice_summary = "Não foi possível ler o arquivo solicitado."
                    job.payload = job.message
                return
        else:
            source_text = str(job.metadata.get("text") or job.prompt or "")

        voice_summary, payload, stats = _summarize_text(source_text, source_label=source_label)
        artifact = {
            "kind": "doc_summary",
            "label": f"Resumo ({source_label})",
            "uri": source_uri,
            "metadata": {
                "role": self.role,
                "intent": job.intent,
                **stats,
            },
        }
        with self._lock:
            if job.state == "cancelled":
                return
            job.state = "done"
            job.phase = "done"
            job.progress_pct = 100.0
            job.message = "Resumo concluído."
            job.voice_summary = voice_summary
            job.payload = payload
            job.artifacts = [artifact]
            job.error_code = ""

    def _finish_builder(self, job: _MockJob, *, label: str, kind: str) -> None:
        prompt_excerpt = (job.prompt.strip() or "tarefa solicitada")[:120]
        voice_summary = f"{self.role} concluiu a tarefa ({job.intent}): {prompt_excerpt}."
        if len(voice_summary) > 220:
            voice_summary = voice_summary[:217].rstrip() + "..."

        payload = (
            f"[{self.role}] Execução simulada concluída.\n"
            f"- job_id: {job.job_id}\n"
            f"- external_ref: {job.external_ref}\n"
            f"- intent: {job.intent}\n"
            f"- workspace_id: {job.workspace_id or 'default'}\n"
            f"- prompt: {job.prompt}\n"
        )
        artifact = {
            "kind": kind,
            "label": label,
            "uri": f"mock://{self.role}/{job.external_ref}/output.md",
            "metadata": {
                "role": self.role,
                "intent": job.intent,
                "workspace_id": job.workspace_id,
            },
        }
        with self._lock:
            if job.state == "cancelled":
                return
            job.state = "done"
            job.phase = "done"
            job.progress_pct = 100.0
            job.message = f"{self.role} finalizou o job."
            job.voice_summary = voice_summary
            job.payload = payload
            job.artifacts = [artifact]
            job.error_code = ""


def _make_handler(store: _TeamJobStore) -> type[BaseHTTPRequestHandler]:
    class _TeamMockHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Silence default stderr spam during in-process tests; CLI logs explicitly.
            return

        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> tuple[bool, dict[str, Any]]:
            length_hdr = self.headers.get("Content-Length", "0")
            try:
                length = int(length_hdr)
            except ValueError:
                return False, {}
            if length <= 0:
                return True, {}
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return False, {}
            if not isinstance(parsed, dict):
                return False, {}
            return True, parsed

        def _require_auth(self) -> bool:
            if store.check_auth(self.headers):
                return True
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "unauthorized", "error_code": "UNAUTHORIZED"},
            )
            return False

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"

            if path == "/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "healthy",
                        "team": store.role,
                        "active_jobs": store.active_jobs_count(),
                    },
                )
                return

            if not self._require_auth():
                return

            parts = [unquote(p) for p in path.split("/") if p]
            # GET /v1/jobs/{external_ref}
            if len(parts) == 3 and parts[0] == "v1" and parts[1] == "jobs":
                ext_ref = parts[2]
                job = store.get_job(ext_ref)
                if job is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "job_not_found", "error_code": "NOT_FOUND"},
                    )
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "external_ref": job.external_ref,
                        "state": job.state,
                        "phase": job.phase,
                        "message": job.message,
                        "progress_pct": float(job.progress_pct),
                    },
                )
                return

            # GET /v1/jobs/{external_ref}/result
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "jobs" and parts[3] == "result":
                ext_ref = parts[2]
                job = store.get_job(ext_ref)
                if job is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "job_not_found", "error_code": "NOT_FOUND"},
                    )
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "external_ref": job.external_ref,
                        "state": job.state,
                        "voice_summary": job.voice_summary,
                        "payload": job.payload,
                        "artifacts": list(job.artifacts),
                        "error_code": job.error_code,
                    },
                )
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "not_found", "error_code": "NOT_FOUND"},
            )

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"

            if not self._require_auth():
                return

            # POST /v1/jobs
            if path == "/v1/jobs":
                ok, payload = self._read_json_body()
                if not ok:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "invalid_json", "error_code": "BAD_REQUEST"},
                    )
                    return
                job = store.create_job(payload)
                self._send_json(
                    HTTPStatus.ACCEPTED,
                    {
                        "external_ref": job.external_ref,
                        "state": job.state,
                    },
                )
                return

            parts = [unquote(p) for p in path.split("/") if p]
            # POST /v1/jobs/{external_ref}/cancel
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "jobs" and parts[3] == "cancel":
                ext_ref = parts[2]
                accepted, job = store.cancel_job(ext_ref)
                if job is None:
                    self._send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": "job_not_found", "error_code": "NOT_FOUND"},
                    )
                    return
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "external_ref": job.external_ref,
                        "accepted": accepted,
                        "message": "cancelado" if accepted else "job já finalizado",
                    },
                )
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": "not_found", "error_code": "NOT_FOUND"},
            )

    return _TeamMockHandler


class TeamMockServer:
    """In-process and standalone mock HTTP server for external Jarvis 3.0 teams.

    Always binds strictly to ``127.0.0.1``. Supports context manager usage::

        with TeamMockServer(role="hermes_squad", port=0, job_duration_s=0.15) as srv:
            print(srv.base_url)
    """

    def __init__(
        self,
        role: str = "hermes_squad",
        host: str = "127.0.0.1",
        port: int = 0,
        job_duration_s: float = 0.15,
        *,
        require_token_env: str | None = None,
        auth_header_name: str | None = None,
    ) -> None:
        if host != "127.0.0.1":
            raise ValueError("TeamMockServer exige bind estrito em 127.0.0.1.")
        self.role = role
        self.host = host
        self._requested_port = int(port)
        self.port: int = self._requested_port
        self.job_duration_s = float(job_duration_s)
        self.require_token_env = require_token_env
        self.auth_header_name = auth_header_name

        self._store = _TeamJobStore(
            role=self.role,
            job_duration_s=self.job_duration_s,
            require_token_env=self.require_token_env,
            auth_header_name=self.auth_header_name,
        )
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> TeamMockServer:
        if self._httpd is not None:
            return self
        handler_cls = _make_handler(self._store)
        httpd = ThreadingHTTPServer((self.host, self._requested_port), handler_cls)
        httpd.daemon_threads = True
        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            name=f"team-mock-server-{self.role}-{self.port}",
            daemon=True,
        )
        self._thread = thread
        thread.start()
        return self

    def stop(self) -> None:
        self._store.cancel_all()
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            finally:
                httpd.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def __enter__(self) -> TeamMockServer:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="py -m jarvis3.containers.team_mock.server",
        description="Servidor HTTP mock (100% stdlib) para equipes externas do Jarvis 3.0.",
    )
    parser.add_argument(
        "--role",
        default="hermes_squad",
        help="Papel da equipe simulada (hermes_squad, openbot_builder, docs_bot).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Endereço de bind (estritamente 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Porta TCP local (default: 8780 hermes_squad, 8781 openbot_builder, 8782 docs_bot).",
    )
    parser.add_argument(
        "--job-duration-s",
        type=float,
        default=0.4,
        help="Duração simulada de cada job em segundos (default: 0.4).",
    )
    parser.add_argument(
        "--require-token-env",
        default=None,
        help="Nome da variável de ambiente com token esperado para autenticar /v1/jobs.",
    )
    parser.add_argument(
        "--auth-header-name",
        default=None,
        help="Header HTTP específico para o token (ex.: X-OpenBot-Key). Padrão: Authorization Bearer.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    port = args.port if args.port is not None else DEFAULT_ROLE_PORTS.get(args.role, 8780)
    srv = TeamMockServer(
        role=args.role,
        host=args.host,
        port=port,
        job_duration_s=args.job_duration_s,
        require_token_env=args.require_token_env,
        auth_header_name=args.auth_header_name,
    )
    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_sig)

    srv.start()
    auth_info = f"auth={args.require_token_env}" if args.require_token_env else "auth=none"
    print(
        f"[team_mock] role={srv.role} listening on {srv.base_url} "
        f"(job_duration_s={srv.job_duration_s}, {auth_info})",
        flush=True,
    )
    try:
        while not stop_event.is_set():
            stop_event.wait(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.stop()
        print(f"[team_mock] role={srv.role} stopped.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
