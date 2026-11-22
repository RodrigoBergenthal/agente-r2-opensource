"""End-to-end tests for StallWatchdog, LiveClient, FakeLiveSession, and VoiceHost (P0.2)."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import struct
import time

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.contracts import JobSpec
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.store import SessionLedger
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.router import OrchestratorRouter
from jarvis3.voice import (
    CAPTURE_CHUNK_SAMPLES,
    CAPTURE_SAMPLE_RATE,
    PLAYBACK_SLICE_BYTES,
    BargeInEngine,
    FakeLiveSession,
    LiveClient,
    LiveFrame,
    MockAudioIO,
    StallWatchdog,
    ToolCallRequest,
    VoiceHost,
)


def _make_sine_pcm(
    num_samples: int = CAPTURE_CHUNK_SAMPLES,
    *,
    freq_hz: float = 440.0,
    sr: int = CAPTURE_SAMPLE_RATE,
    amplitude: float = 0.5,
) -> bytes:
    amp = int(32767 * max(0.0, min(1.0, amplitude)))
    samples = [
        int(amp * math.sin(2.0 * math.pi * freq_hz * i / sr))
        for i in range(num_samples)
    ]
    return struct.pack(f"<{len(samples)}h", *samples)


def _build_stack(
    tmp_path: Path,
    *,
    session_factory,
    mock_duration_s: float = 0.6,
    watchdog_timeout_s: float | None = None,
    profile: str = "notebook_headset",
):
    event_bus = EventBus()
    ledger = SessionLedger(tmp_path / "session_ledger.jsonl")
    registry = AdapterRegistry()
    mock_adapter = MockAdapter(
        name="mock_adapter",
        duration_s=mock_duration_s,
        voice_summary="Build do projeto finalizado com sucesso.",
    )
    registry.register_instance("mock_adapter", mock_adapter)
    registry.register_team("mock", primary="mock_adapter")

    job_runtime = JobRuntime(registry, event_bus=event_bus, ledger=ledger)
    narrator = Narrator(event_bus=event_bus, job_runtime=job_runtime, ledger=ledger)
    router = OrchestratorRouter(job_runtime=job_runtime, narrator=narrator, ledger=ledger)
    audio_io = MockAudioIO()
    barge_in = BargeInEngine(profile=profile, auto_switch=False, required_speech_blocks=2)
    live_client = LiveClient(session_factory=session_factory)
    watchdog = (
        StallWatchdog(timeout_s=watchdog_timeout_s, check_interval_s=0.02)
        if watchdog_timeout_s is not None
        else None
    )
    logs: list[str] = []
    host = VoiceHost(
        live_client=live_client,
        audio_io=audio_io,
        barge_in=barge_in,
        router=router,
        narrator=narrator,
        job_runtime=job_runtime,
        ledger=ledger,
        event_bus=event_bus,
        watchdog=watchdog,
        log_sink=logs.append,
    )
    return {
        "host": host,
        "live_client": live_client,
        "audio_io": audio_io,
        "barge_in": barge_in,
        "router": router,
        "narrator": narrator,
        "job_runtime": job_runtime,
        "ledger": ledger,
        "event_bus": event_bus,
        "watchdog": watchdog,
        "mock_adapter": mock_adapter,
        "logs": logs,
    }


@pytest.mark.asyncio
async def test_long_job_non_blocking_with_parallel_conversation_and_single_nudge(
    tmp_path: Path,
) -> None:
    """0.6s MockAdapter job returns 'started' in < 200ms while VoiceHost handles free conversation,
    then delivers exactly 1 nudge when LISTENING and inflight_tool_calls == 0.
    """
    session = FakeLiveSession()
    stack = _build_stack(tmp_path, session_factory=lambda _h: session, mock_duration_s=0.6)
    host: VoiceHost = stack["host"]
    job_runtime: JobRuntime = stack["job_runtime"]
    ledger: SessionLedger = stack["ledger"]
    audio_io: MockAudioIO = stack["audio_io"]

    await host.start()
    try:
        # 1. Dispatch a 0.6s tool_call via LiveFrame — must return 'started' in < 200 ms.
        t0 = time.perf_counter()
        session.push_frame(
            LiveFrame(
                tool_calls=(
                    ToolCallRequest(
                        call_id="tc-long-1",
                        name="mock",
                        args={"job_id": "job-long-1", "prompt": "rodar testes"},
                    ),
                )
            )
        )

        # Wait until tool response is sent.
        while not session.sent_tool_responses:
            await asyncio.sleep(0.01)
        dispatch_elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert dispatch_elapsed_ms < 200.0, f"Tool dispatch blocked for {dispatch_elapsed_ms:.1f} ms"
        assert session.sent_tool_responses[0]["call_id"] == "tc-long-1"
        assert session.sent_tool_responses[0]["response"]["status"] == "started"
        assert host.live_client.inflight_tool_calls == 0

        # 2. While the 0.6s job is STILL running, VoiceHost handles parallel user conversation + audio!
        snaps_mid = job_runtime.status("job-long-1")
        assert snaps_mid and not snaps_mid[0].state.is_terminal

        session.push_frame(LiveFrame(input_transcript="Enquanto isso, me conta uma novidade."))
        session.push_frame(
            LiveFrame(
                audio_pcm=b"\x01\x02" * 1200,
                output_transcript="Claro, vamos conversando enquanto roda.",
            )
        )
        await asyncio.sleep(0.05)

        assert host.state == "SPEAKING"
        assert audio_io.is_playing()
        user_events = [e for e in ledger.read_all() if e.event_type == "user_said"]
        assert any("novidade" in e.payload.get("text", "") for e in user_events)

        # Still running while speaking; finish Jarvis's turn so VoiceHost returns to LISTENING.
        session.push_frame(LiveFrame(turn_complete=True))
        await asyncio.sleep(0.05)
        assert host.state == "LISTENING"

        # 3. Wait for the 0.6s job to finish and verify exactly ONE nudge is sent.
        await job_runtime.wait("job-long-1", timeout=3.0)
        await asyncio.sleep(0.08)

        assert len(session.sent_client_contents) == 1
        assert "Build do projeto finalizado com sucesso." in session.sent_client_contents[0]["text"]

        # Calling flush_narrator again must NOT duplicate the nudge.
        extra = await host.flush_narrator()
        assert extra == 0
        assert len(session.sent_client_contents) == 1
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_anti_mid_tool_invariant_refuses_client_content() -> None:
    """safe_send_client_content refuses when inflight_tool_calls > 0 or disconnected,
    and FakeLiveSession raises RuntimeError if bypassed with an open tool_call.
    """
    session = FakeLiveSession()
    client = LiveClient(session_factory=lambda _h: session)

    # Disconnected -> returns False without error.
    assert await client.safe_send_client_content("oi") is False

    await client.connect()

    # Yield a frame with an open tool_call.
    session.push_frame(
        LiveFrame(tool_calls=(ToolCallRequest(call_id="tc-open", name="mock", args={}),))
    )
    session.push_eof()
    frames = [f async for f in client.receive()]
    assert len(frames) == 1
    assert "tc-open" in session.open_tool_calls

    # Direct bypass on FakeLiveSession MUST raise RuntimeError.
    with pytest.raises(RuntimeError, match="send_client_content"):
        await session.send_client_content("proibido durante tool_call")

    # LiveClient with inflight_tool_calls > 0 refuses cleanly and touches nothing.
    with client.tool_call_scope():
        assert client.inflight_tool_calls == 1
        sent = await client.safe_send_client_content("nudge bloqueado")
        assert sent is False
        assert session.sent_client_contents == []

    # After responding to the tool_call, safe_send_client_content succeeds.
    await client.send_tool_response("tc-open", "mock", {"status": "started"})
    assert "tc-open" not in session.open_tool_calls
    assert await client.safe_send_client_content("agora pode") is True
    assert len(session.sent_client_contents) == 1
    await client.close()


@pytest.mark.asyncio
async def test_barge_in_end_to_end_stop_command_headset_audio_and_hotkey(
    tmp_path: Path,
) -> None:
    """During SPEAKING, 'para', headset speech audio, and ESC hotkey each drain playback
    in < 200 ms, switch to LISTENING, publish barge_in_triggered, and record interrupted=True.
    """
    session = FakeLiveSession()
    stack = _build_stack(tmp_path, session_factory=lambda _h: session, profile="notebook_headset")
    host: VoiceHost = stack["host"]
    audio_io: MockAudioIO = stack["audio_io"]
    ledger: SessionLedger = stack["ledger"]
    event_bus: EventBus = stack["event_bus"]
    # Explicitly enable energy barge-in for Case B; production default is off.
    stack["barge_in"].set_voice_enabled(True)

    barge_events: list[BaseEvent] = []
    event_bus.subscribe("barge_in_triggered", barge_events.append)

    await host.start()
    try:
        # Case A: Stop command "para" while speaking.
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x10\x20" * (PLAYBACK_SLICE_BYTES * 2),
                output_transcript="Vou explicar detalhadamente...",
            )
        )
        assert host.state == "SPEAKING"
        assert audio_io.is_playing()

        t0 = time.perf_counter()
        await host.handle_input_transcript("para")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 200.0
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()
        # Server closes the interrupted turn before starting the next turn.
        await host.process_frame(LiveFrame(turn_complete=True))

        # Case B: Headset voice barge-in (2 sustained speech chunks).
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x10\x20" * (PLAYBACK_SLICE_BYTES * 2),
                output_transcript="Continuando a leitura...",
            )
        )
        assert host.state == "SPEAKING"
        loud_chunk = _make_sine_pcm(amplitude=0.6)
        t0 = time.perf_counter()
        first = await host.handle_mic_chunk(loud_chunk)
        second = await host.handle_mic_chunk(loud_chunk)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert first is False
        assert second is True
        assert elapsed_ms < 200.0
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()
        # Server closes the interrupted turn before starting Case C.
        await host.process_frame(LiveFrame(turn_complete=True))

        # Case C: ESC hotkey ("interrupt").
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x10\x20" * (PLAYBACK_SLICE_BYTES * 2),
                output_transcript="Mais uma resposta longa...",
            )
        )
        assert host.state == "SPEAKING"
        t0 = time.perf_counter()
        await host.handle_hotkey("interrupt")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert elapsed_ms < 200.0
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()

        # Verify ledger recorded 3 interrupted jarvis_spoke events and EventBus got 3 barge-ins.
        interrupted_events = [
            e
            for e in ledger.read_all()
            if e.event_type == "jarvis_spoke" and e.payload.get("interrupted") is True
        ]
        assert len(interrupted_events) == 3
        assert len(barge_events) == 3
        assert [e.payload["reason"] for e in barge_events] == [
            "stop_command",
            "voice_headset",
            "hotkey",
        ]

        # Manual voice profile switch also works and publishes audio_profile_changed.
        profile_events: list[BaseEvent] = []
        event_bus.subscribe("audio_profile_changed", profile_events.append)
        await host.handle_input_transcript("muda para caixa de som")
        assert host.barge_in.profile == "speakers"
        assert len(profile_events) == 1
        assert profile_events[0].payload["profile"] == "speakers"
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_reconnect_restores_context_from_ledger_when_unannounced_job_finished(
    tmp_path: Path,
) -> None:
    """Disconnect while a job finishes unannounced -> reconnect without valid resumption handle
    -> injects [SESSION RECOVERY] + resume phrase into the new FakeLiveSession and logs
    disconnect/reconnect in SessionLedger.
    """
    sessions: list[FakeLiveSession] = []

    def factory(handle: str | None) -> FakeLiveSession:
        # Reject any resumption handle to force SessionLedger recovery path.
        sess = FakeLiveSession(
            resumption_handle=handle,
            reject_resumption=bool(handle),
        )
        sessions.append(sess)
        return sess

    stack = _build_stack(tmp_path, session_factory=factory, mock_duration_s=0.05)
    host: VoiceHost = stack["host"]
    ledger: SessionLedger = stack["ledger"]

    await host.start()
    try:
        # Simulate server advertising a resumable handle earlier in the session.
        sessions[0].push_frame(
            LiveFrame(resumption_handle="stale-handle-123", resumable=True)
        )
        await asyncio.sleep(0.03)
        assert host.live_client.resumption_handle == "stale-handle-123"

        # Record a job that started and finished unannounced (simulating finish during drop).
        ledger.append(
            "job_started",
            {
                "job_id": "job-rec-1",
                "adapter": "mock_adapter",
                "intent": "rodar build",
                "workspace_id": "jarvis3",
            },
        )
        ledger.append(
            "job_done",
            {
                "job_id": "job-rec-1",
                "outcome_status": "done",
                "short_summary": "Build passou com 42 testes.",
                "announced": False,
            },
        )

        # Trigger disconnect directly on the active stream.
        sessions[0].push_disconnect("network_drop")
        await asyncio.sleep(0.1)

        # Should have opened a fresh session (rejected handle -> fallback fresh session).
        assert host.live_client.connect_count == 2
        active_session = host.live_client.session
        assert isinstance(active_session, FakeLiveSession)
        assert active_session is not sessions[0]
        assert host.state == "LISTENING"

        # New session must have received [SESSION RECOVERY] and the unannounced job resume phrase.
        assert len(active_session.sent_client_contents) == 1
        injected = active_session.sent_client_contents[0]["text"]
        assert "[SESSION RECOVERY]" in injected
        assert "job-rec-1" in injected
        assert "terminou enquanto a conexão caiu" in injected

        # Ledger must record disconnect and reconnect(resumed_handle=False, restored_from_ledger=True).
        events = ledger.read_all()
        disconnects = [e for e in events if e.event_type == "disconnect"]
        reconnects = [e for e in events if e.event_type == "reconnect"]
        assert len(disconnects) == 1
        assert disconnects[0].payload["reason"] == "network_drop"
        assert len(reconnects) == 1
        assert reconnects[0].payload["resumed_handle"] is False
        assert reconnects[0].payload["restored_from_ledger"] is True
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_stall_watchdog_triggers_live_stalled_and_reconnect(tmp_path: Path) -> None:
    """Silence after arm() fires live_stalled on EventBus and triggers reconnect."""
    sessions: list[FakeLiveSession] = []

    def factory(handle: str | None) -> FakeLiveSession:
        sess = FakeLiveSession(resumption_handle=handle)
        sessions.append(sess)
        return sess

    stack = _build_stack(
        tmp_path,
        session_factory=factory,
        watchdog_timeout_s=0.12,
    )
    host: VoiceHost = stack["host"]
    event_bus: EventBus = stack["event_bus"]
    ledger: SessionLedger = stack["ledger"]

    stalled_events: list[BaseEvent] = []
    reconnected_events: list[BaseEvent] = []
    event_bus.subscribe("live_stalled", stalled_events.append)
    event_bus.subscribe("live_reconnected", reconnected_events.append)

    await host.start()
    try:
        assert host.watchdog is not None
        # User speaks -> arms watchdog; FakeLiveSession stays silent (stalled).
        await host.handle_input_transcript("Qual é a previsão de hoje?")
        assert host.watchdog.awaiting_reply is True

        await asyncio.sleep(0.25)

        assert len(stalled_events) == 1
        assert len(reconnected_events) == 1
        assert host.live_client.connect_count >= 2
        assert any(
            e.event_type == "disconnect" and e.payload.get("reason") == "live_stalled"
            for e in ledger.read_all()
        )
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_phantom_korean_transcript_is_discarded_and_not_written_to_ledger(
    tmp_path: Path,
) -> None:
    """Non-Latin phantom transcripts like '나를 소원해졌대, 딱히' are filtered out before Ledger."""
    session = FakeLiveSession()
    stack = _build_stack(tmp_path, session_factory=lambda _h: session)
    host: VoiceHost = stack["host"]
    ledger: SessionLedger = stack["ledger"]

    await host.start()
    try:
        accepted_ghost = await host.handle_input_transcript("나를 소원해졌대, 딱히")
        assert accepted_ghost is False

        accepted_punct = await host.handle_input_transcript("... !!!")
        assert accepted_punct is False

        accepted_pt = await host.handle_input_transcript("Tudo certo, Jarvis!")
        assert accepted_pt is True

        user_events = [e for e in ledger.read_all() if e.event_type == "user_said"]
        assert len(user_events) == 1
        assert user_events[0].payload["text"] == "Tudo certo, Jarvis!"
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_stall_watchdog_touch_and_disarm_prevent_false_trigger() -> None:
    """touch() resets the timer and disarm() prevents on_stall() from firing."""
    fired = 0

    def _on_stall() -> None:
        nonlocal fired
        fired += 1

    wd = StallWatchdog(timeout_s=0.12, check_interval_s=0.02, on_stall=_on_stall)
    wd.start()
    try:
        wd.arm()
        for _ in range(3):
            await asyncio.sleep(0.06)
            wd.touch()
        assert fired == 0
        wd.disarm()
        await asyncio.sleep(0.2)
        assert fired == 0
    finally:
        await wd.stop()


@pytest.mark.asyncio
async def test_reconnect_with_valid_resumption_handle_skips_ledger_recovery(
    tmp_path: Path,
) -> None:
    """When the Live server accepts resumption_handle, reconnect records resumed_handle=True
    and does not inject redundant [SESSION RECOVERY] text.
    """
    received_handles: list[str | None] = []
    sessions: list[FakeLiveSession] = []

    def factory(handle: str | None) -> FakeLiveSession:
        received_handles.append(handle)
        sess = FakeLiveSession(resumption_handle=handle, reject_resumption=False)
        sessions.append(sess)
        return sess

    stack = _build_stack(tmp_path, session_factory=factory)
    host: VoiceHost = stack["host"]
    ledger: SessionLedger = stack["ledger"]

    await host.start()
    try:
        sessions[0].push_frame(
            LiveFrame(resumption_handle="valid-handle-999", resumable=True)
        )
        await asyncio.sleep(0.03)
        assert host.live_client.resumption_handle == "valid-handle-999"

        sessions[0].push_disconnect("brief_blip")
        await asyncio.sleep(0.1)

        assert received_handles == [None, "valid-handle-999"]
        assert sessions[1].sent_client_contents == []
        reconnects = [e for e in ledger.read_all() if e.event_type == "reconnect"]
        assert len(reconnects) == 1
        assert reconnects[0].payload["resumed_handle"] is True
        assert reconnects[0].payload["restored_from_ledger"] is False
    finally:
        await host.stop()
