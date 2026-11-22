"""Unified Confirmation Policy (Level 0 / Level 1 Voice / Level 2 HUD) for Jarvis 3.0.

Enforces fail-closed confirmation gates before risky operations:
- Level 0: free execution (read-only / low-risk actions).
- Level 1: voice confirmation with TTL (e.g. ``code_agent edit``).
- Level 2: explicit HUD button confirmation (``ConfirmBanner``) with fail-closed timeout.

Voice affirmations such as ``Pode``, ``Sim, pode`` and ``Pode continuar`` resolve
the pending Level 1 gate. Live often re-calls the tool without ``confirmed=True``
after the user affirms — ``last_user_affirmed()`` lets the router treat that retry
as an approval (Jarvis 2.0 pattern).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import re
import time
import unicodedata
import uuid
from typing import TYPE_CHECKING, Any

from jarvis3.events import BaseEvent, EventBus
from jarvis3.orchestrator.outcome import Outcome

if TYPE_CHECKING:
    from jarvis3.ledger.store import SessionLedger

_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACE_RE = re.compile(r"\s+")

# Exact normalized phrases (after accent/punct strip).
_VOICE_APPROVE: frozenset[str] = frozenset(
    {
        "sim",
        "pode",
        "autorizo",
        "confirmo",
        "sim pode",
        "pode sim",
        "claro",
        "pode ir",
        "aprovado",
        "pode continuar",
        "sim pode continuar",
        "pode prosseguir",
        "sim pode prosseguir",
        "vai",
        "vai em frente",
        "ok",
        "okay",
        "beleza",
        "positivo",
        "isso",
        "isso mesmo",
        "confirma",
        "confirmado",
        "pode fazer",
        "pode editar",
        "pode alterar",
    }
)

_VOICE_DENY: frozenset[str] = frozenset(
    {
        "nao",
        "cancela",
        "cancelar",
        "negativo",
        "nao pode",
        "recuso",
        "para",
        "pare",
        "deixa",
        "deixa quieto",
        "nao quero",
    }
)

# Broader matchers for natural confirmations ("pode continuar com isso", …).
_APPROVE_RE = re.compile(
    r"^(?:"
    r"sim(?:\s+pode(?:\s+continuar|\s+prosseguir|\s+ir|\s+fazer|\s+editar)?)?"
    r"|pode(?:\s+continuar|\s+prosseguir|\s+ir|\s+sim|\s+fazer|\s+editar|\s+alterar)?"
    r"|autorizo|confirmo|confirmado|confirma|aprovado|claro|beleza|positivo|ok|okay"
    r"|vai(?:\s+em\s+frente)?"
    r"|isso(?:\s+mesmo)?"
    r")(?:\s+por\s+favor)?$",
    re.IGNORECASE,
)
_DENY_RE = re.compile(
    r"^(?:"
    r"nao(?:\s+pode|\s+quero)?"
    r"|cancela|cancelar|negativo|recuso|para|pare"
    r"|deixa(?:\s+quieto)?"
    r")(?:\s+por\s+favor)?$",
    re.IGNORECASE,
)


def _normalize_reply(text: str) -> str:
    """Lowercase, strip accents and punctuation, and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    no_punct = _PUNCT_RE.sub(" ", stripped.lower())
    return _SPACE_RE.sub(" ", no_punct).strip()


def classify_voice_reply(text: str) -> bool | None:
    """Return True (approve), False (deny), or None (unrelated)."""
    norm = _normalize_reply(text)
    if not norm:
        return None
    if norm in _VOICE_APPROVE or _APPROVE_RE.match(norm):
        return True
    if norm in _VOICE_DENY or _DENY_RE.match(norm):
        return False
    # Short utterances that start with a clear approve token.
    first = norm.split(" ", 1)[0]
    if first in {"sim", "pode", "ok", "okay", "claro", "autorizo", "confirmo"}:
        if any(tok in norm for tok in ("nao", "cancela", "para", "pare")):
            return False
        return True
    return None


@dataclass
class PendingConfirm:
    """Tracks a single pending Level 1 (voice) or Level 2 (HUD) confirmation."""

    request_id: str
    job_id: str
    level: int
    summary: str
    source: str
    expires_at: float
    resolved: bool = False
    approved: bool = False
    tool_name: str = ""
    tool_args: dict[str, Any] = field(default_factory=dict)


