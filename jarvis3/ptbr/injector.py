"""Clipboard/Unicode pt-BR text injection with guaranteed clipboard restoration."""

from __future__ import annotations

import sys
import threading
import time
import unicodedata
from typing import Callable, Protocol, runtime_checkable

from jarvis3.orchestrator.outcome import Outcome
from jarvis3.ptbr.normalizer import (
    detect_ascii_loss,
    has_ptbr_diacritics,
    normalize_ptbr,
)

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56


@runtime_checkable
class ClipboardBackend(Protocol):
    """Abstract clipboard backend for Unicode text read/write."""

    def get_text(self) -> str | None:
        """Return current clipboard text, or None if unavailable/empty."""
        ...

    def set_text(self, text: str) -> None:
        """Write Unicode *text* to the clipboard."""
        ...


class InMemoryClipboard:
    """In-memory clipboard implementation for deterministic unit tests."""

    def __init__(self, initial: str | None = None) -> None:
        self._text: str | None = initial
        self.writes: list[str] = []

    def get_text(self) -> str | None:
        return self._text

    def set_text(self, text: str) -> None:
        self._text = text
        self.writes.append(text)

    def clear(self) -> None:
        self._text = None


class WindowsClipboard:
    """Real Windows clipboard backend using lazy Win32 ctypes (CF_UNICODETEXT)."""

    def __init__(self, *, open_retries: int = 5, retry_delay_s: float = 0.01) -> None:
        self._open_retries = max(1, open_retries)
        self._retry_delay_s = max(0.0, retry_delay_s)

    @staticmethod
    def _load_win32():
        if sys.platform != "win32":
            raise RuntimeError("WindowsClipboard is only supported on Windows.")

        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        user32.SetClipboardData.restype = wintypes.HANDLE

        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalFree.restype = wintypes.HGLOBAL

        return ctypes, user32, kernel32

    def _open_clipboard(self, user32) -> None:
        for attempt in range(self._open_retries):
            if user32.OpenClipboard(None):
                return
            if attempt + 1 < self._open_retries and self._retry_delay_s > 0:
                time.sleep(self._retry_delay_s)
        raise OSError("Failed to open Windows clipboard.")

    def get_text(self) -> str | None:
        ctypes, user32, kernel32 = self._load_win32()
        self._open_clipboard(user32)
        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return None
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def set_text(self, text: str) -> None:
        ctypes, user32, kernel32 = self._load_win32()
        encoded = text.encode("utf-16-le") + b"\x00\x00"
        self._open_clipboard(user32)
        try:
            if not user32.EmptyClipboard():
                raise OSError("EmptyClipboard failed.")
            hglobal = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not hglobal:
                raise OSError("GlobalAlloc failed.")
            ptr = kernel32.GlobalLock(hglobal)
            if not ptr:
                kernel32.GlobalFree(hglobal)
                raise OSError("GlobalLock failed.")
            try:
                ctypes.memmove(ptr, encoded, len(encoded))
            finally:
                kernel32.GlobalUnlock(hglobal)
            if not user32.SetClipboardData(CF_UNICODETEXT, hglobal):
                kernel32.GlobalFree(hglobal)
                raise OSError("SetClipboardData failed.")
        finally:
            user32.CloseClipboard()

    def clear(self) -> None:
        ctypes, user32, _kernel32 = self._load_win32()
        self._open_clipboard(user32)
        try:
            if not user32.EmptyClipboard():
                raise OSError("EmptyClipboard failed.")
        finally:
            user32.CloseClipboard()


@runtime_checkable
class PasteDriver(Protocol):
    """Driver responsible for triggering paste (e.g., Ctrl+V) into the active target."""

    def paste(self) -> None:
        """Deliver the current clipboard content to the target control."""
        ...


