"""Tests for AudioIO, EchoGuard, 3-layer BargeInEngine, and HotkeyManager (P0.2)."""

from __future__ import annotations

from array import array
import math
import sys
import time

import pytest

from jarvis3.voice.audio_io import (
    CAPTURE_CHUNK_BYTES,
    CAPTURE_CHUNK_MS,
    CAPTURE_SAMPLE_RATE,
    PLAYBACK_SAMPLE_RATE,
    PLAYBACK_SLICE_BYTES,
    PLAYBACK_SLICE_MS,
    MockAudioIO,
    pcm_rms,
)
from jarvis3.voice.barge_in import (
    STOP_COMMANDS,
    BargeInDecision,
    BargeInEngine,
    is_stop_command,
)
from jarvis3.voice.echo_guard import EchoGuard, is_valid_transcript
from jarvis3.voice.hotkeys import HotkeyManager


def _make_sine_pcm(
    freqs_hz: tuple[float, ...],
    *,
    sr: int,
    duration_ms: int,
    amplitude: float = 0.4,
) -> bytes:
    """Generate little-endian PCM16 mono sum of sine waves."""
    n = int(sr * duration_ms / 1000)
    samples = array("h")
    scale = max(0.0, min(1.0, amplitude)) / max(1, len(freqs_hz))
    for i in range(n):
        t = i / sr
        val = sum(math.sin(2.0 * math.pi * f * t) for f in freqs_hz) * scale
        clamped = max(-1.0, min(1.0, val))
        samples.append(int(clamped * 32767))
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def _make_silence(sr: int, duration_ms: int) -> bytes:
    n = int(sr * duration_ms / 1000)
    return b"\x00\x00" * n


# ── AudioIO & MockAudioIO ───────────────────────────────────────────────────


def test_audio_constants_and_pcm_rms() -> None:
    assert CAPTURE_SAMPLE_RATE == 16000
    assert PLAYBACK_SAMPLE_RATE == 24000
    assert CAPTURE_CHUNK_MS == 20
    assert PLAYBACK_SLICE_MS == 50
    assert CAPTURE_CHUNK_BYTES == 640
    assert PLAYBACK_SLICE_BYTES == 2400

    assert pcm_rms(b"") == 0.0
    assert pcm_rms(b"\x00") == 0.0
    assert pcm_rms(_make_silence(CAPTURE_SAMPLE_RATE, 20)) == 0.0

    tone = _make_sine_pcm((440.0,), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.5)
    rms = pcm_rms(tone)
    # Sine wave RMS ≈ amplitude / sqrt(2) ≈ 0.3535
    assert 0.30 <= rms <= 0.40


@pytest.mark.asyncio
async def test_mock_audio_io_slicing_and_fast_drain() -> None:
    io = MockAudioIO()
    assert not io.is_playing()

    # 250 ms of playback @ 24 kHz PCM16 mono = 12000 bytes -> 5 slices of 2400 bytes
    pcm_250ms = _make_sine_pcm((440.0,), sr=PLAYBACK_SAMPLE_RATE, duration_ms=250, amplitude=0.3)
    assert len(pcm_250ms) == 5 * PLAYBACK_SLICE_BYTES

    await io.write_playback(pcm_250ms)
    assert io.is_playing()
    assert io.pending_playback_slices == 5

    first_slice = io.pop_playback_slice()
    assert first_slice is not None
    assert len(first_slice) == PLAYBACK_SLICE_BYTES
    assert io.pending_playback_slices == 4

    t0 = time.perf_counter()
    discarded = io.drain_playback()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert discarded == 4
    assert not io.is_playing()
    assert io.pending_playback_slices == 0
    assert elapsed_ms < 200.0
    assert io.last_drain_ms <= 50.0

    # Capture feed / read round-trip
    mic_chunk = _make_sine_pcm((1000.0,), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.2)
    io.feed_capture(mic_chunk)
    assert await io.read_chunk() == mic_chunk
    assert await io.read_chunk() is None

    io.close()
    assert not io.is_playing()


# ── Profiles & auto_switch=False invariant ──────────────────────────────────


def test_default_profile_and_auto_switch_locked_false() -> None:
    engine = BargeInEngine()
    assert engine.profile == "notebook_headset"
    assert engine.auto_switch is False
    assert engine.voice_enabled is False  # energy barge-in off until calibrated
    assert engine.local_stop_enabled is True  # local stop while mic muted to Live

    # Automatic device hint MUST be rejected when auto_switch=False
    changed = engine.on_device_hint("speakers")
    assert changed is False
    assert engine.profile == "notebook_headset"

    # Non-manual set_profile also refuses to switch
    kept = engine.set_profile("speakers", manual=False)
    assert kept == "notebook_headset"
    assert engine.profile == "notebook_headset"

    # Explicit manual switch succeeds
    updated = engine.set_profile("speakers")
    assert updated == "speakers"
    assert engine.profile == "speakers"

    # Switch back manually
    assert engine.set_profile("notebook_headset") == "notebook_headset"

    # Invalid profile raises ValueError
    with pytest.raises(ValueError):
        engine.set_profile("bluetooth_magic")  # type: ignore[arg-type]