@dataclass
class FulfilledConfirm:
    """Short-lived record of a confirm that already started a job."""

    job_id: str
    tool_name: str
    prompt: str
    expires_at: float


class ConfirmPolicy:
    """Manages Level 0 / Level 1 (voice) / Level 2 (HUD) confirmation gates."""

    def __init__(
        self,
        *,
        event_bus: EventBus | None = None,
        ledger: SessionLedger | None = None,
        voice_ttl_s: float = 45.0,
        hud_timeout_s: float = 30.0,
        fulfilled_ttl_s: float = 120.0,
    ) -> None:
        self._event_bus = event_bus
        self._ledger = ledger
        self._voice_ttl_s = float(voice_ttl_s)
        self._hud_timeout_s = float(hud_timeout_s)
        self._fulfilled_ttl_s = float(fulfilled_ttl_s)
        self._pending: dict[str, PendingConfirm] = {}
        self._hud_futures: dict[str, asyncio.Future[bool]] = {}
        self._last_user_text: str = ""
        self._last_user_ts: float = 0.0
        self._fulfilled: list[FulfilledConfirm] = []

    def needs_confirmation(self, risk_level: int) -> int:
        """Map a numeric risk_level to confirmation level: 0 (free), 1 (voice), or 2 (HUD)."""
        if risk_level <= 0:
            return 0
        if risk_level == 1:
            return 1
        return 2

    def get_pending(self, request_id: str) -> PendingConfirm | None:
        """Return a tracked confirmation record by request_id, if known."""
        return self._pending.get(request_id)

    def note_user_utterance(self, text: str) -> None:
        """Record the latest user utterance for pending+affirm auto-approve."""
        clean = (text or "").strip()
        if not clean:
            return
        self._last_user_text = clean
        self._last_user_ts = time.monotonic()

    def last_user_text(self) -> str:
        return self._last_user_text

    def last_user_affirmed(self, *, max_age_s: float = 90.0) -> bool:
        """True when the latest user utterance is an explicit voice approval."""
        if not self._last_user_text:
            return False
        if max_age_s > 0 and (time.monotonic() - self._last_user_ts) > max_age_s:
            return False
        return classify_voice_reply(self._last_user_text) is True

    def last_user_denied(self, *, max_age_s: float = 90.0) -> bool:
        if not self._last_user_text:
            return False
        if max_age_s > 0 and (time.monotonic() - self._last_user_ts) > max_age_s:
            return False
        return classify_voice_reply(self._last_user_text) is False

    def get_latest_active_voice_pending(self) -> PendingConfirm | None:
        """Return the newest unresolved, unexpired Level 1 confirmation."""
        now = time.monotonic()
        active = [
            p
            for p in self._pending.values()
            if p.level == 1 and not p.resolved and now <= p.expires_at
        ]
        return active[-1] if active else None

    def find_pending_by_job_id(self, job_id: str) -> PendingConfirm | None:
        target = (job_id or "").strip()
        if not target:
            return None
        for pending in reversed(list(self._pending.values())):
            if pending.job_id == target and not pending.resolved:
                return pending
        return None

    def remember_fulfilled(
        self,
        *,
        job_id: str,
        tool_name: str = "",
        prompt: str = "",
    ) -> None:
        """Remember a just-started confirmed job so Live retries do not re-ask."""
        self._fulfilled.append(
            FulfilledConfirm(
                job_id=job_id,
                tool_name=(tool_name or "").strip(),
                prompt=(prompt or "").strip()[:240],
                expires_at=time.monotonic() + self._fulfilled_ttl_s,
            )
        )
        # Keep the list bounded.
        if len(self._fulfilled) > 16:
            self._fulfilled = self._fulfilled[-16:]

    def find_recent_fulfilled(
        self,
        *,
        tool_name: str = "",
        prompt: str = "",
        job_id: str = "",
    ) -> FulfilledConfirm | None:
        now = time.monotonic()
        self._fulfilled = [f for f in self._fulfilled if f.expires_at >= now]
        if job_id:
            for item in reversed(self._fulfilled):
                if item.job_id == job_id:
                    return item
        prompt_key = (prompt or "").strip()[:240]
        tool_key = (tool_name or "").strip()
        for item in reversed(self._fulfilled):
            if tool_key and item.tool_name and item.tool_name != tool_key:
                continue
            if prompt_key and item.prompt and item.prompt != prompt_key:
                continue
            if tool_key or prompt_key or job_id:
                return item
        return None

    def _emit_requested(self, pending: PendingConfirm, *, timeout_s: float) -> None:
        payload: dict[str, Any] = {
            "request_id": pending.request_id,
            "job_id": pending.job_id,
            "level": pending.level,
            "summary": pending.summary,
            "source": pending.source,
            "timeout_s": float(timeout_s),
        }
        if self._ledger is not None:
            self._ledger.append("confirm_requested", payload)
        if self._event_bus is not None:
            self._event_bus.publish(
                BaseEvent(event_type="confirm_requested", payload=payload)
            )

    def _emit_resolved(
        self,
        pending: PendingConfirm,
        *,
        approved: bool,
        reason: str = "",
    ) -> None:
        payload: dict[str, Any] = {
            "request_id": pending.request_id,
            "job_id": pending.job_id,
            "level": pending.level,
            "approved": bool(approved),
        }
        if reason:
            payload["reason"] = reason
        if self._ledger is not None:
            self._ledger.append("confirm_resolved", payload)
        if self._event_bus is not None:
            self._event_bus.publish(
                BaseEvent(event_type="confirm_resolved", payload=payload)
            )

    def request_voice_confirm(
        self,
        *,
        job_id: str,
        summary: str,
        source: str = "voice",
        tool_name: str = "",
        tool_args: dict[str, Any] | None = None,
    ) -> Outcome:
        """Create a Level 1 voice confirmation request and return Outcome.ask.

        If an active Level 1 confirmation already exists, coalesce into it so Live
        retries after ``Pode`` do not orphan the original request_id / job_id.
        """
        clean_summary = (summary or "").strip().rstrip("?")
        args = dict(tool_args or {})

        existing = self.get_latest_active_voice_pending()
        if existing is not None:
            existing.summary = clean_summary or existing.summary
            existing.source = source or existing.source
            existing.expires_at = time.monotonic() + self._voice_ttl_s
            if tool_name:
                existing.tool_name = tool_name
            if args:
                existing.tool_args = args
            # Keep the original job_id for status continuity unless empty.
            if job_id and not existing.job_id:
                existing.job_id = job_id
            return Outcome.ask(
                f"Posso {existing.summary}?",
                meta={
                    "request_id": existing.request_id,
                    "level": 1,
                    "job_id": existing.job_id,
                    "coalesced": True,
                },
            )

        request_id = f"confirm_{uuid.uuid4().hex[:10]}"
        pending = PendingConfirm(
            request_id=request_id,
            job_id=job_id,
            level=1,
            summary=clean_summary,
            source=source,
            expires_at=time.monotonic() + self._voice_ttl_s,
            tool_name=(tool_name or "").strip(),
            tool_args=args,
        )
        self._pending[request_id] = pending
        self._emit_requested(pending, timeout_s=self._voice_ttl_s)
        return Outcome.ask(
            f"Posso {clean_summary}?",
            meta={
                "request_id": request_id,
                "level": 1,
                "job_id": job_id,
            },
        )

    def resolve_voice_reply(self, text: str) -> tuple[PendingConfirm, bool] | None:
        """Resolve the most recent pending Level 1 confirmation from a spoken reply.

        Expired pending confirmations are resolved fail-closed (``approved=False``).
        Returns ``(pending, approved)`` when a confirmation was resolved, or ``None``
        when no pending confirmation exists or the utterance does not match an
        explicit approval/denial.
        """
        now = time.monotonic()
        unresolved = [
            p for p in self._pending.values() if p.level == 1 and not p.resolved
        ]
        if not unresolved:
            return None

        expired: list[PendingConfirm] = []
        active: list[PendingConfirm] = []
        for item in unresolved:
            if now > item.expires_at:
                item.resolved = True
                item.approved = False
                self._emit_resolved(item, approved=False, reason="expired")
                expired.append(item)
            else:
                active.append(item)

        if not active:
            # All pending confirmations expired -> fail-closed.
            return (expired[-1], False)

        decision = classify_voice_reply(text)
        if decision is None:
            return None

        approved = bool(decision)
        reason = "voice_approved" if approved else "voice_denied"
        target = active[-1]
        target.resolved = True
        target.approved = approved
        self._emit_resolved(target, approved=approved, reason=reason)
        return (target, approved)

    def mark_resolved(
        self,
        pending: PendingConfirm,
        *,
        approved: bool,
        reason: str = "",
    ) -> None:
        """Mark a pending confirmation resolved and emit ledger/bus events."""
        if pending.resolved:
            return
        pending.resolved = True
        pending.approved = bool(approved)
        self._emit_resolved(
            pending,
            approved=bool(approved),
            reason=reason or ("voice_approved" if approved else "voice_denied"),
        )

    def resolve_request(
        self,
        request_id: str,
        approved: bool,
        *,
        reason: str = "",
    ) -> PendingConfirm | None:
        """Resolve any pending confirmation by request_id (HUD or programmatic)."""
        pending = self._pending.get(request_id)
        if pending is None or pending.resolved:
            return None

        decision = bool(approved)
        pending.resolved = True
        pending.approved = decision
        self._emit_resolved(
            pending,
            approved=decision,
            reason=reason
            or ("hud_approved" if decision else "hud_denied"),
        )

        fut = self._hud_futures.get(request_id)
        if fut is not None and not fut.done():
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None

            fut_loop = fut.get_loop()
            if running_loop is fut_loop:
                fut.set_result(decision)
            else:

                def _finish(
                    f: asyncio.Future[bool] = fut, val: bool = decision
                ) -> None:
                    if not f.done():
                        f.set_result(val)

                fut_loop.call_soon_threadsafe(_finish)

        return pending

    async def request_hud_confirm(
        self,
        *,
        job_id: str,
        summary: str,
        source: str = "voice",
        timeout_s: float | None = None,
        tool_name: str = "",
        tool_args: dict[str, Any] | None = None,
    ) -> bool:
        """Request explicit Level 2 HUD confirmation and await resolution fail-closed."""
        effective_timeout = (
            self._hud_timeout_s if timeout_s is None else float(timeout_s)
        )
        clean_summary = (summary or "").strip()
        request_id = f"confirm_{uuid.uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()

        pending = PendingConfirm(
            request_id=request_id,
            job_id=job_id,
            level=2,
            summary=clean_summary,
            source=source,
            expires_at=time.monotonic() + effective_timeout,
            tool_name=(tool_name or "").strip(),
            tool_args=dict(tool_args or {}),
        )
        self._pending[request_id] = pending
        self._hud_futures[request_id] = fut
        self._emit_requested(pending, timeout_s=effective_timeout)

        approved = False
        reason = "timeout"
        try:
            approved = bool(await asyncio.wait_for(fut, timeout=effective_timeout))
            reason = "hud_approved" if approved else "hud_denied"
        except asyncio.TimeoutError:
            approved = False
            reason = "timeout"
        except Exception:
            approved = False
            reason = "error"
        finally:
            self._hud_futures.pop(request_id, None)
            if not pending.resolved:
                pending.resolved = True
                pending.approved = approved
                self._emit_resolved(pending, approved=approved, reason=reason)

        return approved

    def resolve_hud_confirm(self, request_id: str, approved: bool) -> bool:
        """Resolve a pending Level 2 HUD confirmation (called by HUD/bridge, never LLM)."""
        pending = self._pending.get(request_id)
        if pending is None or pending.level != 2 or pending.resolved:
            # Level 1 banners also go through ResolveConfirm — accept either level.
            resolved = self.resolve_request(
                request_id,
                approved,
                reason="hud_approved" if approved else "hud_denied",
            )
            return resolved is not None

        return self.resolve_request(
            request_id,
            approved,
            reason="hud_approved" if approved else "hud_denied",
        ) is not None


__all__ = [
    "ConfirmPolicy",
    "FulfilledConfirm",
    "PendingConfirm",
    "classify_voice_reply",
]
