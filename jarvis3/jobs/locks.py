"""Asynchronous keyed lock manager for workspace and resource concurrency."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Iterable

from jarvis3.jobs.contracts import JobSpec


class LockManager:
    """Manages async exclusive locks by logical key.

    Supported key conventions:
    - ``workspace:<workspace_id>``: exclusive for mutating jobs on the same workspace.
      Read-only jobs (``read_only=True``) and jobs on distinct workspaces run in parallel.
    - ``resource:desktop_ui``: exclusive control of desktop mouse/keyboard/focus.
    - ``resource:browser_profile`` (or ``resource:browser_profile:<name>``): exclusive per profile.
    """

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def get_lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def is_locked(self, key: str) -> bool:
        lock = self._locks.get(key)
        return lock.locked() if lock is not None else False

    def locked_keys(self) -> set[str]:
        return {k for k, lock in self._locks.items() if lock.locked()}

    @staticmethod
    def keys_for_spec(spec: JobSpec) -> list[str]:
        """Compute deterministic sorted lock keys required for a JobSpec."""
        keys: set[str] = set()

        # Exclusive workspace lock only for mutating jobs when workspace_id is set
        # and workspace_lock is not explicitly disabled ("none").
        if spec.workspace_id:
            lock_mode = (spec.workspace_lock or "").strip().lower()
            if lock_mode == "exclusive":
                keys.add(f"workspace:{spec.workspace_id}")
            elif lock_mode == "" and not spec.read_only:
                keys.add(f"workspace:{spec.workspace_id}")

        for res in spec.resource_locks:
            cleaned = (res or "").strip()
            if not cleaned:
                continue
            if cleaned.startswith(("resource:", "workspace:")):
                keys.add(cleaned)
            else:
                keys.add(f"resource:{cleaned}")

        return sorted(keys)

    @asynccontextmanager
    async def acquire(self, keys: Iterable[str]) -> AsyncIterator[list[str]]:
        """Acquire all requested lock keys in sorted order to prevent deadlocks."""
        ordered = sorted({k for k in keys if k})
        acquired: list[asyncio.Lock] = []
        try:
            for key in ordered:
                lock = self.get_lock(key)
                await lock.acquire()
                acquired.append(lock)
            yield ordered
        finally:
            for lock in reversed(acquired):
                if lock.locked():
                    lock.release()
