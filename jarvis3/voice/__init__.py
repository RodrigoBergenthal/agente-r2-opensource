"""Voice package exports for Jarvis 3.0."""

from jarvis3.voice.audio_io import (
    CAPTURE_CHUNK_BYTES,
    CAPTURE_CHUNK_MS,
    CAPTURE_CHUNK_SAMPLES,
    CAPTURE_SAMPLE_RATE,
    PLAYBACK_SAMPLE_RATE,
    PLAYBACK_SLICE_BYTES,
    PLAYBACK_SLICE_MS,
    PLAYBACK_SLICE_SAMPLES,
    AudioIO,
    MockAudioIO,
    SoundDeviceAudioIO,
    pcm_rms,
)
from jarvis3.voice.barge_in import (
    STOP_COMMANDS,
    VALID_PROFILES,
    AudioProfile,
    BargeInDecision,
    BargeInEngine,
    is_stop_command,
)
from jarvis3.voice.echo_guard import EchoGuard, is_valid_transcript
from jarvis3.voice.host import VoiceHost, VoiceState
from jarvis3.voice.hotkeys import DEFAULT_HOTKEY_BINDINGS, HotkeyManager
from jarvis3.voice.live_client import (
    FakeLiveSession,
    LiveClient,
    LiveDisconnectError,
    LiveFrame,
    LiveSessionProtocol,
    ResumptionRejectedError,
    ToolCallRequest,
)
from jarvis3.voice.watchdog import StallWatchdog

__all__ = [
    "AudioIO",
    "AudioProfile",
    "BargeInDecision",
    "BargeInEngine",
    "CAPTURE_CHUNK_BYTES",
    "CAPTURE_CHUNK_MS",
    "CAPTURE_CHUNK_SAMPLES",
    "CAPTURE_SAMPLE_RATE",
    "DEFAULT_HOTKEY_BINDINGS",
    "EchoGuard",
    "FakeLiveSession",
    "HotkeyManager",
    "LiveClient",
    "LiveDisconnectError",
    "LiveFrame",
    "LiveSessionProtocol",
    "MockAudioIO",
    "PLAYBACK_SAMPLE_RATE",
    "PLAYBACK_SLICE_BYTES",
    "PLAYBACK_SLICE_MS",
    "PLAYBACK_SLICE_SAMPLES",
    "ResumptionRejectedError",
    "STOP_COMMANDS",
    "SoundDeviceAudioIO",
    "StallWatchdog",
    "ToolCallRequest",
    "VALID_PROFILES",
    "VoiceHost",
    "VoiceState",
    "is_stop_command",
    "is_valid_transcript",
    "pcm_rms",
]