# ── Stop commands (Layer 2) ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "phrase",
    [
        "para",
        "Para!",
        "Para.",
        "  CHEGA... ",
        "silêncio",
        "silencio!",
        "pare",
        "Jarvis, para!",
        "chega jarvis",
        "para aí",
        "Para ai",
        "chega já",
        "jarvis, para aí",
        "para aí jarvis",
    ],
)
def test_stop_commands_detected(phrase: str) -> None:
    assert "para" in STOP_COMMANDS
    assert is_stop_command(phrase) is True

    engine = BargeInEngine()
    decision = engine.evaluate_transcript(phrase, jarvis_speaking=True)
    assert decision.should_interrupt is True
    assert decision.reason == "stop_command"

    # When Jarvis is not speaking, stop command should not trigger interrupt
    idle_decision = engine.evaluate_transcript(phrase, jarvis_speaking=False)
    assert idle_decision.should_interrupt is False


@pytest.mark.parametrize(
    "sentence",
    [
        "para fazer isso amanhã",
        "preciso ir para casa agora",
        "chega de reunião por hoje vamos codar",
        "eu parei no meio do caminho",
        "por favor coloque silêncio no quarto",
        "para isso funcionar precisa de teste",
        "",
        "...",
        "나를 소원해졌대, 딱히",
    ],
)
def test_stop_commands_no_false_positives_in_long_phrases(sentence: str) -> None:
    engine = BargeInEngine()
    assert engine.is_stop_command(sentence) is False
    decision = engine.evaluate_transcript(sentence, jarvis_speaking=True)
    assert decision.should_interrupt is False


# ── Hotkeys (Layer 1) ───────────────────────────────────────────────────────


def test_hotkey_esc_interrupt_and_mute_callbacks() -> None:
    engine = BargeInEngine()
    hotkeys = HotkeyManager()
    decisions: list[BargeInDecision] = []
    muted: list[bool] = []

    unsub_int = hotkeys.register("interrupt", lambda: decisions.append(engine.trigger_hotkey()))
    hotkeys.register("mute", lambda: muted.append(True))

    assert hotkeys.get_binding("interrupt") == "ESC"
    assert hotkeys.get_binding("mute") == "F4"

    # Trigger via key label "ESC"
    assert hotkeys.trigger_key("ESC") == "interrupt"
    assert len(decisions) == 1
    assert decisions[0].should_interrupt is True
    assert decisions[0].reason == "hotkey"

    # Trigger via action name directly
    assert hotkeys.trigger("mute") == 1
    assert muted == [True]

    # Unsubscribe works cleanly
    unsub_int()
    assert hotkeys.trigger("interrupt") == 0
    assert len(decisions) == 1


# ── EchoGuard & BargeInEngine audio (Layer 3) ───────────────────────────────


def test_echo_guard_rejects_echo_and_accepts_user_speech_in_speakers_profile() -> None:
    guard = EchoGuard()
    now = 100.0

    # Jarvis plays a 450 Hz + 750 Hz tone on speakers @ 24 kHz
    playback = _make_sine_pcm((450.0, 750.0), sr=PLAYBACK_SAMPLE_RATE, duration_ms=50, amplitude=0.5)
    guard.note_output(playback, sr=PLAYBACK_SAMPLE_RATE, when=now)

    # Mic picks up attenuated echo of the exact same spectrum @ 16 kHz
    echo_mic = _make_sine_pcm((450.0, 750.0), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.3)
    assert guard.is_user_speech(echo_mic, sr=CAPTURE_SAMPLE_RATE, profile="speakers", when=now + 0.05) is False

    # User speaks with distinct formant frequencies (1800 Hz + 2700 Hz)
    user_mic = _make_sine_pcm((1800.0, 2700.0), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.35)
    assert guard.is_user_speech(user_mic, sr=CAPTURE_SAMPLE_RATE, profile="speakers", when=now + 0.07) is True