def _strip_diacritics(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")


class MockPasteDriver:
    """Test double simulating paste into an in-memory target buffer.

    Supports fault injection (``fail_with``), simulated ASCII diacritic loss
    (``simulate_ascii_loss``), or custom transformation (``transform``).
    """

    def __init__(
        self,
        clipboard: ClipboardBackend,
        *,
        fail_with: Exception | None = None,
        simulate_ascii_loss: bool = False,
        transform: Callable[[str], str] | None = None,
        initial_buffer: str = "",
    ) -> None:
        self._clipboard = clipboard
        self._fail_with = fail_with
        self._simulate_ascii_loss = simulate_ascii_loss
        self._transform = transform
        self.buffer: str = initial_buffer
        self.paste_count: int = 0

    def paste(self) -> None:
        self.paste_count += 1
        if self._fail_with is not None:
            raise self._fail_with

        text = self._clipboard.get_text() or ""
        if self._simulate_ascii_loss:
            text = _strip_diacritics(text)
        if self._transform is not None:
            text = self._transform(text)
        self.buffer += text

    def read_back(self) -> str:
        """Return the current target buffer contents for verification."""
        return self.buffer


class WindowsPasteDriver:
    """Real Windows Ctrl+V paste driver using lazy Win32 ctypes SendInput."""

    _CTRL_V_EVENTS: tuple[tuple[int, int], ...] = (
        (VK_CONTROL, 0),
        (VK_V, 0),
        (VK_V, KEYEVENTF_KEYUP),
        (VK_CONTROL, KEYEVENTF_KEYUP),
    )

    def __init__(
        self,
        *,
        send_input_fn: Callable[[list[tuple[int, int]]], int] | None = None,
    ) -> None:
        self._send_input_fn = send_input_fn

    @staticmethod
    def _build_win32_types():
        import ctypes
        from ctypes import wintypes

        ULONG_PTR = (
            ctypes.c_uint64
            if ctypes.sizeof(ctypes.c_void_p) == 8
            else ctypes.c_uint32
        )

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [
                ("mi", MOUSEINPUT),
                ("ki", KEYBDINPUT),
                ("hi", HARDWAREINPUT),
            ]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("_input",)
            _fields_ = [
                ("type", wintypes.DWORD),
                ("_input", _INPUT_UNION),
            ]

        return ctypes, wintypes, MOUSEINPUT, KEYBDINPUT, HARDWAREINPUT, INPUT

    @classmethod
    def _build_input_array(cls, events: list[tuple[int, int]]):
        ctypes, wintypes, _mi, KEYBDINPUT, _hi, INPUT = cls._build_win32_types()
        array_type = INPUT * len(events)
        inputs = array_type()
        for idx, (vk, flags) in enumerate(events):
            inputs[idx].type = INPUT_KEYBOARD
            inputs[idx].ki = KEYBDINPUT(
                wVk=vk,
                wScan=0,
                dwFlags=flags,
                time=0,
                dwExtraInfo=0,
            )
        return ctypes, wintypes, INPUT, inputs

    def _send_win32(self, events: list[tuple[int, int]]) -> int:
        if sys.platform != "win32":
            raise RuntimeError("WindowsPasteDriver is only supported on Windows.")

        ctypes, wintypes, INPUT, inputs = self._build_input_array(events)

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendInput.argtypes = [
            wintypes.UINT,
            ctypes.POINTER(INPUT),
            ctypes.c_int,
        ]
        user32.SendInput.restype = wintypes.UINT

        return int(user32.SendInput(len(events), inputs, ctypes.sizeof(INPUT)))

    def paste(self) -> None:
        events = list(self._CTRL_V_EVENTS)
        if self._send_input_fn is not None:
            sent = self._send_input_fn(events)
        else:
            sent = self._send_win32(events)

        if sent != len(events):
            raise OSError(
                f"SendInput failed: expected {len(events)} events, sent {sent}."
            )


class PtBrTextInjector:
    """Normalizes pt-BR text to NFC, injects via clipboard/paste, restores clipboard, and verifies."""

    def __init__(
        self,
        clipboard: ClipboardBackend,
        paste_driver: PasteDriver,
        *,
        restore_delay_s: float | None = None,
    ) -> None:
        self._clipboard = clipboard
        self._paste_driver = paste_driver
        if restore_delay_s is None:
            resolved_delay = (
                0.10
                if isinstance(clipboard, WindowsClipboard)
                or isinstance(paste_driver, WindowsPasteDriver)
                else 0.0
            )
        else:
            resolved_delay = restore_delay_s
        self._restore_delay_s = max(0.0, float(resolved_delay))
        self._lock = threading.Lock()

    @property
    def restore_delay_s(self) -> float:
        return self._restore_delay_s

    def inject(
        self,
        text: str,
        *,
        read_back: Callable[[], str | None] | None = None,
    ) -> Outcome:
        """Inject *text* preserving pt-BR diacritics and restoring the prior clipboard."""
        normalized = normalize_ptbr(text)
        if not normalized:
            return Outcome.failed(
                "Texto vazio após normalização pt-BR.",
                error_code="EMPTY_TEXT",
                recoverable=True,
                meta={"raw_length": len(text)},
            )

        with self._lock:
            previous = self._clipboard.get_text()
            try:
                self._clipboard.set_text(normalized)
                self._paste_driver.paste()
                if self._restore_delay_s > 0.0:
                    time.sleep(self._restore_delay_s)
                actual = read_back() if read_back is not None else None
            finally:
                if previous is not None:
                    self._clipboard.set_text(previous)
                else:
                    clear_fn = getattr(self._clipboard, "clear", None)
                    if callable(clear_fn):
                        clear_fn()

        if read_back is None:
            return Outcome.unverified(
                "Texto pt-BR enviado sem verificação de leitura.",
                meta={
                    "length": len(normalized),
                    "verified": False,
                    "has_diacritics": has_ptbr_diacritics(normalized),
                },
            )

        if actual is None:
            return Outcome.failed(
                "Não foi possível ler o texto de volta para verificação.",
                error_code="VERIFICATION_MISMATCH",
                recoverable=True,
                meta={
                    "expected": normalized,
                    "actual": None,
                    "ascii_loss": False,
                },
            )

        actual_norm = normalize_ptbr(actual)
        if actual_norm == normalized or normalized in actual_norm:
            return Outcome.done(
                "Texto pt-BR inserido e verificado com sucesso.",
                meta={
                    "length": len(normalized),
                    "verified": True,
                    "has_diacritics": has_ptbr_diacritics(normalized),
                },
            )

        ascii_loss = detect_ascii_loss(normalized, actual_norm)
        return Outcome.failed(
            "Divergência detectada na verificação do texto pt-BR.",
            error_code="VERIFICATION_MISMATCH",
            recoverable=True,
            meta={
                "expected": normalized,
                "actual": actual_norm,
                "ascii_loss": ascii_loss,
            },
        )
