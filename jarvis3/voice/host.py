"""VoiceHost coordinating Gemini Live, AudioIO, BargeInEngine, Router, Narrator, and Ledger."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Callable, Literal

from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.recovery import build_recovery_block, build_resume_phrase
from jarvis3.ledger.store import SessionLedger
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.router import OrchestratorRouter
from jarvis3.voice.audio_io import AudioIO, pcm_rms
from jarvis3.voice.barge_in import AudioProfile, BargeInEngine
from jarvis3.voice.echo_guard import is_valid_transcript
from jarvis3.voice.live_client import LiveClient, LiveDisconnectError, LiveFrame, ToolCallRequest
from jarvis3.voice.watchdog import StallWatchdog

logger = logging.getLogger(__name__)

VoiceState = Literal["IDLE", "LISTENING", "SPEAKING", "RECONNECTING", "MUTED"]


class VoiceHost:
    """Non-blocking voice host for Jarvis 3.0 P0.2.

    Guarantees:
    - The Live ``receive`` loop never blocks on long-running jobs.
    - ``send_client_content`` is never invoked while ``inflight_tool_calls > 0``.
    - Barge-in drains playback immediately (<= 50 ms) and records ``interrupted=True``.
    - Disconnects reconnect via resumption handle or fall back to SessionLedger recovery.
    """

    def __init__(
        self,
        live_client: LiveClient,
        audio_io: AudioIO,
        barge_in: BargeInEngine,
        router: OrchestratorRouter,
        narrator: Narrator,
        job_runtime: JobRuntime,
        ledger: SessionLedger,
        event_bus: EventBus,
        watchdog: StallWatchdog | None = None,
        log_sink: Callable[[str], None] | None = None,
        tail_ms: float = 250.0,
        enable_mic_loop: bool = True,
        stream_mic_while_speaking: bool = False,
        greet_on_start: bool = False,
    ) -> None:
        self.live_client = live_client
        self.audio_io = audio_io
        self.barge_in = barge_in
        self.router = router
        self.narrator = narrator
        self.job_runtime = job_runtime
        self.ledger = ledger
        self.event_bus = event_bus
        self.watchdog = watchdog
        self._log_sink = log_sink

        self.state: VoiceState = "IDLE"
        self._stopping = False
        self._interrupted: bool = False
        self._stream_mic_while_speaking: bool = bool(stream_mic_while_speaking)
        self._greet_on_start: bool = bool(greet_on_start)
        self._tail_ms: float = max(0.0, float(tail_ms))
        self._tail_until: float = 0.0
        self._enable_mic_loop: bool = bool(enable_mic_loop)
        self._audio_started: bool = False
        self._receive_task: asyncio.Task[None] | None = None
        self._mic_task: asyncio.Task[None] | None = None
        self._reconnect_lock = asyncio.Lock()
        self._current_output_chunks: list[str] = []
        self._last_recovery_block: str = ""
        self._last_resume_phrase: str = ""

        if self.watchdog is not None:
            self.watchdog.set_on_stall(self._on_stall)

        self._unsubscribers: list[Callable[[], None]] = [
            self.event_bus.subscribe(ev_type, self._on_job_terminal_event)
            for ev_type in ("job_done", "job_failed", "job_cancelled")
        ]

    @property
    def last_recovery_block(self) -> str:
        return self._last_recovery_block

    @property
    def last_resume_phrase(self) -> str:
        return self._last_resume_phrase

    def _set_state(self, new_state: VoiceState) -> None:
        if self.state == new_state:
            return
        self.state = new_state
        self.event_bus.publish(
            BaseEvent(
                event_type="voice_state_changed",
                payload={
                    "state": new_state,
                    "profile": self.barge_in.profile,
                    "muted": new_state == "MUTED",
                },
            )
        )

    def _log(self, message: str) -> None:
        if self._log_sink is not None:
            self._log_sink(message)
        else:
            logger.debug(message)

    async def start(self) -> None:
        """Connect the Live client, start AudioIO/Watchdog, and spawn receive & mic loops."""
        self._stopping = False
        self._interrupted = False
        self._tail_until = 0.0
        if not self._audio_started:
            audio_start = getattr(self.audio_io, "start", None)
            if callable(audio_start):
                try:
                    audio_start()
                    self._audio_started = True
                except Exception:
                    logger.exception("Failed to start AudioIO backend")
        if not self.live_client.connected:
            await self.live_client.connect()
        if self.state != "MUTED":
            self._set_state("LISTENING")
        if self.watchdog is not None:
            self.watchdog.set_on_stall(self._on_stall)
            self.watchdog.start()
        if self._receive_task is None or self._receive_task.done():
            self._receive_task = asyncio.create_task(
                self.run_receive_loop(),
                name="jarvis3:voice_host_receive",
            )
        if self._enable_mic_loop and (self._mic_task is None or self._mic_task.done()):
            self._mic_task = asyncio.create_task(
                self.run_mic_loop(),
                name="jarvis3:voice_host_mic",
            )
        self._log("VoiceHost started")
        await self._speak_ready_greeting()

    async def _speak_ready_greeting(self) -> None:
        """Ask Live to say one short ready line. Startup and process restart only."""
        if not self._greet_on_start or self._stopping or self.state == "MUTED":
            return
        if not self.live_client.connected:
            return
        try:
            await self.live_client.safe_send_client_content(
                (
                    "[SYSTEM] A sessão de voz acabou de iniciar. "
                    "Fale em voz alta, em português do Brasil, com sotaque brasileiro (pt-BR). "
                    "Nunca use sotaque de Portugal. "
                    "Diga exatamente esta frase, sem acrescentar nada: "
                    "\"Pronto, o que posso ajudar?\" "
                    "Não chame ferramentas. Não explique o sistema."
                ),
                turn_complete=True,
            )
        except Exception:
            logger.debug("Ready greeting skipped", exc_info=True)

    async def stop(self) -> None:
        """Stop mic & receive loops, watchdog, subscriptions, Live client, and AudioIO."""
        self._stopping = True
        self._interrupted = False
        self._tail_until = 0.0
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()

        if self.watchdog is not None:
            await self.watchdog.stop()

        mic_task = self._mic_task
        self._mic_task = None
        if mic_task is not None and not mic_task.done():
            mic_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await mic_task

        task = self._receive_task
        self._receive_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        await self.live_client.close()
        self.audio_io.close()
        self._audio_started = False
        self._set_state("IDLE")
        self._log("VoiceHost stopped")

    async def run_mic_loop(self) -> None:
        """Continuously read microphone chunks, publish audio_level, and forward to handle_mic_chunk."""
        while not self._stopping:
            try:
                chunk = await self.audio_io.read_chunk()
                if chunk is None:
                    await asyncio.sleep(0.01)
                    continue
                rms = pcm_rms(chunk)
                self.event_bus.publish(
                    BaseEvent(
                        event_type="audio_level",
                        payload={
                            "rms_norm": rms,
                            "ts_monotonic": time.monotonic(),
                        },
                    )
                )
                await self.handle_mic_chunk(chunk)
            except asyncio.CancelledError:
                raise
            except Exception:
                if self._stopping:
                    return
                logger.exception("Unexpected error in VoiceHost mic loop")
                await asyncio.sleep(0.05)

    async def run_receive_loop(self) -> None:
        """Continuously read LiveFrames, reconnecting on transient disconnects."""
        while not self._stopping:
            if not self.live_client.connected:
                await asyncio.sleep(0.01)
                continue
            try:
                async for frame in self.live_client.receive():
                    if self._stopping:
                        return
                    if self.watchdog is not None:
                        self.watchdog.touch()
                    await self.process_frame(frame)
                # Clean EOF from FakeLiveSession/stream when not stopping.
                return
            except asyncio.CancelledError:
                raise
            except LiveDisconnectError as exc:
                if self._stopping:
                    return
                await self.handle_disconnect(str(exc) or "live_disconnect")
            except Exception as exc:
                if self._stopping:
                    return
                logger.exception("Unexpected error in Live receive loop")
                await self.handle_disconnect(f"receive_error:{type(exc).__name__}")

    async def process_frame(self, frame: LiveFrame) -> None:
        """Process a single LiveFrame without ever blocking on long background jobs."""
        if frame.audio_pcm and not self._interrupted:
            if self.state != "MUTED":
                self._set_state("SPEAKING")
            self.barge_in.note_playback(frame.audio_pcm)
            await self.audio_io.write_playback(frame.audio_pcm)

        if frame.output_transcript and not self._interrupted:
            self._current_output_chunks.append(frame.output_transcript)
            if self.state == "LISTENING":
                self._set_state("SPEAKING")

        if frame.input_transcript:
            await self.handle_input_transcript(frame.input_transcript)

        if frame.tool_calls:
            with self.live_client.tool_call_scope(len(frame.tool_calls)):
                for tc in frame.tool_calls:
                    await self._handle_tool_call(tc, _scoped=True)

        if frame.turn_complete:
            if self.watchdog is not None:
                self.watchdog.disarm()
            if self._interrupted:
                self._interrupted = False
                self._current_output_chunks.clear()
            else:
                was_speaking = self.state == "SPEAKING" or bool(self._current_output_chunks)
                if self._current_output_chunks:
                    spoken = " ".join(
                        chunk.strip() for chunk in self._current_output_chunks if chunk.strip()
                    )
                    self._current_output_chunks.clear()
                    if spoken:
                        spoken_payload = {"text": spoken, "interrupted": False}
                        self.ledger.append("jarvis_spoke", spoken_payload)
                        self.event_bus.publish(
                            BaseEvent(event_type="jarvis_spoke", payload=dict(spoken_payload))
                        )
                if was_speaking and self._tail_ms > 0.0:
                    self._tail_until = time.monotonic() + (self._tail_ms / 1000.0)
            if self.state != "MUTED":
                self._set_state("LISTENING")
            await self.flush_narrator()

    async def _handle_tool_call(
        self,
        tc: ToolCallRequest,
        *,
        _scoped: bool = False,
    ) -> None:
        """Dispatch a tool call fast (< 200 ms) while holding inflight_tool_calls > 0."""
        scope = contextlib.nullcontext() if _scoped else self.live_client.tool_call_scope()
        with scope:
            outcome = await self.router.dispatch_tool_call(tc.name, tc.args)
            response_payload: dict[str, Any] = {
                "status": outcome.status,
                "voice_summary": outcome.voice_summary,
                "error_code": outcome.error_code,
                "recoverable": outcome.recoverable,
                "untrusted_payload": outcome.untrusted_payload,
                "meta": dict(outcome.meta),
            }
            await self.live_client.send_tool_response(tc.call_id, tc.name, response_payload)
            self._log(f"Tool call {tc.name} ({tc.call_id}) -> {outcome.status}")

    async def _process_user_text(self, text: str) -> tuple[bool, str | None]:
        """Validate, route, and record a user utterance. Returns (accepted, action_kind)."""
        if not is_valid_transcript(text):
            self._log(f"Discarded invalid/ghost transcript: {text!r}")
            return False, None

        clean = text.strip()
        jarvis_speaking = self.state == "SPEAKING"

        # Layer-2 stop command barge-in check first.
        barge_decision = self.barge_in.evaluate_transcript(
            clean,
            jarvis_speaking=jarvis_speaking,
        )
        if barge_decision.should_interrupt:
            await self.interrupt(
                reason=barge_decision.reason or "stop_command",
                latency_ms=barge_decision.latency_ms,
            )
            user_payload = {"text": clean, "mode": "companion"}
            self.ledger.append("user_said", user_payload)
            self.event_bus.publish(
                BaseEvent(event_type="user_said", payload=dict(user_payload))
            )
            return True, "stop_speaking"

        # Note utterance before classify so pending+affirm auto-approve sees it
        # when Live re-calls the mutating tool without confirmed=True.
        confirm_policy = getattr(self.router, "_confirm_policy", None)
        if confirm_policy is not None and hasattr(confirm_policy, "note_user_utterance"):
            confirm_policy.note_user_utterance(clean)

        action = self.router.classify_utterance(clean, jarvis_speaking=jarvis_speaking)
        user_payload = {"text": clean, "mode": action.mode}
        self.ledger.append("user_said", user_payload)
        self.event_bus.publish(
            BaseEvent(event_type="user_said", payload=dict(user_payload))
        )

        if action.kind == "stop_speaking":
            await self.interrupt(reason="stop_command")
            return True, action.kind

        if action.kind == "switch_audio_profile" and action.profile:
            self.set_audio_profile(action.profile)  # type: ignore[arg-type]
            return True, action.kind

        if action.kind == "cancel_job":
            await self.job_runtime.cancel(
                target=action.cancel_target or "latest",
                reason="user_voice",
            )
            return True, action.kind

        if action.kind == "status_query":
            if action.reply_text and self.live_client.connected:
                await self.live_client.safe_send_client_content(
                    action.reply_text,
                    turn_complete=True,
                )
            return True, action.kind

        if action.kind == "confirm_reply":
            outcome = await self.router.handle_voice_confirm_reply(clean)
            if outcome is not None:
                summary = outcome.voice_summary or (
                    "Confirmação recebida. Iniciando a edição."
                    if outcome.status == "started"
                    else "Ok, cancelei a edição."
                )
                if self.live_client.connected:
                    await self.live_client.safe_send_client_content(
                        (
                            f"[SYSTEM] Confirmação de edição resolvida localmente "
                            f"(status={outcome.status}, job_id={outcome.meta.get('job_id', '')}). "
                            f"{summary} Não chame code_agent edit de novo nem invente "
                            f"progresso — use job_status se o usuário perguntar."
                        ),
                        turn_complete=True,
                    )
                return True, action.kind

        start_research = getattr(self.router, "maybe_start_explicit_research", None)
        if callable(start_research):
            try:
                await start_research(clean)
            except Exception:
                logger.debug("Explicit research trigger failed", exc_info=True)

        # Regular companion turn: arm watchdog waiting for Live reply.
        if self.watchdog is not None:
            self.watchdog.arm()
        return True, action.kind

    async def handle_input_transcript(self, text: str) -> bool:
        """Validate, route, and record a user transcript. Returns False if filtered out."""
        accepted, _kind = await self._process_user_text(text)
        return accepted

    async def submit_text_command(self, text: str) -> bool:
        """Process text typed in the HUD; forward companion turns to Gemini Live when connected."""
        accepted, kind = await self._process_user_text(text)
        if not accepted:
            return False
        if kind == "companion" and self.live_client.connected:
            await self.live_client.safe_send_client_content(
                text.strip(),
                turn_complete=True,
            )
        return True

    async def handle_mic_chunk(self, pcm: bytes) -> bool:
        """Process a 20 ms microphone chunk, triggering barge-in if user speech is detected."""
        if self.state == "MUTED":
            return False

        was_speaking = self.state == "SPEAKING"
        in_tail = time.monotonic() < self._tail_until
        decision = self.barge_in.evaluate_audio(
            pcm,
            jarvis_speaking=was_speaking,
            in_tail=in_tail,
        )
        if decision.should_interrupt:
            self._tail_until = 0.0
            await self.interrupt(
                reason=decision.reason or "voice_barge_in",
                latency_ms=decision.latency_ms,
            )
            # After local interrupt, resume streaming so the user utterance reaches Live.
            if self.live_client.connected:
                await self.live_client.send_realtime_audio(pcm)
            return True

        # Mic is blocked from Live while SPEAKING/tail (echo guard). Still run a
        # LOCAL stop path so voice "Para"/"chega" cuts playback without forwarding
        # echo upstream — transcript stop alone cannot fire if Live never hears us.
        if was_speaking and (
            not self._stream_mic_while_speaking or self.barge_in.profile == "speakers"
        ):
            local_decision = self.barge_in.evaluate_local_stop(
                pcm,
                jarvis_speaking=True,
            )
            if local_decision.should_interrupt:
                self._tail_until = 0.0
                await self.interrupt(
                    reason=local_decision.reason or "local_stop",
                    latency_ms=local_decision.latency_ms,
                )
                if self.live_client.connected:
                    await self.live_client.send_realtime_audio(pcm)
                return True

        # Default (like Jarvis 2.0): do not stream mic while speaking, while the
        # hardware speaker buffer is still draining after turn_complete, or during
        # tail_ms — prevents Gemini Live from hearing its own playback.
        if not self._stream_mic_while_speaking:
            if (
                getattr(self.audio_io, "drains_playback_async", False)
                and self.audio_io.is_playing()
            ):
                if self._tail_ms > 0.0:
                    self._tail_until = max(
                        self._tail_until,
                        time.monotonic() + (self._tail_ms / 1000.0),
                    )
                return False
            if was_speaking or in_tail:
                return False

        if (
            self.barge_in.profile == "speakers"
            and (was_speaking or in_tail)
            and not decision.should_interrupt
        ):
            return False

        if self.live_client.connected:
            await self.live_client.send_realtime_audio(pcm)
        return decision.should_interrupt

    async def handle_hotkey(self, action: str) -> None:
        """Handle a voice hotkey ('interrupt', 'mute', 'ptt')."""
        norm = (action or "").strip().lower()
        if norm == "interrupt":
            decision = self.barge_in.trigger_hotkey()
            await self.interrupt(
                reason=decision.reason or "hotkey",
                latency_ms=decision.latency_ms,
            )
            return

        if norm == "mute":
            if self.state == "MUTED":
                self._set_state("LISTENING")
                muted = False
            else:
                self.audio_io.drain_playback()
                self._set_state("MUTED")
                muted = True
            self.event_bus.publish(
                BaseEvent(event_type="mute_toggled", payload={"muted": muted})
            )
            return

        if norm == "ptt":
            if self.state == "MUTED":
                self._set_state("LISTENING")
            elif self.state == "SPEAKING":
                await self.interrupt(reason="ptt")

    async def interrupt(
        self,
        *,
        reason: str = "barge_in",
        latency_ms: float | None = None,
    ) -> int:
        """Immediately drain playback (<= 50 ms), record interrupted turn, and switch to LISTENING."""
        t0 = time.perf_counter()
        self._interrupted = True
        self._tail_until = 0.0
        drained_slices = self.audio_io.drain_playback()
        drain_ms = (time.perf_counter() - t0) * 1000.0
        total_latency_ms = (
            float(latency_ms) if (latency_ms is not None and latency_ms > 0.0) else drain_ms
        )

        spoken = " ".join(
            chunk.strip() for chunk in self._current_output_chunks if chunk.strip()
        ).strip()
        self._current_output_chunks.clear()
        spoken_payload = {
            "text": spoken or "[interrompido]",
            "interrupted": True,
            "reason": reason,
        }
        self.ledger.append("jarvis_spoke", spoken_payload)
        self.event_bus.publish(
            BaseEvent(event_type="jarvis_spoke", payload=dict(spoken_payload))
        )

        if self.watchdog is not None:
            self.watchdog.disarm()
        if self.state != "MUTED":
            self._set_state("LISTENING")

        self.event_bus.publish(
            BaseEvent(
                event_type="barge_in_triggered",
                payload={
                    "reason": reason,
                    "drained_slices": drained_slices,
                    "drain_ms": round(drain_ms, 3),
                    "latency_ms": round(total_latency_ms, 3),
                },
            )
        )
        self._log(f"Barge-in triggered ({reason}), drained {drained_slices} slices in {drain_ms:.2f} ms")
        return drained_slices

    def set_audio_profile(self, profile: AudioProfile) -> AudioProfile:
        """Manually switch audio profile (never auto-switched) and publish event."""
        updated = self.barge_in.set_profile(profile, manual=True)
        self.event_bus.publish(
            BaseEvent(
                event_type="audio_profile_changed",
                payload={"profile": updated, "manual": True},
            )
        )
        self._log(f"Audio profile changed manually to {updated}")
        return updated

    async def handle_disconnect(self, reason: str = "disconnect") -> bool:
        """Record disconnect, reconnect via resumption handle or SessionLedger recovery."""
        async with self._reconnect_lock:
            prev_muted = self.state == "MUTED"
            self._interrupted = False
            self._tail_until = 0.0
            self._set_state("RECONNECTING")
            if self.watchdog is not None:
                self.watchdog.disarm()

            self.ledger.append("disconnect", {"reason": reason})
            self.event_bus.publish(
                BaseEvent(event_type="live_disconnected", payload={"reason": reason})
            )

            resumed_handle, _session = await self.live_client.reconnect()
            restored_from_ledger = not resumed_handle

            if restored_from_ledger:
                ledger_state = self.ledger.project_state()
                recovery_block = build_recovery_block(ledger_state)
                resume_phrase = build_resume_phrase(ledger_state)
                self._last_recovery_block = recovery_block
                self._last_resume_phrase = resume_phrase

                combined = f"{recovery_block}\n\n{resume_phrase}"
                sent = await self.live_client.safe_send_client_content(
                    combined,
                    turn_complete=True,
                )
                if not sent:
                    self.narrator.queue_resume_phrase(resume_phrase)

            self.ledger.append(
                "reconnect",
                {
                    "reason": reason,
                    "resumed_handle": resumed_handle,
                    "restored_from_ledger": restored_from_ledger,
                },
            )
            self._set_state("MUTED" if prev_muted else "LISTENING")
            self.event_bus.publish(
                BaseEvent(
                    event_type="live_reconnected",
                    payload={
                        "reason": reason,
                        "resumed_handle": resumed_handle,
                        "restored_from_ledger": restored_from_ledger,
                    },
                )
            )
            self._log(
                f"Reconnected (reason={reason}, resumed_handle={resumed_handle}, "
                f"restored_from_ledger={restored_from_ledger})"
            )
            return True

    async def flush_narrator(self) -> int:
        """Flush pending Narrator nudges ONLY when connected, idle in LISTENING, and no tools inflight."""
        if not self.live_client.connected:
            return 0

        async def _send_nudge(text: str) -> bool:
            return await self.live_client.safe_send_client_content(text, turn_complete=True)

        return await self.narrator.flush_if_safe(
            _send_nudge,
            inflight_tool_calls=self.live_client.inflight_tool_calls,
            voice_state=self.state,
        )

    async def _on_job_terminal_event(self, event: BaseEvent) -> None:
        if self._stopping:
            return
        await self.flush_narrator()

    async def _on_stall(self) -> None:
        if self._stopping:
            return
        timeout_s = self.watchdog.timeout_s if self.watchdog is not None else 0.0
        self.event_bus.publish(
            BaseEvent(event_type="live_stalled", payload={"timeout_s": timeout_s})
        )
        self._log(f"Live session stalled after {timeout_s}s; triggering reconnect")
        await self.handle_disconnect("live_stalled")
