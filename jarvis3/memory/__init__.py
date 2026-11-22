"""Memory package for Jarvis 3.0 (project context registry and future local store)."""

from __future__ import annotations

from jarvis3.memory.projects import ProjectContextManager, ResolveResult

__all__ = [
    "ProjectContextManager",
    "ResolveResult",
]
