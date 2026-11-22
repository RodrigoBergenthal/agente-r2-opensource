"""Tests for the Jarvis 3.0 pt-BR writing pipeline (normalizer + injector)."""

from __future__ import annotations

import unicodedata

import pytest

from jarvis3.ptbr import (
    ClipboardBackend,
    InMemoryClipboard,
    MockPasteDriver,
    PasteDriver,
    PtBrTextInjector,
    WindowsClipboard,
    detect_ascii_loss,
    has_ptbr_diacritics,
    normalize_ptbr,
)


# ---------------------------------------------------------------------------
# Normalizer tests
# ---------------------------------------------------------------------------


def test_normalize_ptbr_nfd_to_nfc() -> None:
    nfd_cafe = "cafe\u0301"
    nfd_acao = "ac\u0327a\u0303o"
    nfd_coracao = "corac\u0327a\u0303o"

    assert unicodedata.is_normalized("NFC", nfd_cafe) is False
    assert unicodedata.is_normalized("NFC", nfd_acao) is False

    assert normalize_ptbr(nfd_cafe) == "café"
    assert normalize_ptbr(nfd_acao) == "ação"
    assert normalize_ptbr(nfd_coracao) == "coração"
    assert unicodedata.is_normalized("NFC", normalize_ptbr(nfd_acao)) is True


def test_normalize_ptbr_preserves_diacritics_and_punctuation() -> None:
    all_diacritics = "áàâãéêíóôõúüçÁÀÂÃÉÊÍÓÔÕÚÜÇ"
    sentence = f"Olá, Rodrigo! {all_diacritics} — ação, café & coração (100%)?"
    assert normalize_ptbr(sentence) == sentence


def test_normalize_ptbr_line_endings_and_control_chars() -> None:
    raw = "\ufeffLinha 1\r\n\x00Linha\t2\x07\rLinha\u200b 3\x1b"
    assert normalize_ptbr(raw) == "Linha 1\nLinha\t2\nLinha 3"


def test_normalize_ptbr_collapse_whitespace() -> None:
    raw = "  Olá,   mundo\t\n  ação  "
    assert normalize_ptbr(raw, collapse_whitespace=False) == "  Olá,   mundo\t\n  ação  "
    assert normalize_ptbr(raw, collapse_whitespace=True) == "Olá, mundo ação"


def test_has_ptbr_diacritics() -> None:
    assert has_ptbr_diacritics("ação") is True
    assert has_ptbr_diacritics("cafe\u0301") is True
    assert has_ptbr_diacritics("ÁGUA") is True
    assert has_ptbr_diacritics("plain ascii 123!") is False
    assert has_ptbr_diacritics("") is False


@pytest.mark.parametrize(
    ("expected", "actual", "is_loss"),
    [
        ("olá mundo", "olá mundo", False),
        ("cafe\u0301", "café", False),
        ("ação", "prefixo ação sufixo", False),
        ("plain ascii", "plain ascii", False),
        ("plain ascii", "different ascii", False),
        ("ação", "acao", True),
        ("coração", "coraçao", True),
        ("café", "caf?", True),
        ("café", "caf\ufffd", True),
        ("ação", "aÃ§Ã£o", True),
        ("café", "cafÃ©", True),
        ("ação", "", True),
    ],
)
def test_detect_ascii_loss(expected: str, actual: str, is_loss: bool) -> None:
    assert detect_ascii_loss(expected, actual) is is_loss


# ---------------------------------------------------------------------------
# Injector tests
# ---------------------------------------------------------------------------


def test_protocols_and_lazy_windows_clipboard() -> None:
    clip = InMemoryClipboard("anterior")
    driver = MockPasteDriver(clip)
    assert isinstance(clip, ClipboardBackend)
    assert isinstance(driver, PasteDriver)
    assert isinstance(WindowsClipboard(), ClipboardBackend)


def test_injector_verified_done_and_restores_clipboard() -> None:
    clipboard = InMemoryClipboard("conteúdo prévio importante")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject("ac\u0327a\u0303o e cafe\u0301!", read_back=driver.read_back)

    assert outcome.status == "done"
    assert outcome.meta["verified"] is True
    assert outcome.meta["has_diacritics"] is True
    assert driver.buffer == "ação e café!"
    assert driver.paste_count == 1
    assert clipboard.get_text() == "conteúdo prévio importante"


def test_injector_verified_when_contained_in_existing_field() -> None:
    clipboard = InMemoryClipboard("salvo")
    driver = MockPasteDriver(clipboard, initial_buffer="Prefixo: ")
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject("coração", read_back=driver.read_back)

    assert outcome.status == "done"
    assert driver.buffer == "Prefixo: coração"
    assert clipboard.get_text() == "salvo"


def test_injector_unverified_when_no_read_back() -> None:
    clipboard = InMemoryClipboard("original")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject("Olá, coração!", read_back=None)

    assert outcome.status == "unverified"
    assert outcome.meta["verified"] is False
    assert driver.buffer == "Olá, coração!"
    assert clipboard.get_text() == "original"


def test_injector_detects_ascii_loss_and_fails_verification() -> None:
    clipboard = InMemoryClipboard("clipboard anterior")
    driver = MockPasteDriver(clipboard, simulate_ascii_loss=True)
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject("ação com café e maçã", read_back=driver.read_back)

    assert outcome.status == "failed"
    assert outcome.error_code == "VERIFICATION_MISMATCH"
    assert outcome.meta["ascii_loss"] is True
    assert driver.buffer == "acao com cafe e maca"
    assert clipboard.get_text() == "clipboard anterior"


def test_injector_fails_verification_on_none_read_back_result() -> None:
    clipboard = InMemoryClipboard("keep-me")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject("ação", read_back=lambda: None)

    assert outcome.status == "failed"
    assert outcome.error_code == "VERIFICATION_MISMATCH"
    assert clipboard.get_text() == "keep-me"


def test_injector_restores_clipboard_when_paste_raises() -> None:
    clipboard = InMemoryClipboard("não pode perder isso")
    driver = MockPasteDriver(clipboard, fail_with=RuntimeError("Ctrl+V falhou"))
    injector = PtBrTextInjector(clipboard, driver)

    with pytest.raises(RuntimeError, match="Ctrl\\+V falhou"):
        injector.inject("texto pt-BR: ação", read_back=driver.read_back)

    assert clipboard.get_text() == "não pode perder isso"


def test_injector_restores_clipboard_when_read_back_raises() -> None:
    clipboard = InMemoryClipboard("seguro")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    def broken_read_back() -> str | None:
        raise OSError("UI automation unavailable")

    with pytest.raises(OSError, match="UI automation unavailable"):
        injector.inject("café", read_back=broken_read_back)

    assert clipboard.get_text() == "seguro"


def test_injector_handles_empty_initial_clipboard() -> None:
    clipboard = InMemoryClipboard(None)
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject("maçã", read_back=driver.read_back)

    assert outcome.status == "done"
    assert driver.buffer == "maçã"


@pytest.mark.parametrize("empty_text", ["", "\x00\x07\ufeff\u200b"])
def test_injector_rejects_empty_text(empty_text: str) -> None:
    clipboard = InMemoryClipboard("intacto")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    outcome = injector.inject(empty_text, read_back=driver.read_back)

    assert outcome.status == "failed"
    assert outcome.error_code == "EMPTY_TEXT"
    assert driver.paste_count == 0
    assert clipboard.get_text() == "intacto"
