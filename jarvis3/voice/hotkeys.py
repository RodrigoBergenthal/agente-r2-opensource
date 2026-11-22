"""Hotkey manager for Jarvis 3.0 voice controls (ESC interrupt, F4 mute, PTT)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
import threading
from typing import Any, Callable

logger = logging.getLogger(__name__)

HotkeyCallback = Callable[[], Any]

DEFAULT_HOTKEY_BINDINGS: dict[str, str] = {
    "interrupt": "ESC",
    "mute": "F4",
    "ptt": "F8",
}

_WIN_VK_MAP: dict[str, int] = {
    "ESC": 0x1B,
    "F4": 0x73,
    "F8": 0x77,
    "RCTRL": 0xA3,
    "SPACE": 0x20,
}


class HotkeyManager:
    """Manages callbacks for 'interrupt' (ESC), 'mute' (F4), and 'ptt' (F8) actions."""

    def __init__(
        self,
        bindings: dict[str, str] | None = None,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = loop
        self._bindings: dict[str, str] = dict(DEFAULT_HOTKEY_BINDINGS)
        if bindings:
            for action, key in bindings.items():
                self._bindings[action.strip().lower()] = key.strip().upper()
        self._callbacks: dict[str, list[HotkeyCallback]] = {
            "interrupt": [],
            "mute": [],
            "ptt": [],
        }
        self._hook_stop = threading.Event()
        self._hook_thread: threading.Thread | None = None

    def attach_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        """Attach (or detach) the asyncio event loop used to dispatch async callbacks from worker threads."""
        with self._lock:
            self._loop = loop

    @property
    def bindings(self) -> dict[str, str]:
        with self._lock:
            return dict(self._bindings)

    def bind_key(self, action: str, key: str) -> None:
        """Bind or update a key label for an action."""
        norm_action = action.strip().lower()
        norm_key = key.strip().upper()
        with self._lock:
            self._bindings[norm_action] = norm_key
            self._callbacks.setdefault(norm_action, [])

    def get_binding(self, action: str) -> str | None:
        with self._lock:
            return self._bindings.get(action.strip().lower())

    def register(self, action: str, callback: HotkeyCallback) -> Callable[[], None]:
        """Register a callback for an action and return an idempotent unsubscribe callable."""
        norm_action = action.strip().lower()
        with self._lock:
            bucket = self._callbacks.setdefault(norm_action, [])
            bucket.append(callback)

        removed = False

        def unsubscribe() -> None:
            nonlocal removed
            if removed:
                return
            with self._lock:
                if removed:
                    return
                removed = True
                cbs = self._callbacks.get(norm_action)
                if cbs is not None:
                    try:
                        cbs.remove(callback)
                    except ValueError:
                        pass

        return unsubscribe

    def unregister(self, action: str, callback: HotkeyCallback | None = None) -> None:
        """Remove a specific callback or all callbacks for an action."""
        norm_action = action.strip().lower()
        with self._lock:
            if callback is None:
                self._callbacks[norm_action] = []
                return
            cbs = self._callbacks.get(norm_action)
            if cbs is not None:
                try:
                    cbs.remove(callback)
                except ValueError:
                    pass

    def trigger(self, action: str) -> int:
        """Trigger all callbacks registered for `action`. Returns number invoked."""
        norm_action = action.strip().lower()
        with self._lock:
            callbacks = list(self._callbacks.get(norm_action, ()))

        invoked = 0
        for cb in callbacks:
            invoked += 1
            self._invoke(norm_action, cb)
        return invoked

    def trigger_key(self, key: str) -> str | None:
        """Resolve a key label (e.g. 'ESC', 'F4') to its bound action and trigger it."""
        norm_key = key.strip().upper()
        matched_action: str | None = None
        with self._lock:
            for action, bound_key in self._bindings.items():
                if bound_key == norm_key:
                    matched_action = action
                    break
        if matched_action is None:
            return None
        self.trigger(matched_action)
        return matched_action

    def start_windows_hook(self, *, poll_interval_s: float = 0.03) -> bool:
        """Optional lazy Windows polling hook using ctypes GetAsyncKeyState.

        Returns False on non-Windows platforms or if already running.
        """
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._hook_thread is not None and self._hook_thread.is_alive():
                return False
            self._hook_stop.clear()

        import ctypes  # Lazy import inside Windows-only method

        user32 = ctypes.windll.user32

        def _poll_loop() -> None:
            prev_down: dict[str, bool] = {}
            while not self._hook_stop.is_set():
                with self._lock:
                    items = list(self._bindings.items())
                for action, key in items:
                    vk = _WIN_VK_MAP.get(key)
                    if vk is None:
                        continue
                    is_down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                    was_down = prev_down.get(action, False)
                    if is_down and not was_down:
                        self.trigger(action)
                    prev_down[action] = is_down
                self._hook_stop.wait(poll_interval_s)

        thread = threading.Thread(
            target=_poll_loop,
            name="jarvis3-hotkey-poll",
            daemon=True,
        )
        with self._lock:
            self._hook_thread = thread
        thread.start()
        return True

    def stop_windows_hook(self) -> None:
        """Stop the optional Windows hotkey polling thread if running."""
        self._hook_stop.set()
        with self._lock:
            thread = self._hook_thread
            self._hook_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.5)

    def _schedule_coroutine(self, action: str, coro: Any) -> bool:
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is not None:
            running_loop.create_task(coro)
            return True

        with self._lock:
            target_loop = self._loop

        if target_loop is not None and target_loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(coro, target_loop)
                return True
            except RuntimeError:
                pass

        if inspect.iscoroutine(coro):
            coro.close()
        logger.debug("Skipping async hotkey callback for %s: no running loop", action)
        return False

    def _invoke(self, action: str, cb: HotkeyCallback) -> None:
        if inspect.iscoroutinefunction(cb):
            self._schedule_coroutine(action, self._run_async(action, cb))
            return

        try:
            result = cb()
        except Exception:
            logger.exception("Hotkey callback failed for action %s", action)
            return

        if inspect.isawaitable(result):
            if not self._schedule_coroutine(action, self._await_result(action, result)):
                if inspect.iscoroutine(result):
                    result.close()

    @staticmethod
    async def _run_async(action: str, cb: HotkeyCallback) -> None:
        try:
            await cb()
        except Exception:
            logger.exception("Async hotkey callback failed for action %s", action)

    @staticmethod
    async def _await_result(action: str, awaitable: Any) -> None:
        try:
            await awaitable
        except Exception:
            logger.exception("Awaitable hotkey callback failed for action %s", action)
