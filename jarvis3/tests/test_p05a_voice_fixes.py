"""P0.5a hardening tests for VoiceHost and HotkeyManager."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import struct
import threading
from typing import Any

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.store import SessionLedger
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.router import OrchestratorRouter
from jarvis3.voice import (
    CAPTURE_CHUNK_SAMPLES,
    CAPTURE_SAMPLE_RATE,
    PLAYBACK_SAMPLE_RATE,
    PLAYBACK_SLICE_BYTES,
    BargeInEngine,
    FakeLiveSession,
    LiveClient,
    LiveFrame,
    MockAudioIO,
    ToolCallRequest,
    VoiceHost,
)
from jarvis3.voice.hotkeys import DEFAULT_HOTKEY_BINDINGS, HotkeyManager, _WIN_VK_MAP


def _make_sine_pcm(
    num_samples: int = CAPTURE_CHUNK_SAMPLES,
    *,
    freq_hz: float = 440.0,
    sr: int = CAPTURE_SAMPLE_RATE,
    amplitude: float = 0.4,
) -> bytes:
    amp = int(32767 * max(0.0, min(1.0, amplitude)))
    samples = [
        int(amp * math.sin(2.0 * math.pi * freq_hz * i / sr))
        for i in range(num_samples)
    ]
    return struct.pack(f"<{len(samples)}h", *samples)


def _build_host_stack(
    tmp_path: Path,
    *,
    profile: str = "notebook_headset",
    tail_ms: float = 250.0,
    mock_duration_s: float = 0.05,
    voice_enabled: bool = False,
    local_stop_enabled: bool = True,
    local_stop_blocks: int = 3,
    local_transcript_fn: Any = None,
    stream_mic_while_speaking: bool = False,
    greet_on_start: bool = False,
) -> dict[str, Any]:
    event_bus = EventBus()
    ledger = SessionLedger(tmp_path / "session_ledger.jsonl")
    registry = AdapterRegistry()
    registry.register_instance(
        "mock_adapter",
        MockAdapter(
            name="mock_adapter",
            duration_s=mock_duration_s,
            voice_summary="Tarefa concluída.",
        ),
    )
    registry.register_team("mock", primary="mock_adapter")

    job_runtime = JobRuntime(registry, event_bus=event_bus, ledger=ledger)
    narrator = Narrator(event_bus=event_bus, job_runtime=job_runtime, ledger=ledger)
    router = OrchestratorRouter(job_runtime=job_runtime, narrator=narrator, ledger=ledger)
    audio_io = MockAudioIO()
    barge_in = BargeInEngine(
        profile=profile,
        auto_switch=False,
        required_speech_blocks=2,
        voice_enabled=voice_enabled,
        local_stop_enabled=local_stop_enabled,
        local_stop_blocks=local_stop_blocks,
        local_transcript_fn=local_transcript_fn,
    )
    session = FakeLiveSession()
    live_client = LiveClient(session_factory=lambda _h: session)
    host = VoiceHost(
        live_client=live_client,
        audio_io=audio_io,
        barge_in=barge_in,
        router=router,
        narrator=narrator,
        job_runtime=job_runtime,
        ledger=ledger,
        event_bus=event_bus,
        tail_ms=tail_ms,
        stream_mic_while_speaking=stream_mic_while_speaking,
        greet_on_start=greet_on_start,
    )
    return {
        "host": host,
        "session": session,
        "live_client": live_client,
        "audio_io": audio_io,
        "barge_in": barge_in,
        "router": router,
        "narrator": narrator,
        "job_runtime": job_runtime,
        "ledger": ledger,
        "event_bus": event_bus,
    }


@pytest.mark.asyncio
async def test_interrupted_flag_discards_inflight_audio_until_turn_complete(
    tmp_path: Path,
) -> None:
    """After interrupt(), subsequent audio_pcm and output_transcript frames are discarded
    until turn_complete arrives, without recording a duplicate jarvis_spoke event.
    """
    stack = _build_host_stack(tmp_path)
    host: VoiceHost = stack["host"]
    audio_io: MockAudioIO = stack["audio_io"]
    ledger: SessionLedger = stack["ledger"]
    event_bus: EventBus = stack["event_bus"]

    spoken_events: list[BaseEvent] = []
    event_bus.subscribe("jarvis_spoke", spoken_events.append)

    await host.start()
    try:
        # Start speaking turn.
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x10\x20" * PLAYBACK_SLICE_BYTES,
                output_transcript="Início da resposta...",
            )
        )
        assert host.state == "SPEAKING"
        assert audio_io.is_playing()

        # Trigger barge-in interrupt.
        await host.interrupt(reason="hotkey")
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()
        assert len(spoken_events) == 1
        assert spoken_events[0].payload["interrupted"] is True

        # Trailing frames from the interrupted turn MUST be discarded.
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x30\x40" * PLAYBACK_SLICE_BYTES,
                output_transcript="resto que já estava no socket",
            )
        )
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()
        assert audio_io.pending_playback_slices == 0

        # turn_complete clears _interrupted without logging a second jarvis_spoke.
        await host.process_frame(LiveFrame(turn_complete=True))
        assert host.state == "LISTENING"
        assert len(spoken_events) == 1
        ledger_spoke = [e for e in ledger.read_all() if e.event_type == "jarvis_spoke"]
        assert len(ledger_spoke) == 1

        # Next fresh turn plays normally and transitions back to SPEAKING.
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x50\x60" * PLAYBACK_SLICE_BYTES,
                output_transcript="Novo turno limpo.",
            )
        )
        assert host.state == "SPEAKING"
        assert audio_io.is_playing()
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_multiple_tool_calls_keep_inflight_scope_positive_between_calls(
    tmp_path: Path,
) -> None:
    """When a single LiveFrame carries multiple tool_calls, inflight_tool_calls stays > 0
    between the 1st and 2nd tool call and drops to 0 only after all responses are sent.
    """
    stack = _build_host_stack(tmp_path)
    host: VoiceHost = stack["host"]
    live_client: LiveClient = stack["live_client"]
    session: FakeLiveSession = stack["session"]

    observed_inflight_on_dispatch: list[int] = []
    observed_inflight_after_response: list[int] = []
    safe_send_between_calls: list[bool] = []

    original_dispatch = host.router.dispatch_tool_call
    original_send_tool_response = live_client.send_tool_response

    async def spy_dispatch(name: str, args: dict[str, Any]):
        observed_inflight_on_dispatch.append(live_client.inflight_tool_calls)
        return await original_dispatch(name, args)

    async def spy_send_tool_response(call_id: str, name: str, response: dict[str, Any]) -> bool:
        ok = await original_send_tool_response(call_id, name, response)
        observed_inflight_after_response.append(live_client.inflight_tool_calls)
        # Attempt a client_content send right after the first tool response: MUST be refused!
        safe_send_between_calls.append(
            await live_client.safe_send_client_content("nudge entre tools")
        )
        return ok

    host.router.dispatch_tool_call = spy_dispatch  # type: ignore[method-assign]
    live_client.send_tool_response = spy_send_tool_response  # type: ignore[method-assign]

    await host.start()
    try:
        frame = LiveFrame(
            tool_calls=(
                ToolCallRequest(call_id="tc-1", name="mock", args={"job_id": "job-multi-1"}),
                ToolCallRequest(call_id="tc-2", name="mock", args={"job_id": "job-multi-2"}),
            )
        )
        # Mark open tool calls on FakeLiveSession as receive() would.
        session.open_tool_calls.update({"tc-1", "tc-2"})

        await host.process_frame(frame)

        assert observed_inflight_on_dispatch == [2, 2]
        assert observed_inflight_after_response == [2, 2]
        assert safe_send_between_calls == [False, False]
        assert live_client.inflight_tool_calls == 0
        assert len(session.sent_tool_responses) == 2
        assert session.sent_client_contents == []
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_voice_host_publishes_state_user_said_and_jarvis_spoke_on_event_bus(
    tmp_path: Path,
) -> None:
    """VoiceHost publishes voice_state_changed, user_said, and jarvis_spoke on EventBus."""
    stack = _build_host_stack(tmp_path)
    host: VoiceHost = stack["host"]
    event_bus: EventBus = stack["event_bus"]

    state_events: list[BaseEvent] = []
    user_events: list[BaseEvent] = []
    jarvis_events: list[BaseEvent] = []
    event_bus.subscribe("voice_state_changed", state_events.append)
    event_bus.subscribe("user_said", user_events.append)
    event_bus.subscribe("jarvis_spoke", jarvis_events.append)

    await host.start()
    try:
        await host.handle_input_transcript("Olá Jarvis, tudo bem?")
        await host.process_frame(
            LiveFrame(
                audio_pcm=b"\x01\x02" * PLAYBACK_SLICE_BYTES,
                output_transcript="Tudo ótimo por aqui!",
            )
        )
        await host.process_frame(LiveFrame(turn_complete=True))

        # Mute and unmute transitions.
        await host.handle_hotkey("mute")
        await host.handle_hotkey("mute")
    finally:
        await host.stop()

    states = [ev.payload["state"] for ev in state_events]
    assert states == ["LISTENING", "SPEAKING", "LISTENING", "MUTED", "LISTENING", "IDLE"]
    assert state_events[3].payload["muted"] is True
    assert state_events[4].payload["muted"] is False
    assert all(ev.payload["profile"] == "notebook_headset" for ev in state_events)

    assert len(user_events) == 1
    assert user_events[0].payload["text"] == "Olá Jarvis, tudo bem?"
    assert user_events[0].payload["mode"] == "companion"

    assert len(jarvis_events) == 1
    assert jarvis_events[0].payload["text"] == "Tudo ótimo por aqui!"
    assert jarvis_events[0].payload["interrupted"] is False


@pytest.mark.asyncio
async def test_mic_audio_blocked_while_speaking_by_default_both_profiles(
    tmp_path: Path,
) -> None:
    """Default (stream_mic_while_speaking=False): never forward mic during SPEAKING/tail.

    Matches Jarvis 2.0 and stops Live from hearing its own playback / cutting mid-sentence.
    After the tail expires, mic audio flows again on both profiles.
    """
    playback = _make_sine_pcm(
        int(PLAYBACK_SAMPLE_RATE * 0.05),
        freq_hz=500.0,
        sr=PLAYBACK_SAMPLE_RATE,
        amplitude=0.5,
    )
    echo_chunk = _make_sine_pcm(
        CAPTURE_CHUNK_SAMPLES,
        freq_hz=500.0,
        sr=CAPTURE_SAMPLE_RATE,
        amplitude=0.25,
    )

    for profile, folder in (("speakers", "sp"), ("notebook_headset", "hs")):
        stack = _build_host_stack(tmp_path / folder, profile=profile, tail_ms=120.0)
        host: VoiceHost = stack["host"]
        session: FakeLiveSession = stack["session"]

        await host.start()
        try:
            await host.process_frame(
                LiveFrame(audio_pcm=playback, output_transcript="Falando")
            )
            assert host.state == "SPEAKING"
            interrupted = await host.handle_mic_chunk(echo_chunk)
            assert interrupted is False
            assert session.sent_audio == []

            await host.process_frame(LiveFrame(turn_complete=True))
            assert host.state == "LISTENING"
            interrupted_tail = await host.handle_mic_chunk(echo_chunk)
            assert interrupted_tail is False
            assert session.sent_audio == []

            await asyncio.sleep(0.15)
            await host.handle_mic_chunk(echo_chunk)
            assert len(session.sent_audio) == 1
        finally:
            await host.stop()


@pytest.mark.asyncio
async def test_local_stop_and_transcript_and_hotkey_while_mic_blocked_from_live(
    tmp_path: Path,
) -> None:
    """Golden Path #4 paths: mic stays off Live during SPEAKING, but stop still works.

    Covers (1) local phrase hook, (2) transcript "para", (3) ESC hotkey.
    voice_enabled stays False; stream_mic_while_speaking stays False.
    """
    playback = _make_sine_pcm(
        int(PLAYBACK_SAMPLE_RATE * 0.05),
        freq_hz=500.0,
        sr=PLAYBACK_SAMPLE_RATE,
        amplitude=0.5,
    )
    quiet = _make_sine_pcm(
        CAPTURE_CHUNK_SAMPLES,
        freq_hz=180.0,
        sr=CAPTURE_SAMPLE_RATE,
        amplitude=0.01,
    )
    stop_marker = _make_sine_pcm(
        CAPTURE_CHUNK_SAMPLES,
        freq_hz=2200.0,
        sr=CAPTURE_SAMPLE_RATE,
        amplitude=0.4,
    )

    def fake_local_stt(pcm: bytes) -> str | None:
        return "Para." if pcm == stop_marker else None

    stack = _build_host_stack(
        tmp_path / "gp4",
        profile="notebook_headset",
        voice_enabled=False,
        local_stop_enabled=False,
        local_transcript_fn=fake_local_stt,
        stream_mic_while_speaking=False,
    )
    host: VoiceHost = stack["host"]
    session: FakeLiveSession = stack["session"]
    audio_io: MockAudioIO = stack["audio_io"]
    ledger: SessionLedger = stack["ledger"]
    event_bus: EventBus = stack["event_bus"]

    barge_events: list[BaseEvent] = []
    event_bus.subscribe("barge_in_triggered", barge_events.append)

    await host.start()
    try:
        # Case A: local stop-phrase detector while mic blocked from Live.
        await host.process_frame(
            LiveFrame(audio_pcm=playback * 2, output_transcript="História do TCP...")
        )
        assert host.state == "SPEAKING"
        assert await host.handle_mic_chunk(quiet) is False
        assert session.sent_audio == []
        assert await host.handle_mic_chunk(stop_marker) is True
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()
        # Only the post-interrupt chunk may be forwarded (so Live hears the stop).
        assert len(session.sent_audio) == 1
        await host.process_frame(LiveFrame(turn_complete=True))
        session.sent_audio.clear()

        # Case B: transcript stop command "para" (Live/HUD path).
        await host.process_frame(
            LiveFrame(audio_pcm=playback * 2, output_transcript="Continuando...")
        )
        assert host.state == "SPEAKING"
        assert await host.handle_input_transcript("para") is True
        assert host.state == "LISTENING"
        assert session.sent_audio == []
        await host.process_frame(LiveFrame(turn_complete=True))

        # Case C: ESC hotkey.
        await host.process_frame(
            LiveFrame(audio_pcm=playback * 2, output_transcript="Mais uma vez...")
        )
        assert host.state == "SPEAKING"
        await host.handle_hotkey("interrupt")
        assert host.state == "LISTENING"
        assert not audio_io.is_playing()
    finally:
        await host.stop()

    interrupted = [
        e
        for e in ledger.read_all()
        if e.event_type == "jarvis_spoke" and e.payload.get("interrupted") is True
    ]
    assert len(interrupted) == 3
    assert [e.payload["reason"] for e in barge_events] == [
        "stop_command",
        "stop_command",
        "hotkey",
    ]


@pytest.mark.asyncio
async def test_local_stop_energy_interrupts_without_streaming_echo_first(
    tmp_path: Path,
) -> None:
    """EchoGuard local_stop cuts SPEAKING without pre-interrupt mic streaming to Live."""
    playback = _make_sine_pcm(
        int(PLAYBACK_SAMPLE_RATE * 0.05),
        freq_hz=500.0,
        sr=PLAYBACK_SAMPLE_RATE,
        amplitude=0.5,
    )
    voice = _make_sine_pcm(
        CAPTURE_CHUNK_SAMPLES,
        freq_hz=1800.0,
        sr=CAPTURE_SAMPLE_RATE,
        amplitude=0.35,
    )
    stack = _build_host_stack(
        tmp_path / "local_energy",
        profile="notebook_headset",
        voice_enabled=False,
        local_stop_enabled=True,
        local_stop_blocks=3,
        stream_mic_while_speaking=False,
    )
    host: VoiceHost = stack["host"]
    session: FakeLiveSession = stack["session"]

    await host.start()
    try:
        await host.process_frame(
            LiveFrame(audio_pcm=playback * 2, output_transcript="Falando longo...")
        )
        assert host.state == "SPEAKING"
        assert await host.handle_mic_chunk(voice) is False
        assert await host.handle_mic_chunk(voice) is False
        assert session.sent_audio == []
        assert await host.handle_mic_chunk(voice) is True
        assert host.state == "LISTENING"
        assert len(session.sent_audio) == 1  # only after interrupt
    finally:
        await host.stop()

    barge = [
        e for e in stack["ledger"].read_all() if e.event_type == "jarvis_spoke"
    ]
    assert barge[-1].payload["interrupted"] is True
    assert barge[-1].payload["reason"] == "local_stop"


@pytest.mark.asyncio
async def test_hotkey_manager_attach_loop_dispatches_async_from_worker_thread() -> None:
    """HotkeyManager default ptt is 'F8' (with F8/RCTRL VK codes) and trigger('interrupt')
    called from a real threading.Thread executes async callbacks on the attached loop.
    """
    assert DEFAULT_HOTKEY_BINDINGS["ptt"] == "F8"
    assert _WIN_VK_MAP["F8"] == 0x77
    assert _WIN_VK_MAP["RCTRL"] == 0xA3

    loop = asyncio.get_running_loop()
    hotkeys = HotkeyManager()
    assert hotkeys.get_binding("ptt") == "F8"
    hotkeys.attach_loop(loop)

    done_event = asyncio.Event()
    called_in_loop_thread: list[int] = []
    loop_thread_id = threading.get_ident()

    async def on_interrupt() -> None:
        called_in_loop_thread.append(threading.get_ident())
        done_event.set()

    hotkeys.register("interrupt", on_interrupt)

    worker_thread_id: list[int] = []

    def worker() -> None:
        worker_thread_id.append(threading.get_ident())
        hotkeys.trigger("interrupt")

    t = threading.Thread(target=worker, name="test-hotkey-worker")
    t.start()
    t.join(timeout=2.0)

    await asyncio.wait_for(done_event.wait(), timeout=2.0)
    assert worker_thread_id and worker_thread_id[0] != loop_thread_id
    assert called_in_loop_thread == [loop_thread_id]


@pytest.mark.asyncio
async def test_submit_text_command_forwards_companion_text_to_live(tmp_path: Path) -> None:
    """submit_text_command processes HUD text and sends companion turns to Live."""
    stack = _build_host_stack(tmp_path)
    host: VoiceHost = stack["host"]
    session: FakeLiveSession = stack["session"]
    event_bus: EventBus = stack["event_bus"]

    user_events: list[BaseEvent] = []
    event_bus.subscribe("user_said", user_events.append)

    await host.start()
    try:
        accepted = await host.submit_text_command("  Me explica o que é asyncio?  ")
        assert accepted is True
        assert len(session.sent_client_contents) == 1
        assert session.sent_client_contents[0] == {
            "text": "Me explica o que é asyncio?",
            "turn_complete": True,
        }
        assert len(user_events) == 1
        assert user_events[0].payload["text"] == "Me explica o que é asyncio?"

        # Local profile switch command should NOT be sent as companion content to Live.
        switched = await host.submit_text_command("muda para caixa de som")
        assert switched is True
        assert host.barge_in.profile == "speakers"
        assert len(session.sent_client_contents) == 1
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_mic_stays_blocked_while_hardware_playback_still_draining_and_router_no_false_speakers(
    tmp_path: Path,
) -> None:
    """Hardware AudioIO still playing after turn_complete must keep mic gated + tail."""
    from jarvis3.config.loader import load_settings

    settings = load_settings()
    barge_cfg = (settings.get("voice") or {}).get("barge_in") or {}
    assert barge_cfg.get("local_stop_enabled") is False
    assert float(barge_cfg.get("tail_ms", 0)) >= 400.0

    stack = _build_host_stack(
        tmp_path / "hw",
        profile="notebook_headset",
        tail_ms=80.0,
        local_stop_enabled=False,
    )
    host: VoiceHost = stack["host"]
    audio: MockAudioIO = host.audio_io  # type: ignore[assignment]
    session: FakeLiveSession = stack["session"]
    router: OrchestratorRouter = host.router

    # Simulate SoundDeviceAudioIO async hardware playback draining.
    audio.drains_playback_async = True
    playback = _make_sine_pcm(
        int(PLAYBACK_SAMPLE_RATE * 0.05),
        freq_hz=500.0,
        sr=PLAYBACK_SAMPLE_RATE,
        amplitude=0.5,
    )
    echo_chunk = _make_sine_pcm(
        CAPTURE_CHUNK_SAMPLES,
        freq_hz=500.0,
        sr=CAPTURE_SAMPLE_RATE,
        amplitude=0.25,
    )

    await host.start()
    try:
        await host.process_frame(LiveFrame(audio_pcm=playback, output_transcript="Falando"))
        await host.process_frame(LiveFrame(turn_complete=True))
        assert host.state == "LISTENING"
        assert audio.is_playing() is True

        # Still draining on speaker: mic MUST stay blocked even after waiting > tail_ms.
        await asyncio.sleep(0.10)
        await host.handle_mic_chunk(echo_chunk)
        assert session.sent_audio == []

        # Hardware finishes draining -> wait tail_ms -> mic flows cleanly.
        audio.drain_playback()
        assert audio.is_playing() is False
        await asyncio.sleep(0.10)
        await host.handle_mic_chunk(echo_chunk)
        assert len(session.sent_audio) == 1

        # Casual mention of "caixa de som" must NOT switch profile.
        casual = router.classify_utterance(
            "Não deu muito certo o teste com a caixa de som aqui."
        )
        assert casual.kind == "companion"
        explicit = router.classify_utterance("muda para caixa de som")
        assert explicit.kind == "switch_audio_profile"
        assert explicit.profile == "speakers"
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_ready_greeting_is_sent_once_on_start(tmp_path: Path) -> None:
    stack = _build_host_stack(tmp_path, greet_on_start=True)
    host = stack["host"]
    session = stack["session"]
    await host.start()
    try:
        assert len(session.sent_client_contents) == 1
        text = session.sent_client_contents[0]["text"]
        assert "Pronto, o que posso ajudar?" in text
        assert "sotaque brasileiro" in text
        assert session.sent_client_contents[0]["turn_complete"] is True
    finally:
        await host.stop()
