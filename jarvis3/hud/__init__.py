"""Jarvis 3.0 HUD package.

Importing ``jarvis3.hud.events`` stays 100% PyQt6-free. Bridge and window
symbols are resolved lazily via PEP 562 ``__getattr__`` so headless callers
never pay for or require PyQt6 unless they access Qt-backed symbols.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from jarvis3.hud import events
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
    ProjectChanged,
    RequestShutdown,
    ResolveConfirm,
    SelectProject,
    SetAudioProfile,
    SubmitUserText,
    ToggleMute,
    UiCommand,
    UiEvent,
    VoiceStateChanged,
)

if TYPE_CHECKING:
    from jarvis3.hud.bridge import (
        HudRuntimeWiring,
        NullUiBridge,
        QtUiBridge,
        UiBridgeProtocol,
    )
    from jarvis3.hud.island_window import DynamicIslandWindow
    from jarvis3.hud.main_window import HudMainWindow
    from jarvis3.hud.theme import HUD_STYLESHEET
    from jarvis3.hud.widgets.mascot_widget import MascotWidget

_BRIDGE_EXPORTS = frozenset(
    {"UiBridgeProtocol", "NullUiBridge", "QtUiBridge", "HudRuntimeWiring"}
)
_THEME_EXPORTS = frozenset({"HUD_STYLESHEET", "PALETTE"})
_WINDOW_EXPORTS = frozenset({"HudMainWindow"})
_ISLAND_EXPORTS = frozenset({"DynamicIslandWindow"})
_MASCOT_EXPORTS = frozenset({"MascotWidget"})


def __getattr__(name: str) -> Any:
    if name in _BRIDGE_EXPORTS:
        from jarvis3.hud import bridge

        return getattr(bridge, name)
    if name in _THEME_EXPORTS:
        from jarvis3.hud import theme

        return getattr(theme, name)
    if name in _WINDOW_EXPORTS:
        from jarvis3.hud import main_window

        return getattr(main_window, name)
    if name in _ISLAND_EXPORTS:
        from jarvis3.hud import island_window

        return getattr(island_window, name)
    if name in _MASCOT_EXPORTS:
        from jarvis3.hud.widgets import mascot_widget

        return getattr(mascot_widget, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "events",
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
    "InterruptSpeech",
    "SetAudioProfile",
    "SelectProject",
    "CancelJob",
    "SubmitUserText",
    "AttachPath",
    "ResolveConfirm",
    "RequestShutdown",
    "UiCommand",
    # Bridge & runtime wiring
    "UiBridgeProtocol",
    "NullUiBridge",
    "QtUiBridge",
    "HudRuntimeWiring",
    # Theme & main window / Dynamic Island
    "HUD_STYLESHEET",
    "PALETTE",
    "HudMainWindow",
    "DynamicIslandWindow",
    "MascotWidget",
]
