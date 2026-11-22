"""Thread-safe UI bridges (NullUiBridge, QtUiBridge) and HudRuntimeWiring.

Design guarantees:
- Runtime threads communicate with Qt exclusively via Qt signals (QueuedConnection).
- UI threads communicate with the asyncio runtime via immutable UiCommand objects
  and asyncio.run_coroutine_threadsafe when a running loop is attached.
- NullUiBridge operates completely headless without requiring a Qt event loop.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import logging
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Protocol, runtime_checkable

from jarvis3.events import BaseEvent, EventBus
from jarvis3.hud.events import (
    AttachPath,
    AudioLevelSample,
    CancelJob,
    ConfirmRequested,
    ConfirmResolved,
    ContentReady,
    InterruptSpeech,
    JobUpdated,
    LiveHealthUpdated,
    LogAppended,
    OpenJobArtifact,
    ProjectChanged,
    RequestShutdown,
    ResolveConfirm,
    SelectProject,
    SetAudioProfile,
    SubmitUserText,
    ToggleMute,
    TogglePTT,
    UiCommand,
    UiEvent,
    VoiceStateChanged,
)
from jarvis3.orchestrator.outcome import unwrap_untrusted

if TYPE_CHECKING:
    from jarvis3.jobs.runtime import JobRuntime
    from jarvis3.ledger.store import SessionLedger

logger = logging.getLogger(__name__)

CommandHandler = Callable[[UiCommand], Any]
ConfirmResolver = asyncio.Future[bool] | concurrent.futures.Future[bool] | Callable[[bool], Any]

_VALID_AUDIO_PROFILES = frozenset({"notebook_headset", "speakers"})


@runtime_checkable
class UiBridgeProtocol(Protocol):
    """Minimal thread-safe contract between the Jarvis 3.0 runtime and any HUD."""

    ready_event: threading.Event

    def emit_event(self, event: UiEvent) -> None:
        """Deliver an immutable UiEvent from any runtime thread to the UI."""
        ...

    def dispatch_command(self, command: UiCommand) -> None:
        """Dispatch an immutable UiCommand from the UI to the runtime handler."""
        ...

    def set_command_handler(self, handler: CommandHandler | None) -> None:
        """Register or clear the runtime handler receiving dispatched commands."""
        ...


class NullUiBridge:
    """Headless UiBridge implementation with zero PyQt6 requirement."""

    def __init__(self) -> None:
        self.events: list[UiEvent] = []
        self.commands: list[UiCommand] = []
        self.ready_event: threading.Event = threading.Event()
        self._lock = threading.Lock()
        self._command_handler: CommandHandler | None = None

    def emit_event(self, event: UiEvent) -> None:
        with self._lock:
            self.events.append(event)

    def dispatch_command(self, command: UiCommand) -> None:
        with self._lock:
            self.commands.append(command)
            handler = self._command_handler
        if handler is not None:
            handler(command)

    def set_command_handler(self, handler: CommandHandler | None) -> None:
        with self._lock:
            self._command_handler = handler


try:
    from PyQt6.QtCore import QObject, pyqtSignal

    class QtUiBridge(QObject):
        """Thread-safe PyQt6 bridge using Qt signals for cross-thread delivery."""

        event_received = pyqtSignal(object)
        command_dispatched = pyqtSignal(object)

        def __init__(self, parent: QObject | None = None) -> None:
            super().__init__(parent)
            self.ready_event: threading.Event = threading.Event()
            self._lock = threading.Lock()
            self._command_handler: CommandHandler | None = None

        def emit_event(self, event: UiEvent) -> None:
            """Thread-safe emission into the Qt event loop via pyqtSignal."""
            self.event_received.emit(event)

        def dispatch_command(self, command: UiCommand) -> None:
            """Emit command_dispatched and invoke the registered runtime handler."""
            self.command_dispatched.emit(command)
            with self._lock:
                handler = self._command_handler
            if handler is not None:
                handler(command)

        def set_command_handler(self, handler: CommandHandler | None) -> None:
            with self._lock:
                self._command_handler = handler

except ImportError:  # pragma: no cover - PyQt6 optional in headless envs

    class QtUiBridge:  # type: ignore[no-redef]
        """Placeholder raised when PyQt6 is not installed."""

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("PyQt6 is required to instantiate QtUiBridge")


class HudRuntimeWiring:
    """Translates EventBus events to UiEvents and routes UiCommands to runtime."""

    def __init__(
        self,
        *,
        bridge: UiBridgeProtocol,
        event_bus: EventBus,
        job_runtime: JobRuntime | None = None,
        ledger: SessionLedger | None = None,
        voice_host: Any = None,
        project_manager: Any = None,
        router: Any = None,
        confirm_policy: Any = None,
        loop: asyncio.AbstractEventLoop | None = None,
        audio_level_interval_s: float = 0.05,
        on_shutdown: Callable[[], Any] | None = None,
    ) -> None:
        self._bridge = bridge
        self._event_bus = event_bus
        self._job_runtime = job_runtime
        self._ledger = ledger
        self._voice_host = voice_host
        self._project_manager = project_manager
        self._router = router
        self._confirm_policy = confirm_policy
        self._loop = loop
        self._audio_level_interval_s = max(0.0, float(audio_level_interval_s))
        self._on_shutdown = on_shutdown

        self._lock = threading.Lock()
        self._closed = False

        # Audio level throttling state
        self._has_audio_sample = False
        self._last_audio_ts = 0.0

        # Tracked voice/live/job state for consistent UiEvent snapshots
        initial_state = (
            str(getattr(voice_host, "state", "IDLE"))
            if voice_host is not None
            else "IDLE"
        )
        initial_profile = "notebook_headset"
        if voice_host is not None:
            barge_in = getattr(voice_host, "barge_in", None)
            if barge_in is not None and hasattr(barge_in, "profile"):
                initial_profile = str(barge_in.profile)

        self._voice_state: str = initial_state
        self._audio_profile: str = initial_profile
        self._muted: bool = initial_state == "MUTED"

        self._live_status: str = "ONLINE"
        self._reconnect_count: int = 0
        self._last_reconnect_ts: float = 0.0
        self._ledger_status: str = "ok"
        self._last_error: str = ""

        self._job_meta: dict[str, dict[str, Any]] = {}
        self._pending_confirms: dict[str, ConfirmResolver] = {}
        self._attached_paths: list[str] = []

        self._unsubscribe = self._event_bus.subscribe(None, self._on_bus_event)
        self._bridge.set_command_handler(self.handle_command)

    @property
    def attached_paths(self) -> list[str]:
        """Return a snapshot of paths attached from the HUD."""
        with self._lock:
            return list(self._attached_paths)

    def publish_active_project(self) -> bool:
        """Push the current ProjectContextManager active project to the HUD badge.

        Needed because boot-time ``set_project`` may publish ``project_changed``
        before this wiring subscribes to the EventBus.
        """
        pm = self._project_manager
        if pm is None or not hasattr(pm, "get_active"):
            return False
        active = pm.get_active()
        if active is None:
            self._bridge.emit_event(
                ProjectChanged(name="", path="", locked_by_job_id="")
            )
            return False

        # Prefer the on-disk folder name (preserves casing). Alias keys in
        # projects.json are stored normalized/lowercased and look wrong on HUD.
        name = str(getattr(active, "name", "") or active)

        self._bridge.emit_event(
            ProjectChanged(
                name=name,
                path=str(active),
                locked_by_job_id="",
            )
        )
        return True

    def register_confirm(
        self,
        request_id: str,
        resolver: ConfirmResolver,
    ) -> None:
        """Register a Future or callback resolved by ResolveConfirm(request_id, approved)."""
        with self._lock:
            self._pending_confirms[str(request_id)] = resolver

    def emit_audio_level(
        self,
        rms_norm: float,
        ts_monotonic: float | None = None,
    ) -> bool:
        """Emit an AudioLevelSample if throttle interval has elapsed. Returns True if emitted."""
        ts = time.monotonic() if ts_monotonic is None else float(ts_monotonic)
        clamped = max(0.0, min(1.0, float(rms_norm)))
        with self._lock:
            if self._closed:
                return False
            if (
                self._has_audio_sample
                and self._audio_level_interval_s > 0.0
                and (ts - self._last_audio_ts) + 1e-9 < self._audio_level_interval_s
            ):
                return False
            self._has_audio_sample = True
            self._last_audio_ts = ts

        self._bridge.emit_event(
            AudioLevelSample(rms_norm=clamped, ts_monotonic=ts)
        )
        return True

    def close(self) -> None:
        """Unsubscribe from EventBus and detach command handler (idempotent)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._unsubscribe()
        self._bridge.set_command_handler(None)

    # ------------------------------------------------------------------
    # EventBus -> UiEvent translation
    # ------------------------------------------------------------------

    def _on_bus_event(self, event: BaseEvent) -> None:
        with self._lock:
            if self._closed:
                return

        etype = event.event_type
        payload = event.payload or {}

        if etype in ("audio_level", "mic_level", "audio_level_sample"):
            rms = float(payload.get("rms_norm", payload.get("rms", 0.0)))
            ts_mono = payload.get("ts_monotonic")
            self.emit_audio_level(
                rms,
                float(ts_mono) if ts_mono is not None else None,
            )
            return

        if etype == "voice_state_changed":
            with self._lock:
                self._voice_state = str(payload.get("state", self._voice_state))
                if "profile" in payload:
                    self._audio_profile = str(payload["profile"])
                if "muted" in payload:
                    self._muted = bool(payload["muted"])
                else:
                    self._muted = self._voice_state == "MUTED"
                ui_ev = VoiceStateChanged(
                    state=self._voice_state,
                    profile=self._audio_profile,
                    muted=self._muted,
                )
            self._bridge.emit_event(ui_ev)
            return

        if etype == "mute_toggled":
            with self._lock:
                self._muted = bool(payload.get("muted", not self._muted))
                self._voice_state = "MUTED" if self._muted else "LISTENING"
                ui_ev = VoiceStateChanged(
                    state=self._voice_state,
                    profile=self._audio_profile,
                    muted=self._muted,
                )
            self._bridge.emit_event(ui_ev)
            return

        if etype == "audio_profile_changed":
            with self._lock:
                self._audio_profile = str(
                    payload.get("profile", self._audio_profile)
                )
                ui_ev = VoiceStateChanged(
                    state=self._voice_state,
                    profile=self._audio_profile,
                    muted=self._muted,
                )
            self._bridge.emit_event(ui_ev)
            return

        if etype == "barge_in_triggered":
            with self._lock:
                if not self._muted:
                    self._voice_state = "LISTENING"
                ui_ev = VoiceStateChanged(
                    state=self._voice_state,
                    profile=self._audio_profile,
                    muted=self._muted,
                )
            self._bridge.emit_event(ui_ev)
            return

        if etype in (
            "job_started",
            "job_progress",
            "job_done",
            "job_failed",
            "job_cancelled",
        ):
            job_ev = self._translate_job_event(etype, event.ts, payload)
            if job_ev is not None:
                self._bridge.emit_event(job_ev)
            return

        if etype in ("disconnect", "live_disconnected", "live_stalled"):
            reason = str(
                payload.get("reason")
                or payload.get("error")
                or ("live_stalled" if etype == "live_stalled" else "disconnect")
            )
            with self._lock:
                self._live_status = "RECONNECTING"
                self._last_error = reason
                health_ev = LiveHealthUpdated(
                    status=self._live_status,
                    reconnect_count=self._reconnect_count,
                    last_reconnect_ts=self._last_reconnect_ts,
                    ledger_status=self._ledger_status,
                    last_error=self._last_error,
                )
            self._bridge.emit_event(health_ev)
            return

        if etype in ("reconnect", "live_reconnected"):
            with self._lock:
                self._live_status = "ONLINE"
                self._reconnect_count += 1
                self._last_reconnect_ts = float(event.ts)
                if payload.get("restored_from_ledger"):
                    self._ledger_status = "restaurado"
                elif "ledger_status" in payload:
                    self._ledger_status = str(payload["ledger_status"])
                else:
                    self._ledger_status = "ok"
                health_ev = LiveHealthUpdated(
                    status=self._live_status,
                    reconnect_count=self._reconnect_count,
                    last_reconnect_ts=self._last_reconnect_ts,
                    ledger_status=self._ledger_status,
                    last_error=self._last_error,
                )
            self._bridge.emit_event(health_ev)
            return

        if etype == "live_offline":
            with self._lock:
                self._live_status = "OFFLINE"
                self._last_error = str(
                    payload.get("reason") or payload.get("error") or ""
                )
                health_ev = LiveHealthUpdated(
                    status=self._live_status,
                    reconnect_count=self._reconnect_count,
                    last_reconnect_ts=self._last_reconnect_ts,
                    ledger_status=self._ledger_status,
                    last_error=self._last_error,
                )
            self._bridge.emit_event(health_ev)
            return

        if etype == "live_health_updated":
            with self._lock:
                self._live_status = str(
                    payload.get("status", self._live_status)
                )
                if "reconnect_count" in payload:
                    self._reconnect_count = int(payload["reconnect_count"])
                if "last_reconnect_ts" in payload:
                    self._last_reconnect_ts = float(
                        payload["last_reconnect_ts"]
                    )
                if "ledger_status" in payload:
                    self._ledger_status = str(payload["ledger_status"])
                if "last_error" in payload:
                    self._last_error = str(payload["last_error"])
                health_ev = LiveHealthUpdated(
                    status=self._live_status,
                    reconnect_count=self._reconnect_count,
                    last_reconnect_ts=self._last_reconnect_ts,
                    ledger_status=self._ledger_status,
                    last_error=self._last_error,
                )
            self._bridge.emit_event(health_ev)
            return

        if etype == "user_said":
            text = str(payload.get("text", "")).strip()
            if text:
                self._bridge.emit_event(
                    LogAppended(
                        ts=float(event.ts),
                        speaker="Você",
                        text=text,
                        level="info",
                    )
                )
            return

        if etype == "jarvis_spoke":
            text = str(payload.get("text", "")).strip()
            if text:
                self._bridge.emit_event(
                    LogAppended(
                        ts=float(event.ts),
                        speaker="Jarvis",
                        text=text,
                        level="info",
                    )
                )
            return

        if etype in ("log_appended", "sys_log"):
            text = str(payload.get("text", payload.get("message", ""))).strip()
            if text:
                self._bridge.emit_event(
                    LogAppended(
                        ts=float(event.ts),
                        speaker=str(payload.get("speaker", "sys")),
                        text=text,
                        level=str(payload.get("level", "info")),
                    )
                )
            return

        if etype == "project_changed":
            name = str(
                payload.get("name")
                or payload.get("project")
                or payload.get("project_name")
                or payload.get("workspace_id")
                or ""
            )
            self._bridge.emit_event(
                ProjectChanged(
                    name=name,
                    path=str(payload.get("path", "")),
                    locked_by_job_id=str(payload.get("locked_by_job_id", "")),
                )
            )
            return

        if etype == "content_ready":
            meta_raw = payload.get("metadata")
            metadata = dict(meta_raw) if isinstance(meta_raw, dict) else {}
            self._bridge.emit_event(
                ContentReady(
                    kind=str(payload.get("kind", "markdown")),
                    title=str(payload.get("title", "")),
                    markdown_body=str(
                        payload.get("markdown_body", payload.get("body", ""))
                    ),
                    metadata=metadata,
                )
            )
            return

        if etype == "confirm_requested":
            request_id = str(
                payload.get("request_id") or payload.get("job_id") or ""
            )
            summary = str(
                payload.get("summary")
                or payload.get("short_summary")
                or payload.get("action")
                or ""
            )
            self._bridge.emit_event(
                ConfirmRequested(
                    request_id=request_id,
                    summary=summary,
                    source=str(payload.get("source", "voice")),
                    timeout_s=float(payload.get("timeout_s", 30.0)),
                )
            )
            return

        if etype == "confirm_resolved":
            request_id = str(
                payload.get("request_id") or payload.get("job_id") or ""
            )
            self._bridge.emit_event(
                ConfirmResolved(
                    request_id=request_id,
                    approved=bool(payload.get("approved", False)),
                )
            )
            return

    def _translate_job_event(
        self,
        etype: str,
        ts: float,
        payload: dict[str, Any],
    ) -> JobUpdated | None:
        job_id = str(payload.get("job_id", "")).strip()
        if not job_id:
            return None

        runtime_adapter = ""
        runtime_backend = ""
        if self._job_runtime is not None:
            snaps = self._job_runtime.status(job_id)
            if snaps:
                runtime_adapter = snaps[0].adapter_name
                runtime_backend = snaps[0].backend

        with self._lock:
            meta = self._job_meta.setdefault(
                job_id,
                {
                    "adapter": "",
                    "backend": "",
                    "started_at": float(ts),
                    "stage": "",
                    "has_artifact": False,
                },
            )

            if payload.get("adapter"):
                meta["adapter"] = str(payload["adapter"])
            elif not meta["adapter"] and runtime_adapter:
                meta["adapter"] = runtime_adapter
            elif not meta["adapter"] and payload.get("team"):
                meta["adapter"] = str(payload["team"])

            if payload.get("backend"):
                meta["backend"] = str(payload["backend"])
            elif not meta["backend"] and runtime_backend:
                meta["backend"] = runtime_backend

            if "started_at" in payload:
                meta["started_at"] = float(payload["started_at"])
            if "has_artifact" in payload:
                meta["has_artifact"] = bool(payload["has_artifact"])

            if etype == "job_started":
                status = str(payload.get("state", "RUNNING")).upper()
                stage = str(
                    payload.get("stage")
                    or payload.get("phase")
                    or payload.get("intent")
                    or "starting"
                )
            elif etype == "job_progress":
                status = str(payload.get("state", "RUNNING")).upper()
                stage = str(
                    payload.get("stage")
                    or payload.get("message")
                    or payload.get("summary")
                    or payload.get("phase")
                    or meta["stage"]
                )
            elif etype == "job_done":
                status = "DONE"
                stage = str(
                    payload.get("short_summary")
                    or payload.get("summary")
                    or "done"
                )
            elif etype == "job_failed":
                status = "FAILED"
                stage = str(
                    payload.get("message")
                    or payload.get("short_summary")
                    or payload.get("error_code")
                    or "failed"
                )
            else:  # job_cancelled
                status = "CANCELLED"
                stage = str(
                    payload.get("short_summary")
                    or payload.get("by")
                    or "cancelled"
                )

            meta["stage"] = stage
            return JobUpdated(
                job_id=job_id,
                adapter=meta["adapter"],
                backend=meta["backend"],
                status=status,
                stage=stage,
                started_at=meta["started_at"],
                has_artifact=meta["has_artifact"],
            )

    # ------------------------------------------------------------------
    # UiCommand -> Runtime handling
    # ------------------------------------------------------------------

    def _schedule_coro(self, coro: Any) -> Any:
        """Schedule a coroutine on the attached loop (thread-safe) or running loop.

        Never blocks the calling thread (e.g. Qt main thread): if no running
        asyncio loop is available, closes the coroutine cleanly and logs a warning.
        """
        if self._loop is not None and self._loop.is_running():
            return asyncio.run_coroutine_threadsafe(coro, self._loop)

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            if inspect.iscoroutine(coro):
                coro.close()
            logger.warning(
                "HudRuntimeWiring: no running asyncio loop available; "
                "closed coroutine %r without blocking calling thread.",
                coro,
            )
            return None
        return running_loop.create_task(coro)

    def _has_running_loop(self) -> bool:
        if self._loop is not None and self._loop.is_running():
            return True
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def _emit_job_artifact(self, job_id: str, res: Any) -> None:
        if res is None:
            return
        outcome = getattr(res, "outcome", None)
        if outcome is None:
            return
        untrusted = str(getattr(outcome, "untrusted_payload", "") or "")
        summary = str(getattr(outcome, "voice_summary", "") or "")
        body = unwrap_untrusted(untrusted) or summary
        if not body:
            return

        artifacts = getattr(res, "artifacts", None) or []
        first_artifact = artifacts[0] if artifacts else None
        kind = str(getattr(first_artifact, "kind", "") or "markdown")
        title = str(
            getattr(first_artifact, "label", "")
            or f"Resultado do job #{job_id}"
        )
        metadata: dict[str, Any] = {"job_id": job_id}
        if first_artifact is not None:
            uri = getattr(first_artifact, "uri", "")
            if uri:
                metadata["uri"] = str(uri)
            art_meta = getattr(first_artifact, "metadata", None)
            if isinstance(art_meta, dict):
                metadata.update(art_meta)

        self._bridge.emit_event(
            ContentReady(
                kind=kind,
                title=title,
                markdown_body=body,
                metadata=metadata,
            )
        )

    def _handle_open_job_artifact(self, job_id: str) -> None:
        runtime = self._job_runtime
        if runtime is None:
            return

        if hasattr(runtime, "get_result"):
            res = runtime.get_result(job_id)
            self._emit_job_artifact(job_id, res)
            return

        result_fn = getattr(runtime, "result", None)
        if result_fn is None:
            return

        if inspect.iscoroutinefunction(result_fn):
            if self._has_running_loop():
                async def _open_async() -> None:
                    res = await result_fn(job_id)
                    self._emit_job_artifact(job_id, res)

                self._schedule_coro(_open_async())
            else:
                # Synchronous fallback when triggered on Qt thread without an active loop
                jobs_map = getattr(runtime, "_jobs", None)
                runtime_lock = getattr(runtime, "_lock", None)
                rec = None
                if isinstance(jobs_map, dict):
                    if runtime_lock is not None:
                        with runtime_lock:
                            rec = jobs_map.get(job_id)
                    else:
                        rec = jobs_map.get(job_id)
                res = getattr(rec, "result", None) if rec is not None else None
                self._emit_job_artifact(job_id, res)
            return

        res = result_fn(job_id)
        if inspect.isawaitable(res):
            async def _await_res() -> None:
                resolved = await res
                self._emit_job_artifact(job_id, resolved)

            self._schedule_coro(_await_res())
        else:
            self._emit_job_artifact(job_id, res)

    @staticmethod
    async def _forward_transcript_and_live(voice_host: Any, text: str) -> None:
        res = voice_host.handle_input_transcript(text)
        if inspect.isawaitable(res):
            res = await res
        live_client = getattr(voice_host, "live_client", None)
        if (
            res is not False
            and live_client is not None
            and getattr(live_client, "connected", False)
            and hasattr(live_client, "safe_send_client_content")
        ):
            send_res = live_client.safe_send_client_content(text, turn_complete=True)
            if inspect.isawaitable(send_res):
                await send_res

    def _call_maybe_async(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            return self._schedule_coro(result)
        return result

    def _notify_live_attachment(self, note: str) -> None:
        """Send an attachment note to Gemini Live without full companion routing."""
        voice_host = self._voice_host
        if voice_host is None:
            self._event_bus.publish(
                BaseEvent(
                    event_type="user_said",
                    payload={"text": note, "source": "hud_drop"},
                )
            )
            return

        async def _send() -> None:
            live_client = getattr(voice_host, "live_client", None)
            if (
                live_client is not None
                and getattr(live_client, "connected", False)
                and hasattr(live_client, "safe_send_client_content")
            ):
                send_res = live_client.safe_send_client_content(
                    note, turn_complete=True
                )
                if inspect.isawaitable(send_res):
                    await send_res
                return
            # Offline / disconnected: still record for HUD + ledger consumers.
            self._event_bus.publish(
                BaseEvent(
                    event_type="user_said",
                    payload={"text": note, "source": "hud_drop"},
                )
            )

        self._schedule_coro(_send())

    _READABLE_SUFFIXES = frozenset(
        {
            ".md",
            ".txt",
            ".py",
            ".json",
            ".yaml",
            ".yml",
            ".toml",
            ".ini",
            ".cfg",
            ".csv",
            ".log",
            ".rst",
            ".html",
            ".css",
            ".js",
            ".ts",
            ".tsx",
            ".jsx",
        }
    )
    _MAX_ATTACH_CHARS = 12_000

    def _handle_attach_path(self, raw_path: str) -> None:
        clean_path = (raw_path or "").strip().strip('"')
        if not clean_path:
            return

        try:
            resolved = Path(clean_path).expanduser().resolve()
        except OSError:
            resolved = Path(clean_path)

        path_str = str(resolved)
        with self._lock:
            self._attached_paths.append(path_str)

        is_dir = resolved.is_dir()
        is_file = resolved.is_file()

        # Folders become the active project; files stay attached for reading.
        if is_dir and self._project_manager is not None:
            outcome = self._project_manager.set_project(path_str)
            status = getattr(outcome, "status", "")
            if status != "done":
                msg = str(
                    getattr(outcome, "voice_summary", "")
                    or f"Não foi possível anexar projeto: {path_str}"
                )
                self._bridge.emit_event(
                    LogAppended(
                        ts=time.time(),
                        speaker="sys",
                        text=msg,
                        level="warning",
                    )
                )

        preview = ""
        if is_file and resolved.suffix.lower() in self._READABLE_SUFFIXES:
            try:
                text = resolved.read_text(encoding="utf-8", errors="replace")
                if len(text) > self._MAX_ATTACH_CHARS:
                    text = text[: self._MAX_ATTACH_CHARS] + "\n…[truncado]"
                preview = text
            except OSError as exc:
                preview = f"(falha ao ler arquivo: {exc})"

        self._event_bus.publish(
            BaseEvent(
                event_type="path_attached",
                payload={
                    "path": path_str,
                    "is_dir": is_dir,
                    "is_file": is_file,
                    "has_preview": bool(preview),
                },
            )
        )
        self._bridge.emit_event(
            LogAppended(
                ts=time.time(),
                speaker="sys",
                text=f"Anexo: {path_str}",
                level="info",
            )
        )
        if preview:
            title = resolved.name
            self._bridge.emit_event(
                ContentReady(
                    kind="markdown",
                    title=f"Arquivo: {title}",
                    markdown_body=preview,
                    metadata={"path": path_str, "source": "hud_drop"},
                )
            )

        # Push attachment into Live context so voice/tools can read it.
        note = (
            f"[Sistema] Pasta anexada ao contexto do projeto: {path_str}"
            if is_dir
            else f"[Sistema] Arquivo anexado ao contexto: {path_str}"
        )
        if preview and not is_dir:
            note = (
                f"{note}\n\nConteúdo (para leitura):\n"
                f"```\n{preview}\n```"
            )
        self._notify_live_attachment(note)

    def handle_command(self, cmd: UiCommand) -> None:
        """Translate a UiCommand dispatched by the HUD into runtime actions."""
        if isinstance(cmd, CancelJob):
            if self._job_runtime is not None:
                self._schedule_coro(
                    self._job_runtime.cancel(cmd.job_id, reason="hud_button")
                )
            return

        if isinstance(cmd, OpenJobArtifact):
            self._handle_open_job_artifact(cmd.job_id)
            return

        if isinstance(cmd, TogglePTT):
            if self._voice_host is not None and hasattr(
                self._voice_host, "handle_hotkey"
            ):
                self._call_maybe_async(self._voice_host.handle_hotkey, "ptt")
            self._event_bus.publish(
                BaseEvent(
                    event_type="ptt_toggled",
                    payload={"active": bool(cmd.active), "source": "hud"},
                )
            )
            return

        if isinstance(cmd, SetAudioProfile):
            if cmd.profile not in _VALID_AUDIO_PROFILES:
                raise ValueError(
                    f"Unsupported audio profile: {cmd.profile!r}"
                )
            if self._voice_host is not None and hasattr(
                self._voice_host, "set_audio_profile"
            ):
                self._call_maybe_async(
                    self._voice_host.set_audio_profile,
                    cmd.profile,
                )
            else:
                with self._lock:
                    self._audio_profile = cmd.profile
                    ui_ev = VoiceStateChanged(
                        state=self._voice_state,
                        profile=self._audio_profile,
                        muted=self._muted,
                    )
                self._bridge.emit_event(ui_ev)
            return

        if isinstance(cmd, InterruptSpeech):
            if self._voice_host is not None and hasattr(
                self._voice_host, "interrupt"
            ):
                self._call_maybe_async(
                    self._voice_host.interrupt,
                    reason="hud_button",
                )
            else:
                with self._lock:
                    if not self._muted:
                        self._voice_state = "LISTENING"
                    ui_ev = VoiceStateChanged(
                        state=self._voice_state,
                        profile=self._audio_profile,
                        muted=self._muted,
                    )
                self._bridge.emit_event(ui_ev)
            return

        if isinstance(cmd, ToggleMute):
            if self._voice_host is not None and hasattr(
                self._voice_host, "handle_hotkey"
            ):
                self._call_maybe_async(self._voice_host.handle_hotkey, "mute")
            else:
                with self._lock:
                    self._muted = not self._muted
                    self._voice_state = "MUTED" if self._muted else "LISTENING"
                    ui_ev = VoiceStateChanged(
                        state=self._voice_state,
                        profile=self._audio_profile,
                        muted=self._muted,
                    )
                self._bridge.emit_event(ui_ev)
            return

        if isinstance(cmd, ResolveConfirm):
            with self._lock:
                resolver = self._pending_confirms.pop(cmd.request_id, None)

            if resolver is not None:
                self._resolve_confirm_target(resolver, cmd.approved)

            # Prefer router resume so Level 1 voice confirms actually start the job.
            router = self._router
            if router is None and self._voice_host is not None:
                router = getattr(self._voice_host, "router", None)
            if router is not None and hasattr(router, "resume_confirm"):
                self._call_maybe_async(
                    router.resume_confirm,
                    cmd.request_id,
                    bool(cmd.approved),
                )
                return

            # Fallback: resolve policy directly with the real job_id when known.
            policy = self._confirm_policy
            if policy is None and router is not None:
                policy = getattr(router, "_confirm_policy", None)
            pending = None
            if policy is not None and hasattr(policy, "resolve_request"):
                pending = policy.resolve_request(
                    cmd.request_id,
                    bool(cmd.approved),
                    reason="hud_approved" if cmd.approved else "hud_denied",
                )
            payload = {
                "request_id": cmd.request_id,
                "job_id": (
                    pending.job_id
                    if pending is not None and getattr(pending, "job_id", "")
                    else cmd.request_id
                ),
                "approved": cmd.approved,
            }
            if pending is None:
                # Avoid double-writing when ConfirmPolicy already emitted.
                if self._ledger is not None:
                    self._ledger.append("confirm_resolved", payload)
                self._event_bus.publish(
                    BaseEvent(event_type="confirm_resolved", payload=payload)
                )
            return

        if isinstance(cmd, SubmitUserText):
            clean = cmd.text.strip()
            if not clean:
                return
            if self._voice_host is not None:
                if hasattr(self._voice_host, "submit_text_command"):
                    self._call_maybe_async(
                        self._voice_host.submit_text_command,
                        clean,
                    )
                    return
                if hasattr(self._voice_host, "handle_input_transcript"):
                    self._schedule_coro(
                        self._forward_transcript_and_live(self._voice_host, clean)
                    )
                    self._event_bus.publish(
                        BaseEvent(
                            event_type="user_said",
                            payload={"text": clean, "source": "hud"},
                        )
                    )
                    return

            self._event_bus.publish(
                BaseEvent(
                    event_type="user_said",
                    payload={"text": clean, "source": "hud"},
                )
            )
            return

        if isinstance(cmd, SelectProject):
            if self._project_manager is not None:
                target = (cmd.path or cmd.name or "").strip()
                outcome = self._project_manager.set_project(target)
                status = getattr(outcome, "status", "done")
                if status != "done":
                    msg = str(
                        getattr(outcome, "voice_summary", "")
                        or f"Falha ao selecionar projeto: {target}"
                    )
                    logger.warning("SelectProject failed (%s): %s", status, msg)
                    self._bridge.emit_event(
                        LogAppended(
                            ts=time.time(),
                            speaker="sys",
                            text=msg,
                            level="warning",
                        )
                    )
                return

            payload = {"name": cmd.name, "project": cmd.name, "path": cmd.path}
            if self._ledger is not None:
                self._ledger.append("project_changed", payload)
            self._event_bus.publish(
                BaseEvent(event_type="project_changed", payload=payload)
            )
            return

        if isinstance(cmd, AttachPath):
            self._handle_attach_path(cmd.path)
            return

        if isinstance(cmd, RequestShutdown):
            self._event_bus.publish(
                BaseEvent(
                    event_type="shutdown_requested",
                    payload={"source": "hud"},
                )
            )
            if self._on_shutdown is not None:
                self._call_maybe_async(self._on_shutdown)
            elif self._voice_host is not None and hasattr(
                self._voice_host, "stop"
            ):
                self._call_maybe_async(self._voice_host.stop)
            return

    @staticmethod
    def _resolve_confirm_target(resolver: ConfirmResolver, approved: bool) -> None:
        if isinstance(resolver, asyncio.Future):
            if not resolver.done():
                fut_loop = resolver.get_loop()
                if fut_loop.is_running():
                    fut_loop.call_soon_threadsafe(resolver.set_result, approved)
                else:
                    resolver.set_result(approved)
            return

        if isinstance(resolver, concurrent.futures.Future):
            if not resolver.done():
                resolver.set_result(approved)
            return

        resolver(approved)


__all__ = [
    "CommandHandler",
    "ConfirmResolver",
    "UiBridgeProtocol",
    "NullUiBridge",
    "QtUiBridge",
    "HudRuntimeWiring",
]
