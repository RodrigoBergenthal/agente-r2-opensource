"""AgentDesktopAdapter package for Jarvis 3.0."""

from __future__ import annotations

from jarvis3.adapters.agent_desktop.adapter import (
    AGENT_DESKTOP_COMMANDS,
    AgentDesktopAdapter,
    ensure_agent_desktop_home,
    infer_desktop_command,
    is_destructive_action,
    resolve_agent_desktop_home,
    resolve_open_app_target,
    wants_selected_text,
)

__all__ = [
    "AGENT_DESKTOP_COMMANDS",
    "AgentDesktopAdapter",
    "ensure_agent_desktop_home",
    "infer_desktop_command",
    "is_destructive_action",
    "resolve_agent_desktop_home",
    "resolve_open_app_target",
    "wants_selected_text",
]
