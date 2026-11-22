"""Unit tests for WindowsPasteDriver (SendInput Ctrl+V) and PtBrTextInjector integration."""

from __future__ import annotations

import ctypes
import sys

import pytest

import jarvis3.ptbr as ptbr
from jarvis3.ptbr import (
    InMemoryClipboard,
    MockPasteDriver,
    PasteDriver,
    PtBrTextInjector,
    WindowsPasteDriver,
)
from jarvis3.ptbr.injector import (
    INPUT_KEYBOARD,
    KEYEVENTF_KEYUP,
    VK_CONTROL,
    VK_V,
)

PTBR_SENTENCE = "Atenção, a revisão técnica concluída está ótima, ação imediata!"


def test_windows_paste_driver_exported_and_implements_protocol() -> None:
    assert "WindowsPasteDriver" in ptbr.__all__
    driver = WindowsPasteDriver(send_input_fn=lambda events: len(events))
    assert isinstance(driver, PasteDriver)


def test_windows_paste_driver_sends_exact_ctrl_v_sequence() -> None:
    captured: list[list[tuple[int, int]]] = []

    def fake_send_input(events: list[tuple[int, int]]) -> int:
        captured.append(list(events))
        return len(events)

    driver = WindowsPasteDriver(send_input_fn=fake_send_input)
    driver.paste()

    assert captured == [
        [
            (VK_CONTROL, 0),
            (VK_V, 0),
            (VK_V, KEYEVENTF_KEYUP),
            (VK_CONTROL, KEYEVENTF_KEYUP),
        ]
    ]


@pytest.mark.parametrize("returned_count", [0, 2, 3, 5])
def test_windows_paste_driver_raises_oserror_when_sent_count_mismatch(
    returned_count: int,
) -> None:
    driver = WindowsPasteDriver(send_input_fn=lambda _events: returned_count)
    with pytest.raises(OSError, match="SendInput failed"):
        driver.paste()


def test_windows_paste_driver_raises_runtime_error_off_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    driver = WindowsPasteDriver()
    with pytest.raises(RuntimeError, match="only supported on Windows"):
        driver.paste()


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 INPUT struct layout check")
def test_windows_paste_driver_win32_input_struct_layout_without_calling_sendinput() -> None:
    events = list(WindowsPasteDriver._CTRL_V_EVENTS)
    _ctypes, _wintypes, INPUT, inputs = WindowsPasteDriver._build_input_array(events)

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(INPUT) == 40
    else:
        assert ctypes.sizeof(INPUT) == 28

    assert len(inputs) == 4
    extracted = [(inp.type, inp.ki.wVk, inp.ki.dwFlags) for inp in inputs]
    assert extracted == [
        (INPUT_KEYBOARD, VK_CONTROL, 0),
        (INPUT_KEYBOARD, VK_V, 0),
        (INPUT_KEYBOARD, VK_V, KEYEVENTF_KEYUP),
        (INPUT_KEYBOARD, VK_CONTROL, KEYEVENTF_KEYUP),
    ]


def test_ptbr_injector_defaults_restore_delay_for_windows_paste_driver_and_preserves_clipboard() -> None:
    clipboard = InMemoryClipboard(initial="ORIGINAL_CLIP")
    pasted_buffer: list[str] = []
    sent_sequences: list[list[tuple[int, int]]] = []

    def fake_send_input(events: list[tuple[int, int]]) -> int:
        sent_sequences.append(list(events))
        # Simulate the OS pasting whatever is currently on the clipboard.
        pasted_buffer.append(clipboard.get_text() or "")
        return len(events)

    driver = WindowsPasteDriver(send_input_fn=fake_send_input)
    injector = PtBrTextInjector(clipboard, driver)

    assert injector.restore_delay_s == pytest.approx(0.10)

    outcome = injector.inject(PTBR_SENTENCE, read_back=lambda: "".join(pasted_buffer))

    assert outcome.status == "done"
    assert outcome.meta["verified"] is True
    assert outcome.meta["has_diacritics"] is True
    assert pasted_buffer == [PTBR_SENTENCE]
    assert clipboard.get_text() == "ORIGINAL_CLIP"
    assert len(sent_sequences) == 1
    assert sent_sequences[0] == [
        (VK_CONTROL, 0),
        (VK_V, 0),
        (VK_V, KEYEVENTF_KEYUP),
        (VK_CONTROL, KEYEVENTF_KEYUP),
    ]


def test_ptbr_injector_pure_mocks_keep_zero_restore_delay() -> None:
    clipboard = InMemoryClipboard(initial="ORIGINAL_CLIP")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)
    assert injector.restore_delay_s == 0.0
