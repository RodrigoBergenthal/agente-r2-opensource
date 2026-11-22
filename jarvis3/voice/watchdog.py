"""Asynchronous StallWatchdog for Jarvis 3.0 Gemini Live sessions."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)


class StallWatchdog:
    """Monitors incoming Live RX activity in a parallel asyncio task.

    Fires ``on_stall()`` only when ``awaiting_reply`` is armed via ``arm()``
    and ``time.monotonic() - last_rx_monotonic >= timeout_s``.
    """

    def __init__(
        self,
        *,
        timeout_s: float = 12.0,
        check_interval_s: float | None = None,
        on_stall: Callable[[], Any] | None = None,
    ) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.timeout_s = float(timeout_s)
        self.check_interval_s = (
            float(check_interval_s)
            if check_interval_s is not None
            else min(0.25, max(self.timeout_s / 4.0, 0.01))
        )
        self._on_stall = on_stall
        self._awaiting_reply = False
        self._last_rx_monotonic = time.monotonic()
        self._fired = False
        self._task: asyncio.Task[None] | None = None

    @property
    def awaiting_reply(self) -> bool:
        return self._awaiting_reply

    @property
    def last_rx_monotonic(self) -> float:
        return self._last_rx_monotonic

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def set_on_stall(self, callback: Callable[[], Any] | None) -> None:
        """Set or replace the stall callback."""
        self._on_stall = callback

    def arm(self) -> None:
        """Arm the watchdog because a reply from Gemini Live is expected."""
        self._last_rx_monotonic = time.monotonic()
        self._awaiting_reply = True
        self._fired = False

    def touch(self) -> None:
        """Record incoming RX activity, resetting the stall timer."""
        self._last_rx_monotonic = time.monotonic()
        self._fired = False

    def disarm(self) -> None:
        """Disarm the watchdog (no reply currently expected)."""
        self._awaiting_reply = False
        self._fired = False

    def start(self) -> None:
        """Start the background monitoring task on the active event loop."""
        if self.running:
            return
        self._task = asyncio.create_task(self._monitor_loop(), name="jarvis3:stall_watchdog")

    async def stop(self) -> None:
        """Stop the background monitoring task and disarm."""
        self.disarm()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _monitor_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.check_interval_s)
                if not self._awaiting_reply or self._fired:
                    continue
                elapsed = time.monotonic() - self._last_rx_monotonic
                if elapsed >= self.timeout_s:
                    self._fired = True
                    self._awaiting_reply = False
                    await self._invoke_on_stall()
        except asyncio.CancelledError:
            raise

    async def _invoke_on_stall(self) -> None:
        cb = self._on_stall
        if cb is None:
            return
        try:
            result = cb()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("StallWatchdog on_stall callback failed")
