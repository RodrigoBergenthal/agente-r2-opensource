"""P0.6 offline tests for GoogleGenAiLiveSession, LiveClient model ladder, and VoiceHost mic loop."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import struct
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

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
    BargeInEngine,
    FakeLiveSession,
    LiveClient,
    LiveSessionProtocol,
    MockAudioIO,
    ResumptionRejectedError,
    VoiceHost,
    pcm_rms,
)
from jarvis3.voice.live_client import GoogleGenAiLiveSession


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


class _FakeRawSdkSession:
    """In-memory stand-in for google.genai.live.AsyncSession."""

    def __init__(self, messages: list[Any] | None = None) -> None:
        self._batches: list[list[Any]] = [list(messages)] if messages else []
        self.sent_realtime_inputs: list[dict[str, Any]] = []
        self.sent_client_contents: list[dict[str, Any]] = []
        self.sent_tool_responses: list[dict[str, Any]] = []

    async def receive(self):
        if not self._batches:
            return
        batch = self._batches.pop(0)
        for msg in batch:
            yield msg

    async def send_realtime_input(self, **kwargs: Any) -> None:
        self.sent_realtime_inputs.append(kwargs)

    async def send_client_content(self, **kwargs: Any) -> None:
        self.sent_client_contents.append(kwargs)

    async def send_tool_response(self, **kwargs: Any) -> None:
        self.sent_tool_responses.append(kwargs)


class _FakeConnectCM:
    def __init__(
        self,
        raw_session: _FakeRawSdkSession | None = None,
        *,
        enter_error: Exception | None = None,
    ) -> None:
        self._raw_session = raw_session or _FakeRawSdkSession()
        self._enter_error = enter_error
        self.entered = False
        self.exited = False

    async def __aenter__(self) -> _FakeRawSdkSession:
        self.entered = True
        if self._enter_error is not None:
            raise self._enter_error
        return self._raw_session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.exited = True


class _FakeGenAiClient:
    """Minimal duck-typed google.genai.Client exposing ``client.aio.live.connect``."""

    def __init__(
        self,
        *,
        api_key: str,
        connect_handler: Any,
    ) -> None:
        self.api_key = api_key
        self.connect_calls: list[dict[str, Any]] = []

        def _connect(*, model: str, config: Any) -> _FakeConnectCM:
            self.connect_calls.append({"model": model, "config": config})
            return connect_handler(model, config)

        self.aio = SimpleNamespace(live=SimpleNamespace(connect=_connect))


@pytest.mark.asyncio
async def test_google_genai_live_session_translates_frames_and_sends_sdk_payloads() -> None:
    """GoogleGenAiLiveSession translates SDK messages to LiveFrame and sends properly typed payloads."""
    sdk_messages = [
        # Ignored metadata-only message (setup_complete)
        SimpleNamespace(setup_complete=SimpleNamespace()),
        # Audio + output transcript
        SimpleNamespace(
            server_content=SimpleNamespace(
                model_turn=SimpleNamespace(
                    parts=[
                        SimpleNamespace(
                            inline_data=SimpleNamespace(
                                data=b"\x01\x02\x03\x04",
                                mime_type="audio/pcm;rate=24000",
                            )
                        )
                    ]
                ),
                input_transcription=None,
                output_transcription=SimpleNamespace(text="Olá, tudo bem?"),
                turn_complete=False,
            ),
            tool_call=None,
            session_resumption_update=None,
        ),
        # Input transcript + turn_complete
        SimpleNamespace(
            server_content=SimpleNamespace(
                model_turn=None,
                input_transcription=SimpleNamespace(text="Jarvis, abre os testes"),
                output_transcription=None,
                turn_complete=True,
            ),
            tool_call=None,
            session_resumption_update=None,
        ),
        # Tool call
        SimpleNamespace(
            server_content=None,
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(
                        id="call-42",
                        name="run_tests",
                        args={"suite": "voice"},
                    )
                ]
            ),
            session_resumption_update=None,
        ),
        # Session resumption update
        SimpleNamespace(
            server_content=None,
            tool_call=None,
            session_resumption_update=SimpleNamespace(
                new_handle="resume-tok-777",
                resumable=True,
            ),
        ),
    ]

    raw_session = _FakeRawSdkSession(messages=sdk_messages)
    cm = _FakeConnectCM(raw_session=raw_session)
    created_clients: list[_FakeGenAiClient] = []

    def client_factory(api_key: str) -> _FakeGenAiClient:
        cli = _FakeGenAiClient(api_key=api_key, connect_handler=lambda _m, _c: cm)
        created_clients.append(cli)
        return cli

    tool_decls = [
        {
            "name": "run_tests",
            "description": "Run unit tests",
            "parameters": {"type": "OBJECT", "properties": {}},
        }
    ]

    session = GoogleGenAiLiveSession(
        api_key="test-key-offline",
        model="gemini-3.1-flash-live-preview",
        system_instruction="Você é o Jarvis.",
        tool_declarations=tool_decls,
        voice_name="Puck",
        resumption_handle="prev-handle-1",
        genai_client_factory=client_factory,
    )
    assert isinstance(session, LiveSessionProtocol)

    await session.connect()
    try:
        assert cm.entered is True
        assert len(created_clients) == 1
        assert created_clients[0].api_key == "test-key-offline"
        call = created_clients[0].connect_calls[0]
        assert call["model"] == "gemini-3.1-flash-live-preview"
        cfg = call["config"]
        assert cfg.system_instruction == "Você é o Jarvis."
        assert cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == "Puck"
        assert cfg.speech_config.language_code == "pt-BR"
        assert cfg.session_resumption.handle == "prev-handle-1"
        assert cfg.input_audio_transcription is not None
        assert cfg.output_audio_transcription is not None
        assert cfg.tools is not None

        frames = [frame async for frame in session.receive()]
        assert len(frames) == 4

        assert frames[0].audio_pcm == b"\x01\x02\x03\x04"
        assert frames[0].output_transcript == "Olá, tudo bem?"
        assert frames[0].turn_complete is False

        assert frames[1].input_transcript == "Jarvis, abre os testes"
        assert frames[1].turn_complete is True

        assert len(frames[2].tool_calls) == 1
        assert frames[2].tool_calls[0].call_id == "call-42"
        assert frames[2].tool_calls[0].name == "run_tests"
        assert frames[2].tool_calls[0].args == {"suite": "voice"}

        assert frames[3].resumption_handle == "resume-tok-777"
        assert frames[3].resumable is True

        # Verify outbound SDK methods
        pcm_in = _make_sine_pcm()
        await session.send_realtime_audio(pcm_in)
        assert len(raw_session.sent_realtime_inputs) == 1
        blob = raw_session.sent_realtime_inputs[0]["audio"]
        assert blob.data == pcm_in
        assert blob.mime_type == "audio/pcm;rate=16000"

        await session.send_client_content("Status do build?", turn_complete=True)
        assert raw_session.sent_client_contents == [
            {
                "turns": {"role": "user", "parts": [{"text": "Status do build?"}]},
                "turn_complete": True,
            }
        ]

        await session.send_tool_response("call-42", "run_tests", {"status": "started"})
        assert len(raw_session.sent_tool_responses) == 1
        fn_resps = raw_session.sent_tool_responses[0]["function_responses"]
        assert len(fn_resps) == 1
        assert fn_resps[0].id == "call-42"
        assert fn_resps[0].name == "run_tests"
        assert fn_resps[0].response == {"status": "started"}
    finally:
        await session.close()
    assert cm.exited is True


@pytest.mark.asyncio
async def test_live_client_model_ladder_falls_back_on_429_and_handles_resumption_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiveClient falls back to the 2nd model on 429 RESOURCE_EXHAUSTED, and raises/recovers on ResumptionRejectedError."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # 1. Missing API key raises RuntimeError.
    no_key_client = LiveClient()
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY not configured"):
        await no_key_client.connect()

    # 2. Model ladder: 1st model returns 429 RESOURCE_EXHAUSTED -> connects on 2nd model.
    attempted_models: list[str] = []

    def ladder_connect(model: str, _config: Any) -> _FakeConnectCM:
        attempted_models.append(model)
        if model == "gemini-3.1-flash-live-preview":
            return _FakeConnectCM(
                enter_error=RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")
            )
        return _FakeConnectCM(raw_session=_FakeRawSdkSession())

    client = LiveClient(
        api_key="offline-key",
        models=[
            "gemini-3.1-flash-live-preview",
            "gemini-2.5-flash-native-audio-preview-12-2025",
        ],
        genai_client_factory=lambda key: _FakeGenAiClient(
            api_key=key, connect_handler=ladder_connect
        ),
    )
    session = await client.connect()
    try:
        assert isinstance(session, GoogleGenAiLiveSession)
        assert attempted_models == [
            "gemini-3.1-flash-live-preview",
            "gemini-2.5-flash-native-audio-preview-12-2025",
        ]
        assert client.active_model == "gemini-2.5-flash-native-audio-preview-12-2025"
    finally:
        await client.close()

    # 3. Resumption handle rejection raises ResumptionRejectedError and reconnect() recovers fresh.
    resumption_attempts: list[str | None] = []

    def resumption_connect(_model: str, config: Any) -> _FakeConnectCM:
        handle = (
            config.session_resumption.handle
            if getattr(config, "session_resumption", None) is not None
            else None
        )
        resumption_attempts.append(handle)
        if handle is not None:
            return _FakeConnectCM(
                enter_error=RuntimeError("INVALID_ARGUMENT: expired resumption handle")
            )
        return _FakeConnectCM(raw_session=_FakeRawSdkSession())

    res_client = LiveClient(
        api_key="offline-key",
        models=["gemini-3.1-flash-live-preview"],
        genai_client_factory=lambda key: _FakeGenAiClient(
            api_key=key, connect_handler=resumption_connect
        ),
    )
    res_client.resumption_handle = "expired-handle-xyz"

    with pytest.raises(ResumptionRejectedError):
        await res_client.connect(use_resumption=True)

    resumed_handle, fresh_session = await res_client.reconnect()
    try:
        assert resumed_handle is False
        assert isinstance(fresh_session, GoogleGenAiLiveSession)
        assert res_client.resumption_handle is None
        assert resumption_attempts == ["expired-handle-xyz", "expired-handle-xyz", None]
    finally:
        await res_client.close()


@pytest.mark.asyncio
async def test_voice_host_mic_loop_publishes_audio_level_forwards_pcm_and_stops_cleanly(
    tmp_path: Path,
) -> None:
    """VoiceHost.run_mic_loop reads MockAudioIO.feed_capture, publishes audio_level,
    forwards PCM to FakeLiveSession, and cancels cleanly on stop().
    """
    event_bus = EventBus()
    ledger = SessionLedger(tmp_path / "session_ledger.jsonl")
    registry = AdapterRegistry()
    registry.register_instance("mock_adapter", MockAdapter(name="mock_adapter", duration_s=0.05))
    registry.register_team("mock", primary="mock_adapter")

    job_runtime = JobRuntime(registry, event_bus=event_bus, ledger=ledger)
    narrator = Narrator(event_bus=event_bus, job_runtime=job_runtime, ledger=ledger)
    router = OrchestratorRouter(job_runtime=job_runtime, narrator=narrator, ledger=ledger)
    audio_io = MockAudioIO()
    barge_in = BargeInEngine(profile="notebook_headset", auto_switch=False)
    fake_session = FakeLiveSession()
    live_client = LiveClient(session_factory=lambda _h: fake_session)

    host = VoiceHost(
        live_client=live_client,
        audio_io=audio_io,
        barge_in=barge_in,
        router=router,
        narrator=narrator,
        job_runtime=job_runtime,
        ledger=ledger,
        event_bus=event_bus,
        enable_mic_loop=True,
    )

    audio_level_events: list[BaseEvent] = []
    event_bus.subscribe("audio_level", audio_level_events.append)

    chunk_1 = _make_sine_pcm(amplitude=0.3)
    chunk_2 = _make_sine_pcm(amplitude=0.6)

    await host.start()
    try:
        assert host._mic_task is not None
        assert not host._mic_task.done()

        audio_io.feed_capture(chunk_1)
        audio_io.feed_capture(chunk_2)

        deadline = asyncio.get_running_loop().time() + 1.0
        while len(fake_session.sent_audio) < 2 and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)

        assert fake_session.sent_audio == [chunk_1, chunk_2]
        assert len(audio_level_events) == 2
        assert audio_level_events[0].payload["rms_norm"] == pytest.approx(pcm_rms(chunk_1))
        assert audio_level_events[1].payload["rms_norm"] == pytest.approx(pcm_rms(chunk_2))
        assert audio_level_events[1].payload["rms_norm"] > audio_level_events[0].payload["rms_norm"]
        assert isinstance(audio_level_events[0].payload["ts_monotonic"], float)
        assert audio_level_events[1].payload["ts_monotonic"] >= audio_level_events[0].payload["ts_monotonic"]
    finally:
        mic_task_ref = host._mic_task
        await host.stop()

    assert host._mic_task is None
    assert mic_task_ref is not None and mic_task_ref.done()


def test_settings_yaml_has_live_block_and_preserves_existing_keys() -> None:
    """settings.yaml includes the live model ladder and preserves all existing sections."""
    settings_path = Path(__file__).resolve().parents[1] / "config" / "settings.yaml"
    data = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    for key in ("audio", "voice", "jobs", "confirm", "ledger", "telemetry", "hud", "dashboard"):
        assert key in data
    assert "live" in data
    assert data["live"]["models"] == [
        "gemini-3.1-flash-live-preview",
        "gemini-2.5-flash-native-audio-preview-12-2025",
    ]
    assert data["live"]["voice_name"] == "Charon"
    assert data["live"]["reply_language"] == "pt-BR"
