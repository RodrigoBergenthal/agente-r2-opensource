"""Typed, thread-safe EventBus for Jarvis 3.0."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import inspect
import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

EventHandler = Callable[["BaseEvent"], Any]


@dataclass
class BaseEvent:
    """Base event envelope passed through the Jarvis 3.0 EventBus."""

    event_type: str
    ts: float = field(default_factory=time.time)
    payload: dict[str, Any] = field(default_factory=dict)


class EventBus:
    """Thread-safe publish/subscribe bus supporting sync and async handlers."""

    def __init__(
        self,
        max_history: int = 500,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str | None, list[EventHandler]] = {}
        self._history: deque[BaseEvent] = deque(maxlen=max(1, max_history))
        self._loop: asyncio.AbstractEventLoop | None = loop

    def attach_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        """Attach (or detach) an asyncio event loop for cross-thread async dispatch."""
        with self._lock:
            self._loop = loop

    def subscribe(
        self,
        event_type: str | None,
        handler: EventHandler,
    ) -> Callable[[], None]:
        """Subscribe a handler to an event_type (or None for wildcard).

        Returns an idempotent unsubscribe callable.
        """
        with self._lock:
            handlers = self._subscribers.setdefault(event_type, [])
            handlers.append(handler)

        unsubscribed = False

        def unsubscribe() -> None:
            nonlocal unsubscribed
            if unsubscribed:
                return
            with self._lock:
                if unsubscribed:
                    return
                unsubscribed = True
                bucket = self._subscribers.get(event_type)
                if bucket is not None:
                    try:
                        bucket.remove(handler)
                    except ValueError:
                        pass
                    if not bucket:
                        self._subscribers.pop(event_type, None)

        return unsubscribe

    def publish(self, event: BaseEvent) -> None:
        """Publish an event to matching subscribers without propagating handler errors."""
        with self._lock:
            self._history.append(event)
            specific = list(self._subscribers.get(event.event_type, ()))
            wildcard = list(self._subscribers.get(None, ()))

        for handler in (*specific, *wildcard):
            self._dispatch(handler, event)

    def history(self, limit: int = 50) -> list[BaseEvent]:
        """Return up to the last `limit` published events (oldest first)."""
        if limit <= 0:
            return []
        with self._lock:
            items = list(self._history)
        return items[-limit:]

    def _schedule_coro(self, coro: Any) -> bool:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        with self._lock:
            attached_loop = self._loop

        if attached_loop is not None and attached_loop.is_running():
            if running_loop is attached_loop:
                attached_loop.create_task(coro)
                return True
            try:
                attached_loop.call_soon_threadsafe(attached_loop.create_task, coro)
                return True
            except RuntimeError:
                return False

        if running_loop is not None:
            running_loop.create_task(coro)
            return True

        return False

    def _dispatch(self, handler: EventHandler, event: BaseEvent) -> None:
        if inspect.iscoroutinefunction(handler):
            coro = self._run_async(handler, event)
            if not self._schedule_coro(coro):
                coro.close()
                logger.debug(
                    "Skipping async handler %r for %s: no running event loop",
                    handler,
                    event.event_type,
                )
            return

        try:
            result = handler(event)
        except Exception:
            logger.exception(
                "EventBus sync handler %r failed for event %s",
                handler,
                event.event_type,
            )
            return

        if inspect.isawaitable(result):
            coro = self._await_result(result, handler, event)
            if not self._schedule_coro(coro):
                coro.close()
                if inspect.iscoroutine(result):
                    result.close()
                logger.debug(
                    "Skipping awaitable result from %r for %s: no running event loop",
                    handler,
                    event.event_type,
                )

    @staticmethod
    async def _run_async(handler: EventHandler, event: BaseEvent) -> None:
        try:
            await handler(event)
        except Exception:
            logger.exception(
                "EventBus async handler %r failed for event %s",
                handler,
                event.event_type,
            )

    @staticmethod
    async def _await_result(
        awaitable: Any,
        handler: EventHandler,
        event: BaseEvent,
    ) -> None:
        try:
            await awaitable
        except Exception:
            logger.exception(
                "EventBus awaitable handler %r failed for event %s",
                handler,
                event.event_type,
            )
