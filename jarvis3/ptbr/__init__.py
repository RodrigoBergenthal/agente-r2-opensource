"""pt-BR writing pipeline (Unicode NFC normalizer + clipboard/Unicode injector)."""

from jarvis3.ptbr.injector import (
    ClipboardBackend,
    InMemoryClipboard,
    MockPasteDriver,
    PasteDriver,
    PtBrTextInjector,
    WindowsClipboard,
    WindowsPasteDriver,
)
from jarvis3.ptbr.normalizer import (
    detect_ascii_loss,
    has_ptbr_diacritics,
    normalize_ptbr,
)

__all__ = [
    "ClipboardBackend",
    "InMemoryClipboard",
    "MockPasteDriver",
    "PasteDriver",
    "PtBrTextInjector",
    "WindowsClipboard",
    "WindowsPasteDriver",
    "detect_ascii_loss",
    "has_ptbr_diacritics",
    "normalize_ptbr",
]
