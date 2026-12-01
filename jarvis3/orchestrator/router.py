"""Companion vs Foreman OrchestratorRouter for Jarvis 3.0.

Classifies voice utterances for fast local handling (barge-in stop, manual
audio profile switch, job status query, job cancellation) and dispatches
long-running tool calls non-blockingly through JobRuntime (< 200 ms).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
import re
import time
import unicodedata
from typing import TYPE_CHECKING, Any, Literal

from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.outcome import Outcome, done, failed, started

if TYPE_CHECKING:
    from jarvis3.jobs.contracts import JobSpec
    from jarvis3.jobs.runtime import JobRuntime
    from jarvis3.ledger.store import SessionLedger
    from jarvis3.orchestrator.confirm_policy import ConfirmPolicy

Mode = Literal["companion", "foreman"]
ActionKind = Literal[
    "companion",
    "stop_speaking",
    "switch_audio_profile",
    "status_query",
    "cancel_job",
    "dispatch_job",
    "confirm_reply",
]

_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")

_STOP_EXACT: frozenset[str] = frozenset(
    {
        "para",
        "pare",
        "para ai",
        "para por favor",
        "para de falar",
        "chega",
        "silencio",
        "cala a boca",
        "stop",
        "interrompe",
        "interromper",
    }
)

_SPEAKERS_PATTERNS: tuple[str, ...] = (
    "muda para caixa de som",
    "mudar para caixa de som",
    "troca para caixa de som",
    "trocar para caixa de som",
    "modo caixa de som",
    "usar caixa de som",
    "usar caixas de som",
    "para caixa de som",
    "para caixas de som",
    "usar speakers",
    "modo speakers",
    "muda para speakers",
    "mudar para speakers",
    "troca para speakers",
    "trocar para speakers",
    "perfil speakers",
    "para speakers",
)

_HEADSET_PATTERNS: tuple[str, ...] = (
    "muda para notebook",
    "mudar para notebook",
    "troca para notebook",
    "trocar para notebook",
    "modo notebook",
    "usar notebook",
    "perfil notebook",
    "perfil notebook_headset",
    "modo headset",
    "muda para headset",
    "mudar para headset",
    "troca para headset",
    "usar headset",
    "usar fone",
    "usar fones",
    "muda para fone",
    "mudar para fone",
    "modo fone",
)

_CANCEL_ALL_PATTERNS: tuple[str, ...] = (
    "cancela tudo",
    "cancelar tudo",
    "cancela todos",
    "cancelar todos",
    "cancela todas",
    "cancelar todas",
    "para todas",
    "parar todas",
    "para tudo",
    "parar tudo",
    "limpa a fila",
    "limpar a fila",
    "para todos os jobs",
    "parar todos os jobs",
    "cancela todas as tarefas",
    "cancelar todas as tarefas",
)

_LEADING_FILLERS: tuple[str, ...] = (
    "ei jarvis ",
    "oi jarvis ",
    "jarvis ",
    "ei r2 ",
    "oi r2 ",
    "r2 ",
    "e ai ",
)

_CANCEL_LATEST_EXACT: frozenset[str] = frozenset(
    {
        "cancela",
        "cancelar",
        "cancela isso",
        "cancelar isso",
        "cancela por favor",
        "cancelar por favor",
        "cancela agora",
        "cancelar agora",
        "cancela ai",
        "aborta",
        "abortar",
    }
)

_CANCEL_LATEST_PATTERNS: tuple[str, ...] = (
    "para o job",
    "parar o job",
    "cancela o job",
    "cancelar o job",
    "cancela a tarefa",
    "cancelar a tarefa",
    "cancela esse job",
    "cancela essa tarefa",
    "cancela o ultimo job",
    "cancela a ultima tarefa",
    "aborta o job",
    "abortar o job",
)

_STATUS_EXACT: frozenset[str] = frozenset(
    {
        "como vai",
        "terminou",
        "ja terminou",
        "achou",
        "ja achou",
        "encontrou",
        "ja encontrou",
        "status",
        "acabou",
        "ja acabou",
        "qual o status",
        "qual e o status",
        "ver status",
        "mostra o status",
        "mostrar status",
        "me diz o status",
    }
)

_STATUS_PATTERNS: tuple[str, ...] = (
    "status dos jobs",
    "status do job",
    "status das tarefas",
    "status da tarefa",
    "qual o status dos jobs",
    "qual o status do job",
    "qual o status das tarefas",
    "qual o status da tarefa",
    "como esta o job",
    "como estao os jobs",
    "como tao os jobs",
    "como esta a tarefa",
    "como estao as tarefas",
    "como vai o job",
    "como vao os jobs",
    "como vai a tarefa",
    "como vao as tarefas",
    "qual o andamento",
    "andamento do job",
    "andamento dos jobs",
    "andamento da tarefa",
    "andamento das tarefas",
    "o job terminou",
    "a tarefa terminou",
    "o job acabou",
    "a tarefa acabou",
)

_TOOL_TO_TEAM: dict[str, str] = {
    "code_agent": "code_repo",
    "code_repo": "code_repo",
    "code": "code_repo",
    "web_research": "web_research",
    "research": "web_research",
    "web_search": "web_research",
    "colab": "remote_compute",
    "remote_compute": "remote_compute",
    "build_app": "build_app",
    "hermes": "build_app",
    "hermes_squad": "build_app",
    "openbot": "build_app",
    "openbot_builder": "build_app",
    "read_docs": "read_docs",
    "docs_bot": "read_docs",
    "home_automation": "home_automation",
    "agent_desktop": "agent_desktop",
    "drive_sync": "drive_sync",
    "google_drive": "drive_sync",
    "calendar": "calendar_sync",
    "agenda": "calendar_sync",
    "google_calendar": "calendar_sync",
    "calendar_sync": "calendar_sync",
    "browser_control": "browser_control",
    "browser": "browser_control",
    "mock": "mock",
    "mock_job": "mock",
    "mock_adapter": "mock",
}

_STATUS_TOOLS: frozenset[str] = frozenset(
    {"status", "job_status", "jobs_status", "get_job_status"}
)
_CANCEL_TOOLS: frozenset[str] = frozenset(
    {"cancel", "job_cancel", "cancel_job"}
)
_PROJECT_TOOLS: frozenset[str] = frozenset(
    {"project_context"}
)
_MEMORY_TOOLS: frozenset[str] = frozenset(
    {"profile_memory"}
)

# Longest first: the matched prefix is stripped to get the research topic.
_EXPLICIT_RESEARCH_PREFIXES: tuple[str, ...] = (
    "faz uma pesquisa sobre",
    "faca uma pesquisa sobre",
    "faz uma pesquisa",
    "faca uma pesquisa",
    "da uma pesquisada sobre",
    "da uma pesquisada",
    "pesquisa na internet sobre",
    "pesquisa na internet",
    "procura na internet sobre",
    "procura na internet",
    "busca na internet sobre",
    "busca na internet",
    "pesquisa sobre",
    "pesquise sobre",
    "pesquisar sobre",
    "pesquisa ai",
    "pesquisa pra mim",
    "pesquisa",
    "pesquise",
    "pesquisar",
)
_RESEARCH_TOPIC_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "o", "as", "os", "um", "uma", "de", "do", "da", "dos", "das", "e",
        "em", "no", "na", "nos", "nas", "pra", "para", "por", "com", "que", "se",
        "isso", "isto", "esse", "essa", "este", "esta", "aquilo", "ai", "aqui",
        "mim", "me", "direito", "melhor", "denovo", "novo", "fundo", "profunda",
        "profundo", "favor", "jogo", "coisa", "assunto", "tema", "sobre", "ele", "ela",
    }
)
_RESEARCH_DEDUPE_WINDOW_S = 20.0


def _normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    no_punct = _PUNCT_RE.sub(" ", stripped.lower())
    return _SPACE_RE.sub(" ", no_punct).strip()


def _strip_leading_filler(norm: str) -> str:
    result = norm
    for prefix in _LEADING_FILLERS:
        if result.startswith(prefix):
            result = result[len(prefix) :].strip()
    return result


def _matches_phrase(norm: str, phrases: tuple[str, ...]) -> bool:
    for phrase in phrases:
        if norm == phrase:
            return True
        if f" {phrase} " in f" {norm} ":
            return True
    return False


def _matches_cancel_latest(norm: str) -> bool:
    stripped = _strip_leading_filler(norm)
    if stripped in _CANCEL_LATEST_EXACT:
        return True
    return _matches_phrase(norm, _CANCEL_LATEST_PATTERNS)


def _matches_status_query(norm: str) -> bool:
    stripped = _strip_leading_filler(norm)
    if stripped in _STATUS_EXACT:
        return True
    return _matches_phrase(norm, _STATUS_PATTERNS)


def extract_explicit_research_topic(text: str) -> str:
    """Return the topic of "pesquisa <assunto>" or "" when the request is vague.

    Vague requests ("pesquisa aí", "pesquisa direito", "pesquisa esse jogo") depend
    on conversation context, so Live keeps deciding the query for them.
    """
    norm = _strip_leading_filler(_normalize(text))
    for wake in ("r2 ", "e2 ", "ei ", "o "):
        if norm.startswith(wake):
            norm = norm[len(wake) :].strip()
    topic = ""
    for prefix in _EXPLICIT_RESEARCH_PREFIXES:
        if norm == prefix or norm.startswith(f"{prefix} "):
            topic = norm[len(prefix) :].strip()
            break
    if not topic:
        return ""
    meaningful = [w for w in topic.split() if w not in _RESEARCH_TOPIC_STOPWORDS and len(w) > 1]
    if len(meaningful) < 2:
        return ""
    return topic


@dataclass
class RouteAction:
    """Routing decision produced by OrchestratorRouter.classify_utterance()."""

    kind: ActionKind
    mode: Mode
    profile: str = ""
    reply_text: str = ""
    job_spec: JobSpec | None = None
    cancel_target: str = ""


class OrchestratorRouter:
    """Routes voice utterances and dispatches tool calls without blocking the Live loop."""

    def __init__(
        self,
        *,
        job_runtime: JobRuntime,
        narrator: Narrator,
        ledger: SessionLedger | None = None,
        project_manager: Any = None,
        confirm_policy: ConfirmPolicy | None = None,
        conversation_memory: Any = None,
        on_memory_changed: Callable[[list[str]], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._job_runtime = job_runtime
        self._narrator = narrator
        self._ledger = ledger
        self._project_manager = project_manager
        self._confirm_policy = confirm_policy
        self._conversation_memory = conversation_memory
        self._on_memory_changed = on_memory_changed
        self._clock = clock
        # (started_at, job_id, origin) where origin is "local" or "live".
        self._recent_research: list[tuple[float, str, str]] = []

    def _recent_research_job(self, origin: str) -> str:
        now = self._clock()
        self._recent_research = [
            r for r in self._recent_research if now - r[0] <= _RESEARCH_DEDUPE_WINDOW_S
        ]
        for _ts, job_id, rec_origin in reversed(self._recent_research):
            if rec_origin == origin:
                return job_id
        return ""

    async def maybe_start_explicit_research(self, text: str) -> Outcome | None:
        """Start web_research deep for "pesquisa <assunto>" without waiting for Live.

        Live hears the same audio and may call web_research too; whichever comes
        second inside the dedupe window reuses the first job.
        """
        topic = extract_explicit_research_topic(text)
        if not topic or self._recent_research_job("live"):
            return None
        outcome = await self.dispatch_tool_call(
            "web_research",
            {"mode": "search", "query": topic, "depth": "deep", "source": "voice_local"},
        )
        if self._ledger is not None:
            with contextlib.suppress(Exception):
                self._ledger.append(
                    "local_research_trigger",
                    {"query": topic, "status": outcome.status, "job_id": outcome.meta.get("job_id", "")},
                )
        return outcome

    def classify_utterance(
        self,
        text: str,
        *,
        jarvis_speaking: bool = False,
    ) -> RouteAction:
        """Classify a user utterance into a fast local action or companion conversation."""
        norm = _normalize(text)
        if not norm:
            return RouteAction(kind="companion", mode="companion")

        # 1. Immediate stop command while Jarvis is speaking (barge-in).
        if jarvis_speaking and (
            norm in _STOP_EXACT
            or norm.startswith("para de falar")
            or norm.startswith("silencio")
            or norm.startswith("chega")
        ):
            return RouteAction(kind="stop_speaking", mode="companion")

        # 2. Manual audio profile switch (no auto-switching).
        if _matches_phrase(norm, _SPEAKERS_PATTERNS):
            return RouteAction(
                kind="switch_audio_profile",
                mode="foreman",
                profile="speakers",
                reply_text="Perfil de áudio alterado para caixa de som.",
            )
        if _matches_phrase(norm, _HEADSET_PATTERNS):
            return RouteAction(
                kind="switch_audio_profile",
                mode="foreman",
                profile="notebook_headset",
                reply_text="Perfil de áudio alterado para notebook e headset.",
            )

        # 3. Job cancellation (check "all" before "latest").
        if _matches_phrase(norm, _CANCEL_ALL_PATTERNS):
            return RouteAction(
                kind="cancel_job",
                mode="foreman",
                cancel_target="all",
            )
        if _matches_cancel_latest(norm):
            return RouteAction(
                kind="cancel_job",
                mode="foreman",
                cancel_target="latest",
            )

        # 4. Synchronous job status query (marks terminal jobs announced).
        if _matches_status_query(norm):
            return RouteAction(
                kind="status_query",
                mode="foreman",
                reply_text=self._narrator.format_status_answer(),
            )

        # 5. Pending Level 1 voice confirmation reply ("Pode.", "Pode continuar.").
        if self._confirm_policy is not None:
            from jarvis3.orchestrator.confirm_policy import classify_voice_reply

            pending = self._confirm_policy.get_latest_active_voice_pending()
            decision = classify_voice_reply(text)
            if pending is not None and decision is not None:
                return RouteAction(
                    kind="confirm_reply",
                    mode="foreman",
                    reply_text="approve" if decision else "deny",
                )

        # 6. Default free-flowing companion conversation.
        return RouteAction(kind="companion", mode="companion")

    async def dispatch_tool_call(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
    ) -> Outcome:
        """Dispatch a tool call fast: status/cancel inline, jobs asynchronously via JobRuntime."""
        clean_name = (tool_name or "").strip().lower()
        params = dict(args or {})

        if clean_name in _STATUS_TOOLS:
            return self._handle_status_tool(params)

        if clean_name in _CANCEL_TOOLS:
            return await self._handle_cancel_tool(params)

        if clean_name in _PROJECT_TOOLS:
            return self._handle_project_context_tool(params)

        if clean_name in _MEMORY_TOOLS:
            return self._handle_profile_memory_tool(params)

        if clean_name == "dispatch_team":
            raw_team = str(params.get("team") or "").strip()
            team = _TOOL_TO_TEAM.get(raw_team.lower(), raw_team) if raw_team else ""
        else:
            raw_team = str(params.get("team") or "").strip()
            if raw_team:
                team = _TOOL_TO_TEAM.get(raw_team.lower(), raw_team)
            else:
                team = str(_TOOL_TO_TEAM.get(clean_name) or clean_name).strip()
        if not team:
            return failed(
                "Nome da ferramenta ou equipe não informado.",
                error_code="INVALID_TOOL_NAME",
                recoverable=True,
            )

        intent = str(params.get("intent") or params.get("mode") or "run").strip() or "run"
        prompt = str(
            params.get("prompt")
            or params.get("query")
            or params.get("task")
            or params.get("instruction")
            or ""
        ).strip()

        # Promote Live tool args into metadata so adapters see command/app/ref/etc.
        metadata: dict[str, Any] = {}
        if isinstance(params.get("metadata"), dict):
            metadata.update(params["metadata"])
        _META_KEYS = (
            "command",
            "action",
            "instruction",
            "app",
            "window_id",
            "ref",
            "text",
            "keys",
            "value",
            "confirmed",
            "depth",
            "workspace",
            "filename",
            "subfolder",
            "url",
            "selector",
            "path",
            "time_min",
            "time_max",
            "day",
            "summary",
            "start",
            "end",
            "location",
            "description",
            "max_results",
            "calendar_id",
            "timezone",
        )
        for key in _META_KEYS:
            if key in params and params[key] is not None and key not in metadata:
                metadata[key] = params[key]

        if team == "browser_control" and metadata.get("command"):
            cmd = str(metadata["command"]).strip().lower()
            if cmd:
                intent = cmd

        if team == "calendar_sync" and metadata.get("command"):
            cmd = str(metadata["command"]).strip().lower()
            if cmd:
                intent = cmd

        if team == "agent_desktop" or clean_name == "agent_desktop":
            from jarvis3.adapters.agent_desktop import (
                AGENT_DESKTOP_COMMANDS,
                infer_desktop_command,
            )

            command = str(metadata.get("command") or params.get("command") or "").strip().lower()
            if command not in AGENT_DESKTOP_COMMANDS:
                command = infer_desktop_command(
                    " ".join(
                        part
                        for part in (command, intent, prompt, str(params.get("instruction") or ""))
                        if part and part != "run"
                    )
                )
            if command in AGENT_DESKTOP_COMMANDS:
                metadata["command"] = command
                intent = command
            if not prompt and params.get("instruction"):
                prompt = str(params["instruction"]).strip()

        spec_kwargs: dict[str, Any] = {
            "team": team,
            "intent": intent,
            "prompt": prompt,
        }
        if params.get("job_id"):
            spec_kwargs["job_id"] = str(params["job_id"])
        if "workspace_id" in params and params["workspace_id"] is not None:
            spec_kwargs["workspace_id"] = str(params["workspace_id"])
        if "workspace_path" in params and params["workspace_path"] is not None:
            spec_kwargs["workspace_path"] = str(params["workspace_path"])
        if "read_only" in params and params["read_only"] is not None:
            spec_kwargs["read_only"] = bool(params["read_only"])
        if "workspace_lock" in params and params["workspace_lock"] is not None:
            spec_kwargs["workspace_lock"] = str(params["workspace_lock"])
        if "resource_locks" in params and isinstance(params["resource_locks"], list):
            spec_kwargs["resource_locks"] = [str(k) for k in params["resource_locks"]]
        if "risk_level" in params and params["risk_level"] is not None:
            spec_kwargs["risk_level"] = int(params["risk_level"])
        if "notify" in params and params["notify"] is not None:
            spec_kwargs["notify"] = str(params["notify"])
        if "timeout_s" in params and params["timeout_s"] is not None:
            spec_kwargs["timeout_s"] = float(params["timeout_s"])
        if "cancel_grace_s" in params and params["cancel_grace_s"] is not None:
            spec_kwargs["cancel_grace_s"] = float(params["cancel_grace_s"])
        if metadata:
            spec_kwargs["metadata"] = metadata

        from jarvis3.jobs.contracts import JobSpec
        from jarvis3.jobs.registry import AdapterUnavailableError, TeamNotFoundError

        spec = JobSpec(**spec_kwargs)

        if "risk_level" not in params or params["risk_level"] is None:
            spec.risk_level = self._resolve_risk_level(team, intent, default=spec.risk_level)

        if self._confirm_policy is not None and not self._is_confirmed_param(params):
            confirm_level = self._confirm_policy.needs_confirmation(spec.risk_level)
            if confirm_level == 1:
                summary = (
                    f"executar {intent} em {team}: {prompt}"
                    if prompt
                    else f"executar {intent} em {team}"
                )
                stored_args = dict(params)
                stored_args.setdefault("intent", intent)
                stored_args.setdefault("mode", intent)
                stored_args.setdefault("prompt", prompt)
                stored_args.setdefault("team", team)
                stored_args["job_id"] = spec.job_id

                # Live often re-calls without confirmed=True after the user said
                # "Pode" / "Pode continuar". Treat pending + affirm as approval.
                pending = self._confirm_policy.get_latest_active_voice_pending()
                if pending is not None and self._confirm_policy.last_user_affirmed():
                    self._confirm_policy.mark_resolved(
                        pending, approved=True, reason="voice_affirmed_on_retry"
                    )
                    resume_args = dict(pending.tool_args or stored_args)
                    resume_args["confirmed"] = True
                    resume_args["job_id"] = pending.job_id or spec.job_id
                    return await self.dispatch_tool_call(
                        pending.tool_name or clean_name or team,
                        resume_args,
                    )

                fulfilled = self._confirm_policy.find_recent_fulfilled(
                    tool_name=clean_name or team,
                    prompt=prompt,
                    job_id=str(params.get("job_id") or ""),
                )
                if fulfilled is not None:
                    snaps = self._job_runtime.status(fulfilled.job_id)
                    if snaps:
                        snap = snaps[0]
                        return started(
                            snap.last_message
                            or f"Tarefa {snap.job_id} já está {snap.state.value}.",
                            meta={
                                "job_id": snap.job_id,
                                "team": snap.team,
                                "adapter": snap.adapter_name,
                                "state": snap.state.value,
                                "deduped": True,
                            },
                        )

                return self._confirm_policy.request_voice_confirm(
                    job_id=spec.job_id,
                    summary=summary,
                    source=str(params.get("source") or "voice"),
                    tool_name=clean_name or team,
                    tool_args=stored_args,
                )
            if confirm_level >= 2:
                summary = (
                    f"executar {intent} em {team}: {prompt}"
                    if prompt
                    else f"executar {intent} em {team}"
                )
                stored_args = dict(params)
                stored_args.setdefault("intent", intent)
                stored_args.setdefault("mode", intent)
                stored_args.setdefault("prompt", prompt)
                stored_args.setdefault("team", team)
                stored_args["job_id"] = spec.job_id
                approved = await self._confirm_policy.request_hud_confirm(
                    job_id=spec.job_id,
                    summary=summary,
                    source=str(params.get("source") or "voice"),
                    tool_name=clean_name or team,
                    tool_args=stored_args,
                )
                if not approved:
                    return failed(
                        "Ação não confirmada no HUD.",
                        error_code="CONFIRM_DENIED",
                        recoverable=True,
                        meta={"job_id": spec.job_id, "level": confirm_level},
                    )
                metadata["confirmed"] = True
                spec.metadata["confirmed"] = True

        # Idempotent start: Live/HUD may retry the same confirmed job_id.
        existing = self._job_runtime.status(spec.job_id)
        if existing:
            snap = existing[0]
            if not snap.state.is_terminal:
                return started(
                    snap.last_message
                    or f"Tarefa {snap.job_id} já está {snap.state.value}.",
                    meta={
                        "job_id": snap.job_id,
                        "team": snap.team,
                        "adapter": snap.adapter_name,
                        "state": snap.state.value,
                        "deduped": True,
                    },
                )

        research_origin = ""
        if team == "web_research":
            research_origin = "local" if params.get("source") == "voice_local" else "live"
            if research_origin == "live":
                local_job = self._recent_research_job("local")
                local_snaps = self._job_runtime.status(local_job) if local_job else []
                if local_snaps:
                    snap = local_snaps[0]
                    return started(
                        "Já estou pesquisando isso; aviso quando terminar."
                        if not snap.state.is_terminal
                        else "Essa pesquisa já terminou; o resultado vem no aviso.",
                        meta={
                            "job_id": snap.job_id,
                            "team": snap.team,
                            "adapter": snap.adapter_name,
                            "state": snap.state.value,
                            "deduped": True,
                        },
                    )

        if team == "browser_control" and intent in {"open_url", "navigate"}:
            for snap in self._job_runtime.status("all"):
                if (
                    snap.team == "browser_control"
                    and snap.job_id != spec.job_id
                    and not snap.state.is_terminal
                ):
                    with contextlib.suppress(Exception):
                        await self._job_runtime.cancel(
                            target=snap.job_id,
                            reason="superseded_by_new_open_url",
                        )

        try:
            handle = await self._job_runtime.start(spec)
        except TeamNotFoundError as exc:
            return failed(
                f"Equipe ou ferramenta '{team}' não está registrada.",
                error_code="TEAM_NOT_FOUND",
                recoverable=True,
                meta={"team": team, "detail": str(exc)},
            )
        except AdapterUnavailableError as exc:
            return failed(
                f"Nenhum adapter disponível para '{team}' no momento.",
                error_code="ADAPTER_UNAVAILABLE",
                recoverable=True,
                meta={"team": team, "reasons": dict(exc.reasons)},
            )

        if research_origin:
            self._recent_research.append((self._clock(), handle.job_id, research_origin))

        if self._confirm_policy is not None and self._is_confirmed_param(params):
            self._confirm_policy.remember_fulfilled(
                job_id=handle.job_id,
                tool_name=clean_name or team,
                prompt=prompt,
            )

        summary = (
            handle.outcome.voice_summary
            if handle.outcome is not None and handle.outcome.voice_summary
            else f"Tarefa {handle.job_id} iniciada em {team}."
        )
        return started(
            summary,
            meta={
                "job_id": handle.job_id,
                "team": team,
                "adapter": handle.adapter_name,
                "state": handle.state.value,
            },
        )

    @staticmethod
    def _is_confirmed_param(params: dict[str, Any]) -> bool:
        raw = params.get("confirmed")
        if isinstance(raw, bool):
            return raw
        if raw is None:
            return False
        return str(raw).strip().lower() in {
            "1",
            "true",
            "yes",
            "y",
            "sim",
            "ok",
            "confirm",
        }

    async def handle_voice_confirm_reply(self, text: str) -> Outcome | None:
        """Resolve a pending Level 1 confirm from a spoken reply and re-dispatch if approved."""
        if self._confirm_policy is None:
            return None
        resolved = self._confirm_policy.resolve_voice_reply(text)
        if resolved is None:
            return None
        pending, approved = resolved
        if not approved:
            return done(
                "Ok, cancelei a edição.",
                meta={
                    "job_id": pending.job_id,
                    "request_id": pending.request_id,
                    "approved": False,
                },
            )
        return await self._redispatch_confirmed(pending)

    async def resume_confirm(
        self,
        request_id: str,
        approved: bool,
    ) -> Outcome:
        """Resume (or cancel) a pending confirm from the HUD banner.

        Level 2 confirms only resolve the awaiting ``request_hud_confirm`` future
        (the original dispatch continues). Level 1 voice confirms re-dispatch the
        stored tool call with ``confirmed=True``.
        """
        if self._confirm_policy is None:
            return failed(
                "Política de confirmação indisponível.",
                error_code="CONFIRM_UNAVAILABLE",
                recoverable=True,
            )
        existing = self._confirm_policy.get_pending(request_id)
        pending = self._confirm_policy.resolve_request(
            request_id,
            approved,
            reason="hud_approved" if approved else "hud_denied",
        )
        if pending is None:
            return failed(
                f"Confirmação {request_id} não está pendente.",
                error_code="CONFIRM_NOT_FOUND",
                recoverable=True,
                meta={"request_id": request_id},
            )
        if not approved:
            return done(
                "Ok, cancelei a edição.",
                meta={
                    "job_id": pending.job_id,
                    "request_id": pending.request_id,
                    "approved": False,
                },
            )
        # Level 2: request_hud_confirm is awaiting the future we just resolved.
        if (existing is not None and existing.level >= 2) or pending.level >= 2:
            return done(
                "Confirmação HUD registrada.",
                meta={
                    "job_id": pending.job_id,
                    "request_id": pending.request_id,
                    "approved": True,
                    "level": pending.level,
                },
            )
        return await self._redispatch_confirmed(pending)

    async def _redispatch_confirmed(self, pending: Any) -> Outcome:
        args = dict(getattr(pending, "tool_args", None) or {})
        args["confirmed"] = True
        if getattr(pending, "job_id", None):
            args["job_id"] = pending.job_id
        tool_name = str(getattr(pending, "tool_name", "") or args.get("team") or "code_agent")
        outcome = await self.dispatch_tool_call(tool_name, args)
        if outcome.status == "started" and self._confirm_policy is not None:
            self._confirm_policy.remember_fulfilled(
                job_id=str(outcome.meta.get("job_id") or pending.job_id),
                tool_name=tool_name,
                prompt=str(args.get("prompt") or ""),
            )
        return outcome

    def _handle_status_tool(self, params: dict[str, Any]) -> Outcome:
        job_id = str(params.get("job_id") or "all").strip() or "all"
        if job_id == "all":
            answer = self._narrator.format_status_answer()
            snaps = self._job_runtime.status("all")
            return done(
                answer,
                meta={
                    "count": len(snaps),
                    "jobs": [
                        {
                            "job_id": s.job_id,
                            "team": s.team,
                            "state": s.state.value,
                            "announced": s.announced,
                        }
                        for s in snaps
                    ],
                },
            )

        snaps = self._job_runtime.status(job_id)
        if not snaps:
            if self._confirm_policy is not None:
                pending = self._confirm_policy.find_pending_by_job_id(job_id)
                if pending is not None and not pending.resolved:
                    return done(
                        (
                            f"A tarefa {job_id} ainda aguarda confirmação "
                            f"(\"{pending.summary}\"). Diga \"Pode\" para executar."
                        ),
                        meta={
                            "job_id": job_id,
                            "found": False,
                            "awaiting_confirm": True,
                            "request_id": pending.request_id,
                        },
                    )
                fulfilled = self._confirm_policy.find_recent_fulfilled(job_id=job_id)
                if fulfilled is not None:
                    return done(
                        (
                            f"A tarefa {job_id} foi confirmada, mas não está mais "
                            "na memória ativa — provavelmente falhou ao iniciar. "
                            "Quer que eu rode de novo?"
                        ),
                        meta={
                            "job_id": job_id,
                            "found": False,
                            "fulfilled_stale": True,
                        },
                    )
            # Prefer the latest real job over a phantom confirm id from Live.
            all_snaps = self._job_runtime.status("all")
            if all_snaps:
                latest = all_snaps[-1]
                latest_summary = (
                    latest.last_message
                    or f"Tarefa {latest.job_id} está {latest.state.value}."
                )
                return done(
                    (
                        f"Não encontrei a tarefa {job_id}. "
                        f"A mais recente é {latest.job_id} ({latest.state.value}): "
                        f"{latest_summary}"
                    ),
                    meta={
                        "job_id": job_id,
                        "found": False,
                        "latest_job_id": latest.job_id,
                        "latest_state": latest.state.value,
                    },
                )
            return done(
                (
                    f"Não encontrei a tarefa {job_id} e não há jobs ativos. "
                    "A edição pode não ter chegado a iniciar — posso tentar de novo."
                ),
                meta={"job_id": job_id, "found": False},
            )
        snap = snaps[0]
        if snap.state.is_terminal:
            self._job_runtime.mark_announced(snap.job_id)
        summary = snap.last_message or f"Tarefa {snap.job_id} está {snap.state.value}."
        return done(
            summary,
            meta={
                "job_id": snap.job_id,
                "team": snap.team,
                "state": snap.state.value,
                "announced": True if snap.state.is_terminal else snap.announced,
            },
        )

    async def _handle_cancel_tool(self, params: dict[str, Any]) -> Outcome:
        target = str(params.get("target") or params.get("job_id") or "latest").strip() or "latest"
        reason = str(params.get("reason") or "user_voice").strip() or "user_voice"
        acks = await self._job_runtime.cancel(target=target, reason=reason)
        if target == "all":
            registry = getattr(self._job_runtime, "_registry", None)
            instances = getattr(registry, "_instances", None)
            if isinstance(instances, dict):
                adapter = instances.get("browser_control")
                cancel_all_remote = getattr(adapter, "cancel_all_remote", None)
                if callable(cancel_all_remote):
                    with contextlib.suppress(Exception):
                        await cancel_all_remote()
        if not acks:
            return done(
                "Não há nenhuma tarefa ativa para cancelar.",
                meta={"target": target, "cancelled": []},
            )

        cancelled_ids = [ack.job_id for ack in acks if ack.accepted]
        if not cancelled_ids:
            return done(
                "As tarefas selecionadas já estavam finalizadas.",
                meta={"target": target, "cancelled": []},
            )

        if len(cancelled_ids) == 1:
            msg = f"Tarefa {cancelled_ids[0]} cancelada."
        else:
            msg = f"{len(cancelled_ids)} tarefas canceladas."
        return done(
            msg,
            meta={
                "target": target,
                "cancelled": cancelled_ids,
                "forced": any(ack.forced for ack in acks),
            },
        )

    def _resolve_risk_level(self, team: str, intent: str, *, default: int = 0) -> int:
        registry = getattr(self._job_runtime, "_registry", None)
        if registry is None or not hasattr(registry, "get_team_config"):
            return default
        team_cfg = registry.get_team_config(team)
        if not isinstance(team_cfg, dict) or not team_cfg:
            return default
        modes = team_cfg.get("modes")
        if isinstance(modes, dict):
            mode_cfg = modes.get(intent)
            if isinstance(mode_cfg, dict) and mode_cfg.get("risk_level") is not None:
                return int(mode_cfg["risk_level"])
        if team_cfg.get("risk_level") is not None:
            return int(team_cfg["risk_level"])
        return default

    def _handle_project_context_tool(self, params: dict[str, Any]) -> Outcome:
        if self._project_manager is None:
            return failed(
                "Gerenciador de projetos não está configurado.",
                error_code="PROJECT_MANAGER_UNAVAILABLE",
                recoverable=True,
            )

        command = str(
            params.get("command") or params.get("action") or "show"
        ).strip().lower()

        if command == "show":
            return self._project_manager.show()
        if command == "list":
            return self._project_manager.list_projects()
        if command == "set":
            target = str(
                params.get("name_or_path")
                or params.get("project")
                or params.get("name")
                or params.get("path")
                or ""
            ).strip()
            alias = str(params.get("alias") or "").strip()
            return self._project_manager.set_project(target, alias=alias)

        return failed(
            f"Comando de projeto inválido: '{command}'. Use show, list ou set.",
            error_code="INVALID_PROJECT_COMMAND",
            recoverable=True,
            meta={"command": command},
        )

    def _notify_memory_changed(self, rel_paths: list[str]) -> None:
        if rel_paths and callable(self._on_memory_changed):
            with contextlib.suppress(Exception):
                self._on_memory_changed(list(rel_paths))

    def _handle_recall(self, params: dict[str, Any]) -> Outcome:
        from jarvis3.memory.recall import format_recall_payload, search_past_conversations
        from jarvis3.orchestrator.outcome import wrap_untrusted

        ledger_path = getattr(self._ledger, "path", None)
        if ledger_path is None:
            return failed(
                "Histórico de conversas não está disponível.",
                error_code="RECALL_UNAVAILABLE",
                recoverable=True,
                meta={"command": "recall"},
            )
        query = str(params.get("query") or params.get("value") or params.get("key") or "").strip()
        day = str(params.get("day") or "").strip()
        if not query and not day:
            return failed(
                "Diga o assunto ou o dia da conversa que quer lembrar.",
                error_code="INVALID_MEMORY_ARGS",
                recoverable=True,
                meta={"command": "recall"},
            )
        try:
            hits, day_label = search_past_conversations(
                Path(ledger_path).parent,
                query,
                day=day,
                exclude_path=ledger_path,
            )
        except Exception as exc:
            return failed(
                f"Não consegui ler o histórico de conversas: {exc}",
                error_code="RECALL_FAILED",
                recoverable=True,
                meta={"command": "recall"},
            )
        scope = f" de {day_label}" if day_label else ""
        topic = f" sobre {query}" if query else ""
        if not hits:
            return done(
                f"Não encontrei conversas anteriores{scope}{topic}. Não invente o que foi dito.",
                meta={"command": "recall", "hits": 0, "query": query, "day": day_label},
            )
        sessions = ", ".join(f"{h.day} {h.time}".strip() for h in hits)
        return done(
            f"Encontrei {len(hits)} trecho(s) de conversas anteriores{scope}{topic} ({sessions}). "
            "Resuma em voz alta o que o Rodrigo disse; falas do R2 nesses trechos podem estar erradas.",
            untrusted_payload=wrap_untrusted("memory", format_recall_payload(hits)),
            meta={"command": "recall", "hits": len(hits), "query": query, "day": day_label},
        )

    def _handle_profile_memory_tool(self, params: dict[str, Any]) -> Outcome:
        command = str(params.get("command") or params.get("action") or "").strip().lower()
        if command == "recall":
            return self._handle_recall(params)
        if self._conversation_memory is None:
            return failed(
                "Memória de perfil não está configurada.",
                error_code="MEMORY_UNAVAILABLE",
                recoverable=True,
            )

        command = str(
            params.get("command") or params.get("action") or ""
        ).strip().lower()
        category = str(params.get("category") or "").strip()
        key = str(params.get("key") or "").strip()
        value = str(params.get("value") or "").strip()

        if command == "remember":
            if not key or not value:
                return failed(
                    "Informe chave e valor para lembrar.",
                    error_code="INVALID_MEMORY_ARGS",
                    recoverable=True,
                    meta={"command": "remember"},
                )
            ok, msg, rel_paths = self._conversation_memory.remember(
                category or "notes",
                key,
                value,
            )
            if not ok:
                is_secret = (
                    "bloqueado" in msg.lower()
                    or "segurança" in msg.lower()
                    or "seguranca" in msg.lower()
                )
                return failed(
                    msg,
                    error_code=(
                        "MEMORY_SECRET_BLOCKED" if is_secret else "INVALID_MEMORY_ARGS"
                    ),
                    recoverable=True,
                    meta={
                        "command": "remember",
                        "category": category or "notes",
                        "key": key,
                    },
                )
            self._notify_memory_changed(rel_paths)
            return done(
                msg,
                meta={
                    "command": "remember",
                    "category": category or "notes",
                    "key": key,
                    "rel_paths": list(rel_paths),
                },
            )

        if command == "forget":
            if not key:
                return failed(
                    "Informe a chave para esquecer.",
                    error_code="INVALID_MEMORY_ARGS",
                    recoverable=True,
                    meta={"command": "forget"},
                )
            ok, msg, rel_paths = self._conversation_memory.forget(
                key,
                category=category or None,
            )
            if ok and rel_paths:
                self._notify_memory_changed(rel_paths)
            return done(
                msg,
                meta={
                    "command": "forget",
                    "category": category or None,
                    "key": key,
                    "removed": bool(ok),
                    "rel_paths": list(rel_paths),
                },
            )

        return failed(
            f"Comando de memória inválido: '{command}'. Use remember, forget ou recall.",
            error_code="INVALID_MEMORY_COMMAND",
            recoverable=True,
            meta={"command": command},
        )
