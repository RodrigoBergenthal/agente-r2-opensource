"""Structured Outcome contract and <<<UNTRUSTED>>> isolation helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Literal

OutcomeStatus = Literal["started", "done", "unverified", "failed", "ask"]

UNTRUSTED_END_MARKER = "<<<END_UNTRUSTED>>>"
_ESCAPED_END_MARKER = "<<<END_UNTRUSTED_ESCAPED>>>"
_UNWRAP_RE = re.compile(
    r"^<<<UNTRUSTED(?:\s+source=[^>\r\n]+)?>>>\n(.*)\n<<<END_UNTRUSTED>>>$",
    re.DOTALL,
)


def wrap_untrusted(source: str, text: str) -> str:
    """Wrap external text in <<<UNTRUSTED>>> delimiters, neutralizing breakout markers."""
    safe_source = re.sub(r"[\r\n>]+", "_", (source or "unknown").strip()) or "unknown"
    safe_text = (text or "").replace(UNTRUSTED_END_MARKER, _ESCAPED_END_MARKER)
    return f"<<<UNTRUSTED source={safe_source}>>>\n{safe_text}\n{UNTRUSTED_END_MARKER}"


def unwrap_untrusted(text: str) -> str:
    """Extract the inner payload of a <<<UNTRUSTED>>> block, or return text unchanged."""
    if not text:
        return ""
    match = _UNWRAP_RE.match(text)
    if match:
        return match.group(1)
    return text


_SOURCE_RE = re.compile(r"^<<<UNTRUSTED(?:\s+source=([^>\r\n]+))?>>>")


def cap_untrusted(
    text: str,
    max_chars: int = 2500,
    *,
    default_source: str = "unknown",
) -> str:
    """Re-wrap a <<<UNTRUSTED>>> block with inner text capped to ``max_chars``.

    Preserves the original source tag when present. Returns ``""`` when there is
    no usable payload. Used by Narrator so Gemini Live can describe screen /
    research content without receiving unbounded trees.
    """
    if not text or max_chars <= 0:
        return ""
    source = default_source
    match = _SOURCE_RE.match(text.lstrip())
    if match and match.group(1):
        source = match.group(1).strip() or default_source
    inner = unwrap_untrusted(text)
    if not inner:
        return ""
    if len(inner) > max_chars:
        inner = inner[:max_chars].rstrip() + " …[truncated]"
    return wrap_untrusted(source, inner)


@dataclass
class Outcome:
    """Canonical result envelope shared by adapters, JobRuntime, and Orchestrator."""

    status: OutcomeStatus
    voice_summary: str
    untrusted_payload: str = ""
    error_code: str = ""
    recoverable: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def started(
        cls,
        voice_summary: str,
        *,
        untrusted_payload: str = "",
        meta: dict[str, Any] | None = None,
    ) -> Outcome:
        return started(voice_summary, untrusted_payload=untrusted_payload, meta=meta)

    @classmethod
    def done(
        cls,
        voice_summary: str,
        *,
        untrusted_payload: str = "",
        meta: dict[str, Any] | None = None,
    ) -> Outcome:
        return done(voice_summary, untrusted_payload=untrusted_payload, meta=meta)

    @classmethod
    def unverified(
        cls,
        voice_summary: str,
        *,
        untrusted_payload: str = "",
        meta: dict[str, Any] | None = None,
    ) -> Outcome:
        return unverified(voice_summary, untrusted_payload=untrusted_payload, meta=meta)

    @classmethod
    def failed(
        cls,
        voice_summary: str,
        *,
        error_code: str = "error",
        recoverable: bool = False,
        untrusted_payload: str = "",
        meta: dict[str, Any] | None = None,
    ) -> Outcome:
        return failed(
            voice_summary,
            error_code=error_code,
            recoverable=recoverable,
            untrusted_payload=untrusted_payload,
            meta=meta,
        )

    @classmethod
    def ask(
        cls,
        voice_summary: str,
        *,
        untrusted_payload: str = "",
        meta: dict[str, Any] | None = None,
    ) -> Outcome:
        return ask(voice_summary, untrusted_payload=untrusted_payload, meta=meta)


def started(
    voice_summary: str,
    *,
    untrusted_payload: str = "",
    meta: dict[str, Any] | None = None,
) -> Outcome:
    """Construct a `started` Outcome (returned in <200ms by JobRuntime)."""
    return Outcome(
        status="started",
        voice_summary=voice_summary,
        untrusted_payload=untrusted_payload,
        meta=dict(meta) if meta else {},
    )


def done(
    voice_summary: str,
    *,
    untrusted_payload: str = "",
    meta: dict[str, Any] | None = None,
) -> Outcome:
    """Construct a verified `done` Outcome."""
    return Outcome(
        status="done",
        voice_summary=voice_summary,
        untrusted_payload=untrusted_payload,
        meta=dict(meta) if meta else {},
    )


def unverified(
    voice_summary: str,
    *,
    untrusted_payload: str = "",
    meta: dict[str, Any] | None = None,
) -> Outcome:
    """Construct an `unverified` Outcome (executed without closed verification)."""
    return Outcome(
        status="unverified",
        voice_summary=voice_summary,
        untrusted_payload=untrusted_payload,
        meta=dict(meta) if meta else {},
    )


def failed(
    voice_summary: str,
    *,
    error_code: str = "error",
    recoverable: bool = False,
    untrusted_payload: str = "",
    meta: dict[str, Any] | None = None,
) -> Outcome:
    """Construct a `failed` Outcome with explicit error_code and recoverability."""
    return Outcome(
        status="failed",
        voice_summary=voice_summary,
        untrusted_payload=untrusted_payload,
        error_code=error_code,
        recoverable=recoverable,
        meta=dict(meta) if meta else {},
    )


def ask(
    voice_summary: str,
    *,
    untrusted_payload: str = "",
    meta: dict[str, Any] | None = None,
) -> Outcome:
    """Construct an `ask` Outcome requesting human disambiguation/confirmation."""
    return Outcome(
        status="ask",
        voice_summary=voice_summary,
        untrusted_payload=untrusted_payload,
        meta=dict(meta) if meta else {},
    )
