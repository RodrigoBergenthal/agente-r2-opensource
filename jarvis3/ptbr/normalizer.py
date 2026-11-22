"""Unicode NFC normalization and pt-BR diacritic integrity utilities."""

from __future__ import annotations

from collections import Counter
import re
import unicodedata

PTBR_DIACRITICS: frozenset[str] = frozenset("áàâãéêíóôõúüçÁÀÂÃÉÊÍÓÔÕÚÜÇ")

_INVISIBLE_FORMAT_CHARS: frozenset[str] = frozenset({
    "\ufeff",  # BOM / ZERO WIDTH NO-BREAK SPACE
    "\u200b",  # ZERO WIDTH SPACE
    "\u200c",  # ZERO WIDTH NON-JOINER
    "\u200d",  # ZERO WIDTH JOINER
    "\u2060",  # WORD JOINER
})

_WHITESPACE_RUN_RE = re.compile(r"\s+")


def normalize_ptbr(text: str, *, collapse_whitespace: bool = False) -> str:
    """Normalize text to Unicode NFC while preserving pt-BR diacritics and punctuation.

    - Standardizes line endings (``\\r\\n`` and ``\\r`` -> ``\\n``).
    - Composes characters into Unicode NFC so combining sequences such as
      ``cafe\\u0301`` or ``ac\\u0327a\\u0303o`` become ``café`` / ``ação``.
    - Strips invisible control characters (Unicode category ``Cc``) except
      ``\\n`` and ``\\t``, as well as invisible zero-width/BOM format markers.
    - When ``collapse_whitespace`` is True, collapses whitespace runs to single
      spaces and strips leading/trailing whitespace.
    """
    if not text:
        return ""

    standardized = text.replace("\r\n", "\n").replace("\r", "\n")
    nfc = unicodedata.normalize("NFC", standardized)

    cleaned = "".join(
        ch
        for ch in nfc
        if (
            ch in ("\n", "\t")
            or (
                unicodedata.category(ch) != "Cc"
                and ch not in _INVISIBLE_FORMAT_CHARS
            )
        )
    )

    if collapse_whitespace:
        return _WHITESPACE_RUN_RE.sub(" ", cleaned).strip()
    return cleaned


def has_ptbr_diacritics(text: str) -> bool:
    """Return True if *text* contains at least one pt-BR accented letter or cedilla."""
    if not text:
        return False
    nfc = unicodedata.normalize("NFC", text)
    return any(ch in PTBR_DIACRITICS for ch in nfc)


def detect_ascii_loss(expected: str, actual: str) -> bool:
    """Return True if *expected* had pt-BR diacritics that were lost or corrupted in *actual*.

    Detects:
    - Total or partial loss of accents/cedilla (e.g. ``ação`` -> ``acao`` or ``açao``).
    - Replacement with ``?`` or ``\\ufffd`` (e.g. ``café`` -> ``caf?``).
    - Mojibake such as UTF-8 decoded as Latin-1 (e.g. ``ação`` -> ``aÃ§Ã£o``).
    """
    exp = normalize_ptbr(expected)
    if not has_ptbr_diacritics(exp):
        return False

    act = normalize_ptbr(actual)
    if exp == act or exp in act:
        return False

    if "\ufffd" in act and "\ufffd" not in exp:
        return True

    exp_diacritics = Counter(ch for ch in exp if ch in PTBR_DIACRITICS)
    act_diacritics = Counter(ch for ch in act if ch in PTBR_DIACRITICS)

    return any(act_diacritics[ch] < count for ch, count in exp_diacritics.items())
