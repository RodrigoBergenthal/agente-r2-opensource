"""Mock HTTP server for external Jarvis 3.0 teams (P1.3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .server import TeamMockServer

__all__ = ["TeamMockServer"]


def __getattr__(name: str) -> Any:
    if name == "TeamMockServer":
        from .server import TeamMockServer

        return TeamMockServer
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
