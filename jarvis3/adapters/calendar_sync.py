"""Google Calendar sync adapter — list_events (read-only) & create_event (Level 1 voice confirm) (P1.4)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import TYPE_CHECKING, Any, Callable
from zoneinfo import ZoneInfo

from jarvis3.google.calendar import CalendarClient, CalendarEvent
from jarvis3.google.config import calendar_config, load_google_config
from jarvis3.google.oauth import GoogleOAuthStore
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

if TYPE_CHECKING:
    from jarvis3.orchestrator.confirm_policy import ConfirmPolicy

CalendarFactory = Callable[[], CalendarClient]
NowFn = Callable[[], datetime]

_FIXED_TZ_FALLBACKS: dict[str, tzinfo] = {
    "America/Sao_Paulo": timezone(timedelta(hours=-3)),
    "UTC": timezone.utc,
    "Etc/UTC": timezone.utc,
}


def _resolve_tz(tz_name: str) -> tzinfo:
    """Resolve an IANA timezone name with safe Windows fallback when tzdata is absent."""
    name = (tz_name or "America/Sao_Paulo").strip()
    try:
        return ZoneInfo(name)
    except Exception:
        return _FIXED_TZ_FALLBACKS.get(name, timezone(timedelta(hours=-3)))


def _format_event_time(iso_str: str) -> str:
    """Extract HH:MM for voice narration, or 'dia inteiro' for date-only values."""
    raw = (iso_str or "").strip()
    if not raw:
        return "horário indefinido"
    if "T" not in raw:
        return "dia inteiro"
    try:
        parse_str = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(parse_str)
        return dt.strftime("%H:%M")
    except ValueError:
        time_part = raw.split("T", 1)[1]
        return time_part[:5] if len(time_part) >= 5 else raw


def _format_event_untrusted(ev: CalendarEvent) -> str:
    parts = [
        f"id={ev.event_id}",
        f"start={ev.start}",
        f"end={ev.end}",
        f"summary={ev.summary}",
        f"timezone={ev.timezone}",
    ]
    if ev.location:
        parts.append(f"location={ev.location}")
    if ev.description:
        parts.append(f"description={ev.description}")
    if ev.html_link:
        parts.append(f"link={ev.html_link}")
    return " | ".join(parts)


def _event_to_dict(ev: CalendarEvent) -> dict[str, Any]:
    return {
        "event_id": ev.event_id,
        "summary": ev.summary,
        "start": ev.start,
        "end": ev.end,
        "location": ev.location,
        "description": ev.description,
        "html_link": ev.html_link,
        "timezone": ev.timezone,
    }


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


class CalendarSyncAdapter(BaseAdapter):
    """Async adapter: status / list_events (read-only) / create_event (Level 1 confirm)."""

    name = "calendar_sync"

    def __init__(
        self,
        *,
        oauth_store: GoogleOAuthStore | None = None,
        calendar_factory: CalendarFactory | None = None,
        confirm_policy: ConfirmPolicy | None = None,
        cfg: dict[str, Any] | None = None,
        now_fn: NowFn | None = None,
    ) -> None:
        self._cfg = cfg if cfg is not None else load_google_config()
        self._cal_cfg = calendar_config(self._cfg)
        self._oauth = oauth_store or GoogleOAuthStore(cfg=self._cfg)
        self._calendar_factory = calendar_factory
        self._confirm_policy = confirm_policy
        self._now_fn = now_fn
        self._runs: dict[str, _Run] = {}

    def _calendar(self) -> CalendarClient:
        if self._calendar_factory is not None:
            return self._calendar_factory()
        creds = self._oauth.get_valid_credentials(interactive=False)
        return CalendarClient(credentials=creds, cfg=self._cfg)

    def _now(self, tz_name: str) -> datetime:
        tz = _resolve_tz(tz_name)
        if self._now_fn is not None:
            dt = self._now_fn()
            if dt.tzinfo is None:
                return dt.replace(tzinfo=tz)
            return dt.astimezone(tz)
        return datetime.now(tz)

    def _resolve_time_window(
        self, meta: dict[str, Any], tz_name: str
    ) -> tuple[str, str]:
        raw_min = str(meta.get("time_min") or "").strip()
        raw_max = str(meta.get("time_max") or "").strip()
        if raw_min and raw_max:
            return raw_min, raw_max

        now = self._now(tz_name)
        day_raw = str(meta.get("day") or "").strip().lower()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        if day_raw in {"hoje", "today"}:
            default_start = today_start
            default_end = today_start + timedelta(days=1)
        elif day_raw in {"amanha", "amanhã", "tomorrow"}:
            default_start = today_start + timedelta(days=1)
            default_end = today_start + timedelta(days=2)
        elif day_raw in {"semana", "week", "esta semana", "proximos 7 dias", "próximos 7 dias"}:
            default_start = today_start
            default_end = today_start + timedelta(days=7)
        else:
            # Default: próximos 24h a partir de agora no fuso configurado.
            default_start = now
            default_end = now + timedelta(hours=24)

        return (
            raw_min or default_start.isoformat(),
            raw_max or default_end.isoformat(),
        )

    async def healthcheck(self) -> HealthStatus:
        cal_cfg = calendar_config(self._cfg)
        oauth_cfg = self._cfg.get("oauth") or {}
        if not cal_cfg.get("enabled", False) or not oauth_cfg.get("enabled", True):
            return HealthStatus(
                status="unavailable",
                latency_ms=0.0,
                reason="calendar_disabled",
            )
        st = self._oauth.status()
        if not st.configured:
            return HealthStatus(
                status="degraded",
                latency_ms=0.0,
                reason="missing_oauth_client_json",
                details={
                    "client_secrets_path": st.client_secrets_path,
                    "scopes": list(st.scopes),
                },
            )
        if not st.authorized:
            return HealthStatus(
                status="degraded",
                latency_ms=0.0,
                reason=st.reason or "oauth_not_authorized",
                details={
                    "token_path": st.token_path,
                    "scopes": list(st.scopes),
                },
            )
        return HealthStatus(
            status="healthy",
            latency_ms=0.0,
            reason="ready",
            details={"scopes": list(st.scopes)},
        )

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend="google_calendar",
            state=JobState.RUNNING,
            outcome=Outcome.started("Consultando Google Calendar…"),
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
                meta = dict(spec.metadata or {})
                command = str(
                    meta.get("command") or spec.intent or "list_events"
                ).strip().lower()
                tz_name = str(
                    meta.get("timezone")
                    or self._cal_cfg.get("timezone")
                    or "America/Sao_Paulo"
                ).strip()
                cal_id = str(
                    meta.get("calendar_id")
                    or self._cal_cfg.get("calendar_id")
                    or "primary"
                ).strip()

                _progress("prepare", f"Preparando comando '{command}'…", 10.0)

                if command in {"status", "show"}:
                    st = self._oauth.status()
                    summary = (
                        f"Google Calendar pronto (agenda: {cal_id}, fuso: {tz_name})."
                        if st.authorized
                        else f"Google Calendar não autorizado ({st.reason}; fuso: {tz_name})."
                    )
                    _progress("done", "Status consultado.", 100.0)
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
                                "scopes": list(st.scopes),
                                "timezone": tz_name,
                                "calendar_id": cal_id,
                            },
                        ),
                    )

                if command in {"list_events", "list"}:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()
                    time_min, time_max = self._resolve_time_window(meta, tz_name)
                    try:
                        max_results = int(meta.get("max_results") or 20)
                    except (TypeError, ValueError):
                        max_results = 20
                    max_results = max(1, min(max_results, 100))

                    cal = self._calendar()
                    _progress("list_events", "Listando eventos da agenda…", 50.0)
                    events = await asyncio.to_thread(
                        cal.list_events,
                        time_min=time_min,
                        time_max=time_max,
                        calendar_id=cal_id,
                        max_results=max_results,
                    )
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()
                    _progress("done", "Eventos carregados.", 100.0)

                    if not events:
                        voice_summary = f"Agenda livre nesse período ({tz_name})."
                        untrusted_body = f"timezone={tz_name} time_min={time_min} time_max={time_max} events=0"
                    else:
                        shown = events[:5]
                        items_str = "; ".join(
                            f"{_format_event_time(ev.start)} {ev.summary or '(sem título)'}"
                            for ev in shown
                        )
                        extra = f" (+{len(events) - len(shown)} outros)" if len(events) > len(shown) else ""
                        if len(events) == 1:
                            voice_summary = f"Você tem 1 evento em {tz_name}: {items_str}."
                        else:
                            voice_summary = (
                                f"Você tem {len(events)} eventos em {tz_name}: {items_str}{extra}."
                            )
                        untrusted_body = "\n".join(
                            _format_event_untrusted(ev) for ev in events
                        )

                    artifact = Artifact(
                        kind="calendar_events",
                        label=f"Agenda ({len(events)} eventos)",
                        uri=f"calendar://{cal_id}",
                        metadata={
                            "timezone": tz_name,
                            "time_min": time_min,
                            "time_max": time_max,
                            "count": len(events),
                        },
                    )
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.DONE,
                        outcome=Outcome.done(
                            voice_summary,
                            untrusted_payload=wrap_untrusted("calendar", untrusted_body),
                            meta={
                                "command": "list_events",
                                "timezone": tz_name,
                                "time_min": time_min,
                                "time_max": time_max,
                                "count": len(events),
                                "events": [_event_to_dict(ev) for ev in events],
                            },
                        ),
                        artifacts=[artifact],
                    )

                if command in {"create_event", "create"}:
                    summary = str(meta.get("summary") or "").strip()
                    start_iso = str(meta.get("start") or "").strip()
                    end_iso = str(meta.get("end") or "").strip() or None
                    location = str(meta.get("location") or "").strip()
                    description = str(meta.get("description") or "").strip()

                    if not summary or not start_iso:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                "Para criar um evento, informe título (summary) e data/hora de início (start).",
                                error_code="MISSING_EVENT_FIELDS",
                                recoverable=True,
                                meta={"command": "create_event"},
                            ),
                        )

                    # Level 1 (voice) confirmation gate — FAIL-CLOSED.
                    if not meta.get("confirmed"):
                        tool_args: dict[str, Any] = {
                            "command": "create_event",
                            "summary": summary,
                            "start": start_iso,
                            "timezone": tz_name,
                            "calendar_id": cal_id,
                        }
                        if end_iso:
                            tool_args["end"] = end_iso
                        if location:
                            tool_args["location"] = location
                        if description:
                            tool_args["description"] = description

                        if self._confirm_policy is not None:
                            outcome = self._confirm_policy.request_voice_confirm(
                                job_id=spec.job_id,
                                summary=f"criar evento '{summary}' em {start_iso} ({tz_name})",
                                tool_name="calendar_sync",
                                tool_args=tool_args,
                            )
                        else:
                            outcome = Outcome.ask(
                                f"Confirma criar o evento '{summary}' em {start_iso} ({tz_name})? Diga 'Sim, pode'.",
                                meta={
                                    "confirm_required": True,
                                    "level": 1,
                                    "command": "create_event",
                                    "summary": summary,
                                    "start": start_iso,
                                    "timezone": tz_name,
                                },
                            )
                        _progress("awaiting_confirm", "Aguardando confirmação por voz.", 100.0)
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.DONE,
                            outcome=outcome,
                            metrics={"command": "create_event", "confirmation_required": True},
                        )

                    if cancel_event.is_set():
                        raise asyncio.CancelledError()

                    cal = self._calendar()
                    _progress("create_event", f"Criando evento '{summary}'…", 55.0)
                    ev = await asyncio.to_thread(
                        cal.create_event,
                        summary=summary,
                        start=start_iso,
                        end=end_iso,
                        description=description,
                        location=location,
                        calendar_id=cal_id,
                        timezone=tz_name,
                    )
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()
                    _progress("done", "Evento criado.", 100.0)

                    artifact = Artifact(
                        kind="calendar_event",
                        label=ev.summary or summary,
                        uri=ev.html_link or f"calendar://{cal_id}/{ev.event_id}",
                        metadata={
                            "event_id": ev.event_id,
                            "summary": ev.summary,
                            "start": ev.start,
                            "end": ev.end,
                            "timezone": ev.timezone,
                            "location": ev.location,
                        },
                    )
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.DONE,
                        outcome=Outcome.done(
                            f"Evento '{ev.summary}' criado para {ev.start} ({ev.timezone}).",
                            untrusted_payload=wrap_untrusted(
                                "calendar", _format_event_untrusted(ev)
                            ),
                            meta={
                                "command": "create_event",
                                "event_id": ev.event_id,
                                "summary": ev.summary,
                                "start": ev.start,
                                "end": ev.end,
                                "timezone": ev.timezone,
                                "location": ev.location,
                                "html_link": ev.html_link,
                            },
                        ),
                        artifacts=[artifact],
                    )

                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.FAILED,
                    outcome=Outcome.failed(
                        f"Comando de agenda desconhecido: '{command}'.",
                        error_code="UNKNOWN_CALENDAR_COMMAND",
                        recoverable=True,
                        meta={"command": command},
                    ),
                )
            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        "Operação no Google Calendar cancelada.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                    ),
                )
            except Exception as exc:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.FAILED,
                    outcome=Outcome.failed(
                        f"Falha no Google Calendar: {type(exc).__name__}: {exc}",
                        error_code="CALENDAR_ERROR",
                        recoverable=True,
                        untrusted_payload=wrap_untrusted("calendar", str(exc)),
                    ),
                )

        task = asyncio.create_task(_execute(), name=f"calendar_sync:{spec.job_id}")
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
