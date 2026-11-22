"""Pure-Python immutable UI events and commands for the Jarvis 3.0 HUD.

Zero GUI toolkit imports: this module is safe to import from headless runtimes,
adapters, and non-Qt test suites.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypeAlias


# ---------------------------------------------------------------------------
# Runtime -> UI Events (immutable)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VoiceStateChanged:
    """Published when the voice host state, audio profile, or mute changes."""

    state: str
    profile: str = "notebook_headset"
    muted: bool = False


@dataclass(frozen=True)
class AudioLevelSample:
    """Throttled microphone RMS level sample normalized to [0.0, 1.0]."""

    rms_norm: float
    ts_monotonic: float = 0.0


@dataclass(frozen=True)
class ProjectChanged:
    """Published when the active workspace/project or its lock state changes."""

    name: str
    path: str = ""
    locked_by_job_id: str = ""


@dataclass(frozen=True)
class JobUpdated:
    """Published when a background job is created, progresses, or finishes."""

    job_id: str
    adapter: str
    backend: str = ""
    status: str = "RUNNING"
    stage: str = ""
    started_at: float = 0.0
    has_artifact: bool = False


@dataclass(frozen=True)
class LiveHealthUpdated:
    """Published when Gemini Live connection or Session Ledger health changes."""

    status: str
    reconnect_count: int = 0
    last_reconnect_ts: float = 0.0
    ledger_status: str = "ok"
    last_error: str = ""


@dataclass(frozen=True)
class ContentReady:
    """Published when rich markdown content (plan, diff, research, review) is ready."""

    kind: str
    title: str
    markdown_body: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LogAppended:
    """Published for immediate (non-typewriter) session log entries."""

    ts: float
    speaker: str
    text: str
    level: str = "info"


@dataclass(frozen=True)
class ConfirmRequested:
    """Published when a destructive action requires explicit human confirmation."""

    request_id: str
    summary: str
    source: str = "voice"
    timeout_s: float = 30.0


@dataclass(frozen=True)
class ConfirmResolved:
    """Published once a pending confirmation request is approved or denied."""

    request_id: str
    approved: bool


UiEvent: TypeAlias = (
    VoiceStateChanged
    | AudioLevelSample
    | ProjectChanged
    | JobUpdated
    | LiveHealthUpdated
    | ContentReady
    | LogAppended
    | ConfirmRequested
    | ConfirmResolved
)


# ---------------------------------------------------------------------------
# UI -> Runtime Commands (immutable)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToggleMute:
    """Toggle local microphone mute."""


@dataclass(frozen=True)
class InterruptSpeech:
    """Immediately interrupt current speech playback (barge-in)."""


@dataclass(frozen=True)
class SetAudioProfile:
    """Manually switch audio profile ('notebook_headset' or 'speakers')."""

    profile: str


@dataclass(frozen=True)
class SelectProject:
    """Select active project/workspace from the HUD."""

    name: str
    path: str = ""


@dataclass(frozen=True)
class CancelJob:
    """Request cancellation of a background job by ID."""

    job_id: str


@dataclass(frozen=True)
class SubmitUserText:
    """Submit a typed user utterance/command from the HUD input bar."""

    text: str


@dataclass(frozen=True)
class AttachPath:
    """Attach a dropped/selected file or directory path to the current context."""

    path: str


@dataclass(frozen=True)
class ResolveConfirm:
    """Human resolution (approve/deny) for a pending confirmation banner."""

    request_id: str
    approved: bool


@dataclass(frozen=True)
class OpenJobArtifact:
    """Request opening a completed job's artifact/output in the ContentPanel."""

    job_id: str


@dataclass(frozen=True)
class TogglePTT:
    """Toggle push-to-talk state from the HUD VoiceBar."""

    active: bool


@dataclass(frozen=True)
class RequestShutdown:
    """Request clean runtime shutdown when the HUD window closes."""


UiCommand: TypeAlias = (
    ToggleMute
    | TogglePTT
    | InterruptSpeech
    | SetAudioProfile
    | SelectProject
    | CancelJob
    | OpenJobArtifact
    | SubmitUserText
    | AttachPath
    | ResolveConfirm
    | RequestShutdown
)

__all__ = [
    # Runtime -> UI events
    "VoiceStateChanged",
    "AudioLevelSample",
    "ProjectChanged",
    "JobUpdated",
    "LiveHealthUpdated",
    "ContentReady",
    "LogAppended",
    "ConfirmRequested",
    "ConfirmResolved",
    "UiEvent",
    # UI -> Runtime commands
    "ToggleMute",
    "TogglePTT",
    "InterruptSpeech",
    "SetAudioProfile",
    "SelectProject",
    "CancelJob",
    "OpenJobArtifact",
    "SubmitUserText",
    "AttachPath",
    "ResolveConfirm",
    "RequestShutdown",
    "UiCommand",
]
