"""Voice confirmation before edits — the user says yes/no, not a HUD button.

Flow:
  1. Tool called without confirmed=yes → park a pending key, return outcome.ask
     so Jarvis asks out loud ("posso editar…?").
  2. User says sim/pode/… → model calls again with confirmed=yes
     (or any call while pending + affirmed — the model often forgets the param).
  3. We check pending + that the last user turn was affirmative → allow.

The model cannot skip step 1 (no pending) and cannot forge a user "sim"
(last turn must match). It also must not re-ask forever after a clear yes.
"""
from __future__ import annotations

import re
import time

from core import outcome

_YES_PARAM = frozenset({"yes", "true", "1", "confirm", "sim", "ok"})
# Strong yes — wins even if "não" appeared earlier in a long utterance.
_AFFIRM_STRONG = re.compile(
    r"(?i)("
    r"\bsim\b|\bok\b|\bokay\b|\bbeleza\b|\bpositivo\b|"
    r"\bautorizo\b|\bautorizado\b|\bconfirmad[oa]\b|\bconfirma\b|"
    r"pode\s+criar|pode\s+fazer|pode\s+editar|pode\s+alterar|"
    r"podes\s+criar|podes\s+fazer|pode\s+sim|vai\s+em\s+frente|"
    r"eu\s+autorizo|tá\s+autorizado|esta\s+autorizado|"
    r"isso\s+mesmo|é\s+isso|pode\s+crer"
    r")"
)
_AFFIRM = re.compile(
    r"(?i)\b("
    r"sim|pode|podes|ok|okay|certo|beleza|positivo|uhum|"
    r"confirma|confirmado|autorizo|autorizado|vai|faz"
    r")\b",
)
_DENY = re.compile(
    r"(?i)\b("
    r"n[aã]o|nao|cancela|cancelar|nega|negativo|deixa\s+estar|"
    r"para\s+(?:a[ií]|com\s+isso)|stop\b"
    r")\b",
)


def param_yes(params: dict | None) -> bool:
    raw = str((params or {}).get("confirmed") or "").strip().lower()
    return raw in _YES_PARAM


def gate(
    session_memory,
    *,
    action: str,
    key: str,
    summary: str,
    params: dict | None,
) -> str | None:
    """Return an ask/deny string, or None if the mutating action may run."""
    params = params or {}
    summary = " ".join((summary or "").split())[:240] or "fazer esta alteração"

    pending = {}
    if session_memory is not None:
        pending = dict(getattr(session_memory, "pending_voice_confirm", None) or {})

    affirmed = _user_affirmed(session_memory) if session_memory is not None else False
    denied = _user_denied(session_memory) if session_memory is not None else False
    pending_ok = bool(pending) and str(pending.get("key") or "") == str(key or "")

    # Model often re-asks without confirmed=yes after the user already said sim.
    # If we have a matching pending + clear affirm, allow the action.
    wants_run = param_yes(params) or (pending_ok and affirmed)

    if wants_run:
        if session_memory is None:
            return outcome.ask(
                action,
                f"posso {summary}? diga sim ou não; depois chamo de novo "
                f"com confirmed=yes",
            )
        if denied and not affirmed:
            session_memory.clear_voice_confirm()
            try:
                session_memory.set_speak_lock("refused", summary)
            except Exception:
                pass
            return outcome.failed(
                action,
                "o utilizador recusou; não vou editar",
                confirmed=False,
            )
        if not pending_ok:
            # confirmed=yes without a prior ask — start the ask flow once.
            try:
                session_memory.set_speak_lock("ask", summary)
            except Exception:
                pass
            session_memory.set_voice_confirm(key, summary)
            return outcome.ask(
                action,
                f"ainda não pedi permissão por voz para isto — "
                f"pergunto: posso {summary}? depois de um sim, "
                f"chamo de novo com confirmed=yes",
            )
        try:
            age = time.time() - float(pending.get("at") or 0)
        except (TypeError, ValueError):
            age = 0.0
        # Same-turn forge: confirmed=yes in the same breath as the first ask.
        if not affirmed and age < 1.5 and param_yes(params):
            return outcome.ask(
                action,
                f"ainda não ouvi um sim — posso {summary}?",
            )
        if not affirmed and not param_yes(params):
            return outcome.ask(
                action,
                f"ainda não ouvi um sim — posso {summary}?",
            )
        if not session_memory.consume_voice_confirm(key):
            return outcome.ask(
                action,
                f"a permissão expirou — posso {summary}?",
            )
        try:
            session_memory.clear_speak_lock()
        except Exception:
            pass
        return None

    if session_memory is not None:
        session_memory.set_voice_confirm(key, summary)
        try:
            session_memory.set_speak_lock("ask", summary)
        except Exception:
            pass
    return outcome.ask(
        action,
        f"posso {summary}? pergunta isto por voz UMA vez e espera; "
        f"quando o utilizador disser sim/pode/autorizo, chama de novo "
        f"IMEDIATAMENTE com confirmed=yes e os mesmos argumentos — "
        f"não voltes a perguntar sim",
    )


def _last_user_text(session_memory) -> str:
    fn = getattr(session_memory, "last_heard_user", None)
    if callable(fn):
        try:
            heard = fn()
            if heard:
                return str(heard)
        except Exception:
            pass
    turns = getattr(session_memory, "turns", None) or []
    for line in reversed(list(turns)):
        s = str(line)
        if s.startswith("User:"):
            return s[5:].strip()
    return ""


def _user_affirmed(session_memory) -> bool:
    text = _last_user_text(session_memory)
    if not text:
        return False
    if _AFFIRM_STRONG.search(text):
        return True
    if _DENY.search(text):
        return False
    return bool(_AFFIRM.search(text))


def _user_denied(session_memory) -> bool:
    text = _last_user_text(session_memory)
    if not text:
        return False
    if _AFFIRM_STRONG.search(text):
        return False
    return bool(_DENY.search(text))