def test_barge_in_audio_headset_vs_speakers() -> None:
    # 1. Headset profile: fast interrupt after 2 chunks (40 ms)
    headset_engine = BargeInEngine(
        profile="notebook_headset",
        required_speech_blocks=2,
        voice_enabled=True,
        local_stop_enabled=False,
    )
    voice_chunk = _make_sine_pcm((1200.0, 2700.0), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.25)
    silence = _make_silence(CAPTURE_SAMPLE_RATE, 20)

    assert headset_engine.evaluate_audio(silence, jarvis_speaking=True).should_interrupt is False
    d1 = headset_engine.evaluate_audio(voice_chunk, jarvis_speaking=True)
    assert d1.should_interrupt is False
    d2 = headset_engine.evaluate_audio(voice_chunk, jarvis_speaking=True)
    assert d2.should_interrupt is True
    assert d2.reason == "voice_headset"

    # 2. Speakers profile: rejects echo, requires 4 chunks (required_speech_blocks + 2) for real speech
    speakers_engine = BargeInEngine(
        profile="speakers",
        required_speech_blocks=2,
        voice_enabled=True,
        local_stop_enabled=False,
    )
    playback = _make_sine_pcm((450.0, 750.0), sr=PLAYBACK_SAMPLE_RATE, duration_ms=50, amplitude=0.5)
    echo_chunk = _make_sine_pcm((450.0, 750.0), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.3)
    speakers_engine.note_playback(playback)

    for _ in range(6):
        dec = speakers_engine.evaluate_audio(echo_chunk, jarvis_speaking=True)
        assert dec.should_interrupt is False

    # Now user speaks with distinct frequencies: needs 4 consecutive blocks
    user_chunk = _make_sine_pcm((1800.0, 2700.0), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.35)
    for _ in range(3):
        dec = speakers_engine.evaluate_audio(user_chunk, jarvis_speaking=True)
        assert dec.should_interrupt is False
    dec4 = speakers_engine.evaluate_audio(user_chunk, jarvis_speaking=True)
    assert dec4.should_interrupt is True
    assert dec4.reason == "voice_speakers"


def test_local_stop_energy_and_phrase_hook_while_voice_barge_disabled() -> None:
    """voice_enabled=False still allows local_stop (energy) and local transcript hook."""
    voice_chunk = _make_sine_pcm(
        (1200.0, 2700.0), sr=CAPTURE_SAMPLE_RATE, duration_ms=20, amplitude=0.25
    )

    energy_engine = BargeInEngine(
        profile="notebook_headset",
        voice_enabled=False,
        local_stop_enabled=True,
        local_stop_blocks=3,
    )
    assert energy_engine.evaluate_audio(voice_chunk, jarvis_speaking=True).should_interrupt is False
    for _ in range(2):
        assert energy_engine.evaluate_local_stop(voice_chunk, jarvis_speaking=True).should_interrupt is False
    fired = energy_engine.evaluate_local_stop(voice_chunk, jarvis_speaking=True)
    assert fired.should_interrupt is True
    assert fired.reason == "local_stop"

    # Phrase hook: first matching PCM returns stop_command without energy streak.
    marker = b"\x11\x22" * (CAPTURE_CHUNK_BYTES // 2)

    def fake_stt(pcm: bytes) -> str | None:
        return "Para." if pcm == marker else None

    phrase_engine = BargeInEngine(
        profile="notebook_headset",
        voice_enabled=False,
        local_stop_enabled=False,
        local_transcript_fn=fake_stt,
    )
    miss = phrase_engine.evaluate_local_stop(voice_chunk, jarvis_speaking=True)
    assert miss.should_interrupt is False
    hit = phrase_engine.evaluate_local_stop(marker, jarvis_speaking=True)
    assert hit.should_interrupt is True
    assert hit.reason == "stop_command"
    idle = phrase_engine.evaluate_local_stop(marker, jarvis_speaking=False)
    assert idle.should_interrupt is False


# ── Transcript ghost filter ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "ghost",
    [
        "",
        "   ",
        "...",
        "! ? , . -",
        "나를 소원해졌대, 딱히",
        "안녕하세요",
        "你好世界",
        "こんにちは",
        "Привет мир",
        "مرحبا بالعالم",
        "ok 나를",
    ],
)
def test_is_valid_transcript_blocks_ghosts_and_noise(ghost: str) -> None:
    assert is_valid_transcript(ghost) is False


@pytest.mark.parametrize(
    "valid",
    [
        "para",
        "Ação, coração, não, silêncio, você já terminou?",
        "Jarvis, abre o projeto e roda os testes.",
        "Hello Jarvis, status report!",
        "É possível fazer isso às 14h30?",
        "OK",
    ],
)
def test_is_valid_transcript_accepts_ptbr_and_en(valid: str) -> None:
    assert is_valid_transcript(valid) is True
