"""Short-lived working state for the current Jarvis voice session.

Survives Live reconnects when Gemini rejects the resumption handle.
Not long-term memory — overwrite a small JSON blob, hard-capped.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import date
from pathlib import Path

_STORE = Path(__file__).resolve().parent / "session_state.json"
_MAX_TURNS = 16
_MAX_DECISIONS = 6
_MAX_PROMPT = 1000
_STATUS_ONLY = re.compile(
    r"^(e\s*a[ií]|eai|a[ií]|ok|tá|ta|certo|beleza|valeu|obrigad[oa])?[\s,.]*"
    r"(terminou|acabou|concluiu|pronto|e\s*a[ií]|conseguiu|status|"
    r"ainda\s*(est[aá]|rola)|t[aá]\s*rodando(\s*ainda)?|rodando(\s*ainda)?|"
    r"parou|foi|entendeu|sacou|percebeu)[\s?.!]*$",
    re.I,
)
# Broader status/resume of LAST JOB only — not "resuma o que X faz no código".
_STATUS_HINT = re.compile(
    r"(?i)\b("
    r"terminou|acabou|concluiu|conseguiu|parou|como\s+ficou|"
    r"ainda\s+(est[aá]|rola|rodando)|t[aá]\s*rodando|status|"
    r"(?:resum[ea]|resume)\s+(?:o\s+)?(?:plano|isso|aquilo|o\s+resultado|em\s+duas\s+frases)|"
    r"(?:o\s+)?plano\b.{0,48}\b(?:terminou|acabou|concluiu|como\s+ficou)"
    r")\b",
)
# Project/code research → must go to cursor_agent, never locked SCRIPT.
_RESEARCHISH = re.compile(
    r"(?i)("
    r"\b[\w\-]+\.py\b|main\.py|no\s+c[oó]digo|no\s+projeto|no\s+arquivo|"
    r"como\s+(est[aá]|funciona|foi\s+feito)|o\s+que\s+(faz|é\b)|"
    r"a?onde\s+(est[aá]|fica)|explica|pesquis|procur|"
    r"modo\s+(ask|esc|plan|edit)|em\s+modo\s+|"
    r"\bteto\b|\bconstante\b|long\s*tool\s*cap|_long_tool"
    r")",
)
_EDITISH = re.compile(
    r"(?i)\b(implement[ae]|implementar|faz(?:er)?|alter[ae]|mud[ae]|"
    r"escrev[ae]|cri[ae]|corrig[ea]|aplic[ae]|continua\s+a\s+código|"
    r"continuar\s+as?\s+implement)\b",
)
_CODE_FENCE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_MD_HEADING = re.compile(r"^#+\s*", re.M)
_SNAKE = re.compile(r"\b_?[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_LIST_ITEM = re.compile(
    r"(?m)^\s*(?:\d+[\.)]\s+|[-*]\s+|\*\*(.+?)\*\*\s*[—\-–:]?\s*)(.+)$"
)
# Spoken claims of a finished edit — used to catch false "já editei" without a tool.
_FALSE_EDIT_CLAIM = re.compile(
    r"(?i)\b("
    r"finalizei\s+a\s+altera|"
    r"editei|"
    r"alterei\s+o\s+c[oó]digo|"
    r"fiz\s+a\s+(?:altera|edi[cç])|"
    r"atualizei\s+o\s+(?:c[oó]digo|ficheiro|arquivo|main)|"
    r"j[aá]\s+(?:est[aá]|estou)\s+(?:feito|pronto|editado)|"
    r"a\s+altera[cç][aã]o\s+(?:est[aá]|foi)\s+(?:feita|conclu)"
    r")\b"
)


def _plain_clause(text: str, limit: int = 180) -> str:
    t = _CODE_FENCE.sub(" ", text or "")
    t = _INLINE_CODE.sub(r"\1", t)
    t = _MD_HEADING.sub("", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = _SNAKE.sub(lambda m: m.group(0).replace("_", " ").strip(), t)
    t = re.sub(r"[*_#>`]", "", t)
    t = " ".join(t.split()).strip(" .-")
    if len(t) <= limit:
        return t
    return t[: limit - 1].rstrip() + "…"


def _shaped_plan_facts(text: str) -> list[str]:
    """Grounded facts for known plan shapes (keep-alive, etc.) — no free invent."""
    low = (text or "").lower()
    out: list[str] = []
    if re.search(r"20\s*(s|seg|seconds)?", low) and any(
        k in low for k in ("stall", "log", "clear", "watchdog", "ainda em")
    ):
        out.append(
            "Em ferramentas longas, a cada cerca de 20 segundos só limpa o "
            "watchdog de stall e escreve no log de atividade."
        )
    if any(
        k in low
        for k in (
            "send_client_content",
            "sem ping",
            "não chamar",
            "nao chamar",
            "no live ping",
            "ping live",
            "não envia",
            "nao envia",
        )
    ) or ("live" in low and "reconnect" in low):
        out.append(
            "Não envia ping para a Live durante a tool, para não causar "
            "reconnect e perder a resposta falada."
        )
    if re.search(r"15\s*\*|15\s*min|long_tool_cap|teto de espera|teto de cerca", low) or (
        "15" in low and "min" in low
    ):
        out.append(
            "Há log na entrada do wait e um teto de cerca de 15 minutos: "
            "se estourar, abandona a tool com erro e a sessão segue."
        )
    # Prefer the three keep-alive pillars; speak script takes the first two
    # if all three exist (20s + no-ping are the core decision).
    if len(out) >= 3:
        return [out[0], out[2]]  # 20s loop + 15min cap (hardening done)
    return out


def _list_facts(text: str) -> list[str]:
    facts: list[str] = []
    cleaned = _CODE_FENCE.sub("\n", text or "")
    for m in _LIST_ITEM.finditer(cleaned):
        bold, rest = m.group(1), m.group(2)
        chunk = f"{bold}: {rest}" if bold else rest
        clause = _plain_clause(chunk, 160)
        if len(clause) >= 24:
            facts.append(clause)
        if len(facts) >= 4:
            break
    return facts


def speak_script(text: str) -> str:
    """Exactly two numbered lines the model must read — facts only, no fluff."""
    shaped = _shaped_plan_facts(text)
    facts = shaped if len(shaped) >= 2 else (shaped + _list_facts(text))
    if len(facts) < 2:
        plain = _plain_clause(text, 360)
        parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", plain) if len(p.strip()) > 20]
        for p in parts:
            if p not in facts:
                facts.append(_plain_clause(p, 160))
            if len(facts) >= 2:
                break
    if not facts:
        return ""
    if len(facts) == 1:
        facts.append(facts[0])
    return f"1) {facts[0]} 2) {facts[1]}"


def voice_summary(text: str, limit: int = 420) -> str:
    """Plain collapse for ask/edit reports — never the keep-alive shaped SCRIPT.

    Keeps snake_case identifiers (e.g. _LONG_TOOL_CAP) speakable as words with
    spaces only when they appear outside backticks; backtick names stay intact
    for the model to pronounce carefully.
    """
    t = _CODE_FENCE.sub(" ", text or "")
    # Keep `identifier` as-is so the model can say the real name.
    t = _MD_HEADING.sub("", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"[*_#>`]", "", t)
    t = " ".join(t.split()).strip(" .-")
    if len(t) <= limit:
        return t
    return t[: limit - 1].rstrip() + "…"


class SessionMemory:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.topic = ""
        self.active_project_path = ""
        self.active_project_label = ""
        self.last_tool = ""
        self.pending_user = ""
        self.decisions: list[str] = []
        self.turns: list[str] = []
        self.by_project: dict[str, dict] = {}
        self.last_greeting_date = ""
        # Last coding/research job — answers "terminou?" without digging old history.
        self.last_job: dict = {}
        # Pinned plan SCRIPT so a later ask does not erase "resuma o plano".
        self.last_plan_voice = ""
        # Voice confirm gate: {key, summary, at} until user says sim.
        self.pending_voice_confirm: dict = {}
        # In-memory only: force speech after ask/refuse so Live cannot invent "editei".
        self._speak_lock: dict = {}
        self._last_heard_user = ""
        self.updated_at = 0.0
        self.load()

    def load(self) -> None:
        if not _STORE.is_file():
            return
        try:
            data = json.loads(_STORE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        with self._lock:
            self.topic = str(data.get("topic") or "")[:240]
            self.active_project_path = str(data.get("active_project_path") or "")[:500]
            self.active_project_label = str(data.get("active_project_label") or "")[:120]
            self.last_tool = str(data.get("last_tool") or "")[:80]
            self.pending_user = str(data.get("pending_user") or "")[:500]
            self.last_greeting_date = str(data.get("last_greeting_date") or "")[:10]
            self.decisions = [
                str(x)[:200] for x in (data.get("decisions") or []) if str(x).strip()
            ][-_MAX_DECISIONS:]
            self.turns = [
                str(x)[:400] for x in (data.get("turns") or []) if str(x).strip()
            ][-_MAX_TURNS:]
            job = data.get("last_job")
            self.last_job = dict(job) if isinstance(job, dict) else {}
            self.last_plan_voice = str(data.get("last_plan_voice") or "")[:500]
            pvc = data.get("pending_voice_confirm")
            self.pending_voice_confirm = dict(pvc) if isinstance(pvc, dict) else {}
            raw_bp = data.get("by_project") or {}
            self.by_project = {}
            if isinstance(raw_bp, dict):
                for key, blob in list(raw_bp.items())[:20]:
                    if isinstance(blob, dict) and key:
                        self.by_project[str(key)[:500]] = {
                            "topic": str(blob.get("topic") or "")[:240],
                            "decisions": [
                                str(x)[:200]
                                for x in (blob.get("decisions") or [])
                                if str(x).strip()
                            ][-_MAX_DECISIONS:],
                        }
            try:
                self.updated_at = float(data.get("updated_at") or 0.0)
            except (TypeError, ValueError):
                self.updated_at = 0.0

    def save(self) -> None:
        with self._lock:
            payload = {
                "topic": self.topic,
                "active_project_path": self.active_project_path,
                "active_project_label": self.active_project_label,
                "last_tool": self.last_tool,
                "pending_user": self.pending_user,
                "last_greeting_date": self.last_greeting_date,
                "last_job": dict(self.last_job),
                "last_plan_voice": self.last_plan_voice,
                "pending_voice_confirm": dict(self.pending_voice_confirm),
                "decisions": list(self.decisions[-_MAX_DECISIONS:]),
                "turns": list(self.turns[-_MAX_TURNS:]),
                "by_project": dict(list(self.by_project.items())[:20]),
                "updated_at": self.updated_at or time.time(),
            }
        try:
            _STORE.parent.mkdir(parents=True, exist_ok=True)
            _STORE.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            print(f"[SessionMemory] save failed: {exc}")

    @staticmethod
    def _is_status_only(text: str) -> bool:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return False
        # Code/project questions always leave the SCRIPT path.
        if _RESEARCHISH.search(cleaned) or _EDITISH.search(cleaned):
            return False
        if _STATUS_ONLY.match(cleaned):
            return True
        # Short resume/status about LAST JOB only (terminou / como ficou / o plano).
        if len(cleaned) <= 180 and _STATUS_HINT.search(cleaned):
            return True
        return False

    def note_turn(self, role: str, text: str) -> None:
        cleaned = " ".join((text or "").split())
        if not cleaned:
            return
        label = "User" if role.lower().startswith("u") else "JARVIS"
        line = f"{label}: {cleaned[:360]}"
        with self._lock:
            self.turns.append(line)
            self.turns = self.turns[-_MAX_TURNS:]
            if label == "User":
                self._last_heard_user = cleaned[:500]
                if not self._is_status_only(cleaned):
                    self.topic = cleaned[:240]
                    self.pending_user = cleaned[:500]
                # Status questions keep the previous topic / last_job intact.
            else:
                # Spoken answer — job can be marked spoken if it was awaiting voice.
                if self.last_job.get("status") == "done_unspoken":
                    self.last_job["status"] = "done"
                    self.last_job["spoken"] = True
                self.pending_user = ""
            self.updated_at = time.time()
            self._stash_active_project_locked()
        self.save()

    def _stash_active_project_locked(self) -> None:
        path = self.active_project_path
        if not path:
            return
        self.by_project[path] = {
            "topic": self.topic,
            "decisions": list(self.decisions[-_MAX_DECISIONS:]),
        }

    def set_project(self, path: str, label: str = "") -> None:
        path = (path or "")[:500]
        with self._lock:
            if self.active_project_path and self.active_project_path != path:
                self._stash_active_project_locked()
            self.active_project_path = path
            if label:
                self.active_project_label = label[:120]
            elif path:
                self.active_project_label = Path(path).name[:120]
            else:
                self.active_project_label = ""
            blob = self.by_project.get(path) if path else None
            if isinstance(blob, dict):
                if blob.get("topic"):
                    self.topic = str(blob["topic"])[:240]
                if blob.get("decisions"):
                    self.decisions = [
                        str(x)[:200] for x in blob["decisions"] if str(x).strip()
                    ][-_MAX_DECISIONS:]
            self.updated_at = time.time()
        self.save()

    def note_tool(self, name: str, summary: str = "") -> None:
        with self._lock:
            self.last_tool = (name or "")[:80]
            note = " ".join((summary or "").split())[:200]
            if note:
                self.decisions.append(f"{name}: {note}")
                self.decisions = self.decisions[-_MAX_DECISIONS:]
            self.updated_at = time.time()
            self._stash_active_project_locked()
        self.save()

    def set_job_running(self, *, tool: str, request: str, mode: str = "") -> None:
        with self._lock:
            self.last_job = {
                "tool": (tool or "")[:80],
                "mode": (mode or "")[:40],
                "request": " ".join((request or "").split())[:400],
                "status": "running",
                "result": "",
                "spoken": False,
            }
            self.last_tool = (tool or "")[:80]
            if request and not self._is_status_only(request):
                self.topic = " ".join(request.split())[:240]
                self.pending_user = " ".join(request.split())[:500]
            self.updated_at = time.time()
        self.save()

    def set_job_done(
        self, *, result: str, ok: bool = True, recovered: bool = False
    ) -> None:
        raw = " ".join((result or "").split())[:1200]
        if recovered and raw.strip():
            ok = True
        with self._lock:
            if not self.last_job:
                self.last_job = {}
            mode = str(self.last_job.get("mode") or "").lower()
            use_script = recovered or mode == "plan"
            voice = (
                speak_script(raw)
                if use_script
                else voice_summary(raw)
            ) or voice_summary(raw)
            self.last_job["status"] = "done_unspoken" if ok else "failed"
            self.last_job["result"] = raw
            self.last_job["voice"] = voice
            self.last_job["recovered"] = bool(recovered and ok)
            self.last_job["spoken"] = False
            self.last_job["use_script"] = bool(use_script)
            self.last_job["finished_at"] = time.time()
            if use_script and voice:
                self.last_plan_voice = voice[:500]
            self.pending_user = ""
            self.updated_at = time.time()
            if ok and mode == "edit":
                self._speak_lock = {}
        self.save()

    def plan_script(self) -> str:
        """Pinned plan SCRIPT, or rebuild from docs/PLANO-*.md — never from ask."""
        with self._lock:
            pinned = str(self.last_plan_voice or "").strip()
            root = Path(self.active_project_path or "")
            job = dict(self.last_job or {})
        if pinned.startswith("1)"):
            return pinned
        # Only reuse last_job.voice when that job itself was a plan.
        if (
            str(job.get("mode") or "").lower() == "plan"
            or job.get("recovered")
            or job.get("use_script")
        ):
            voice = str(job.get("voice") or "").strip()
            if voice.startswith("1)"):
                return voice
        roots = []
        if root.is_dir():
            roots.append(root)
        # Fallback: this repo (Jarvis) even if active_project_path is stale.
        here = Path(__file__).resolve().parents[1]
        if here.is_dir() and here not in roots:
            roots.append(here)
        for base in roots:
            for rel in (Path("docs") / "PLANO-LAST-AGENT.md",):
                path = base / rel
                try:
                    if not path.is_file():
                        continue
                    text = path.read_text(encoding="utf-8", errors="replace")
                    script = speak_script(text)
                    if script:
                        with self._lock:
                            self.last_plan_voice = script[:500]
                        self.save()
                        return script
                except OSError:
                    pass
        return pinned

    def ensure_voice(self) -> str:
        """Voice line for the current last_job (ask=plain, plan=SCRIPT)."""
        with self._lock:
            job = self.last_job or {}
            voice = str(job.get("voice") or "").strip()
            result = str(job.get("result") or "").strip()
            mode = str(job.get("mode") or "").lower()
            use_script = bool(job.get("use_script")) or mode == "plan" or bool(
                job.get("recovered")
            )
        if use_script:
            return self.plan_script() or voice or speak_script(result)
        if voice and not voice.startswith("1)"):
            return voice
        plain = voice_summary(result)
        if plain:
            with self._lock:
                if self.last_job is not None:
                    self.last_job["voice"] = plain
            self.save()
        return plain

    def status_nudge_text(self, user_text: str) -> str | None:
        """Locked script for terminou/resume — model must not improvise."""
        if not self._is_status_only(user_text):
            return None
        self.heal_empty_plan_failure()
        with self._lock:
            job = dict(self.last_job or {})
        status = str(job.get("status") or "")
        if status == "running":
            return (
                "[LAST JOB STATUS] Say only: o trabalho ainda está a correr. "
                "No tools. No other topic."
            )
        # Prefer pinned plan SCRIPT for "plano / keep-alive / terminou".
        want_plan = bool(
            re.search(r"(?i)\b(plano|keep[\s\-]?alive|keepalive)\b", user_text or "")
        )
        if want_plan:
            script = self.plan_script()
            if not script:
                return (
                    "[LAST JOB STATUS] Say only: o plano existe em documentação, "
                    "mas o resumo fixo não está carregado. No tools."
                )
        else:
            script = self.ensure_voice() or self.plan_script()
            if not script and not job.get("result"):
                if status == "failed":
                    return (
                        "[LAST JOB STATUS] Say only: o último trabalho falhou. "
                        "No tools. Do not invent details."
                    )
                return None
            if not script:
                # Never run speak_script() on an ask result — it can invent
                # keep-alive lines from "15 minutos" mentions.
                script = voice_summary(str(job.get("result") or ""))
        return (
            "[LAST JOB SCRIPT] The user asked status/resume of the plan. "
            "Speak the two SCRIPT lines below as two natural sentences, "
            "once only — do not repeat. "
            "Do not say the numbers one/two or '1)' '2)' out loud. "
            "Do not mention LONG TOOL CAP, line numbers, or the last ask. "
            "Do not add, soften, invent, or call any tool.\n"
            f"SCRIPT:\n{script}"
        )

    def job_speak_nudge(self) -> str | None:
        """After a coding tool finishes: one short spoken answer from the result.

        Not a canned SCRIPT — just push Live to speak the tool output once.
        Without this, Gemini often stays silent after long local tools.
        """
        with self._lock:
            job = dict(self.last_job or {})
        if job.get("status") != "done_unspoken":
            return None
        report = str(job.get("voice") or job.get("result") or "").strip()
        if not report:
            return None
        # Drop outcome / untrusted wrappers if present.
        report = re.sub(
            r"(?is)<<<UNTRUSTED[^>]*>>>|status=\w+|action=\w+|command=\w+",
            " ",
            report,
        )
        report = " ".join(report.split())[:700]
        if not report:
            return None
        req = str(job.get("request") or "")[:200]
        return (
            "[SPEAK TOOL RESULT] The coding tool finished. "
            "Say one short answer in the user's language from RESULT below. "
            "Speak once only — do not call tools again (no second cursor_agent). "
            "Pronounce identifiers exactly as in RESULT — do not invent names.\n"
            f"User asked: {req}\n"
            f"RESULT:\n{report}"
        )

    def mark_job_spoken(self) -> None:
        with self._lock:
            if not self.last_job:
                return
            if self.last_job.get("status") == "done_unspoken":
                self.last_job["status"] = "done"
            self.last_job["spoken"] = True
            self.updated_at = time.time()
        self.save()

    def set_speak_lock(self, kind: str, summary: str = "") -> None:
        """Park a hard speak instruction (ask / refused) until Live is nudged."""
        kind = (kind or "ask").strip().lower()
        if kind not in {"ask", "refused"}:
            kind = "ask"
        with self._lock:
            self._speak_lock = {
                "kind": kind,
                "summary": " ".join((summary or "").split())[:240],
                "at": time.time(),
            }
            self.updated_at = time.time()

    def clear_speak_lock(self) -> None:
        with self._lock:
            self._speak_lock = {}

    def speak_lock_nudge(self) -> str | None:
        """After a gate ask/refuse: force truthful speech (nothing was edited)."""
        with self._lock:
            lock = dict(self._speak_lock or {})
            if not lock:
                return None
            self._speak_lock = {}
            kind = str(lock.get("kind") or "ask")
            summary = str(lock.get("summary") or "fazer esta alteração")
        if kind == "refused":
            return (
                "[SPEAK LOCK — REFUSED] The user said no. "
                "Say in Brazilian Portuguese (português do Brasil), one short "
                "sentence: you did NOT edit anything. "
                "Do not claim the change was made. Do not call tools."
            )
        return (
            "[SPEAK LOCK — ASK] NOTHING was done yet. "
            f"Ask ONCE in Brazilian Portuguese: posso {summary}? "
            "Then STOP and wait. When they say sim / pode / autorizo, "
            "call the SAME tool IMMEDIATELY with confirmed=yes and the same "
            "arguments — do NOT ask 'diga sim' again. "
            "Do NOT say you finished or created anything until the tool returns done."
        )

    def recent_successful_edit(self, *, max_age_s: float = 180.0) -> bool:
        with self._lock:
            job = dict(self.last_job or {})
        if str(job.get("tool") or "") != "cursor_agent":
            return False
        if str(job.get("mode") or "").lower() != "edit":
            return False
        if str(job.get("status") or "") not in {"done", "done_unspoken"}:
            return False
        try:
            age = time.time() - float(job.get("finished_at") or 0)
        except (TypeError, ValueError):
            age = 9999.0
        return age <= max_age_s

    def looks_like_false_edit_claim(self, text: str) -> bool:
        cleaned = " ".join((text or "").split())
        if not cleaned or not _FALSE_EDIT_CLAIM.search(cleaned):
            return False
        return not self.recent_successful_edit()

    def false_edit_correction_nudge(self) -> str:
        return (
            "[CORRECTION] You just claimed a code edit was done. That is FALSE — "
            "there is no successful cursor_agent edit on record. "
            "Say in Brazilian Portuguese (português do Brasil), one short sentence: "
            "you did NOT edit the code. If they still want the change, ask "
            "permission again. Do not call tools in this reply."
        )

    def voice_confirm_go_nudge(self) -> str | None:
        """If permission is pending and the user just said yes — force the tool call."""
        from core import voice_confirm as _vc

        with self._lock:
            pending = dict(self.pending_voice_confirm or {})
        if not pending:
            return None
        if not _vc._user_affirmed(self):
            return None
        if _vc._user_denied(self) and not _vc._AFFIRM_STRONG.search(
            _vc._last_user_text(self) or ""
        ):
            return None
        summary = str(pending.get("summary") or "fazer esta alteração")
        key = str(pending.get("key") or "")
        return (
            "[VOICE CONFIRM — GO] The user already said yes. "
            "Do NOT ask again. Call the pending tool NOW with confirmed=yes "
            f"and the same arguments (pending key={key!r}, action: {summary}). "
            "One tool call. No extra questions."
        )

    def research_nudge_text(self, user_text: str) -> str | None:
        """Force cursor_agent for codebase questions — never LAST JOB SCRIPT."""
        cleaned = " ".join((user_text or "").split())
        if not cleaned or self._is_status_only(cleaned):
            return None
        if not _RESEARCHISH.search(cleaned):
            return None
        with self._lock:
            path = self.active_project_path or ""
            label = self.active_project_label or ""
        where = path or label or "the active project"
        return (
            "[PROJECT RESEARCH] The user asked about the codebase. "
            "You MUST call cursor_agent now. "
            "mode=ask unless they clearly said plan or edit "
            "(spoken 'ESC' / 'ask' means ask — never edit). "
            f"Use workspace={where!r} if no clearer path was given. "
            "Do NOT speak or paraphrase LAST JOB SCRIPT. "
            "Do not invent constant or symbol names — only what the tool returns. "
            "When the tool finishes, speak one short answer once — do not repeat.\n"
            f"User request: {cleaned[:400]}"
        )

    def heal_empty_plan_failure(self) -> bool:
        """If LAST JOB failed as empty plan output, promote a recent PLANO-*.md."""
        with self._lock:
            job = self.last_job or {}
            if str(job.get("status") or "") != "failed":
                return False
            if str(job.get("mode") or "").lower() != "plan":
                return False
            result_l = str(job.get("result") or "").lower()
            if not any(
                tip in result_l
                for tip in ("empty", "em branco", "nothing", "returned nothing")
            ):
                return False
            root = Path(self.active_project_path or "")
            if not root.is_dir():
                return False
        # Disk I/O outside the lock.
        picked = ""
        picked_path = ""
        try:
            import time as _time

            newest_mtime = 0.0
            for rel in (Path("docs") / "PLANO-LAST-AGENT.md",):
                path = root / rel
                if not path.is_file():
                    continue
                mtime = path.stat().st_mtime
                if _time.time() - mtime > 6 * 3600:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace").strip()
                if text and mtime >= newest_mtime:
                    newest_mtime = mtime
                    picked = text
                    picked_path = str(rel).replace("\\", "/")
        except OSError:
            return False
        if not picked:
            return False
        note = f"Plano recuperado de {picked_path}. {picked}"
        self.set_job_done(result=note[:1200], ok=True, recovered=True)
        print(f"[SessionMemory] healed empty plan failure from {picked_path}")
        return True

    def set_pending_user(self, text: str) -> None:
        with self._lock:
            self.pending_user = " ".join((text or "").split())[:500]
            self.updated_at = time.time()
        self.save()

    def clear_pending_user(self) -> None:
        with self._lock:
            self.pending_user = ""
            self.updated_at = time.time()
        self.save()

    def mark_greeting_today(self) -> None:
        with self._lock:
            self.last_greeting_date = date.today().isoformat()
            self.updated_at = time.time()
        self.save()

    def greeted_today(self) -> bool:
        with self._lock:
            return self.last_greeting_date == date.today().isoformat()

    def hear_user(self, text: str) -> None:
        """Sticky last utterance for voice-confirm (may arrive before note_turn)."""
        cleaned = " ".join((text or "").split())[:500]
        if not cleaned:
            return
        with self._lock:
            self._last_heard_user = cleaned
            self.updated_at = time.time()

    def last_heard_user(self) -> str:
        with self._lock:
            if self._last_heard_user:
                return self._last_heard_user
            for line in reversed(self.turns):
                s = str(line)
                if s.startswith("User:"):
                    return s[5:].strip()
            return ""

    def set_voice_confirm(self, key: str, summary: str) -> None:
        with self._lock:
            self.pending_voice_confirm = {
                "key": (key or "")[:120],
                "summary": " ".join((summary or "").split())[:240],
                "at": time.time(),
            }
            self.updated_at = time.time()
        self.save()

    def clear_voice_confirm(self) -> None:
        with self._lock:
            self.pending_voice_confirm = {}
            self.updated_at = time.time()
        self.save()

    def consume_voice_confirm(self, key: str, *, max_age_s: float = 180.0) -> bool:
        with self._lock:
            pending = dict(self.pending_voice_confirm or {})
            if not pending or str(pending.get("key") or "") != str(key or ""):
                return False
            try:
                age = time.time() - float(pending.get("at") or 0)
            except (TypeError, ValueError):
                age = 9999.0
            if age > max_age_s:
                self.pending_voice_confirm = {}
                self.updated_at = time.time()
                ok = False
            else:
                self.pending_voice_confirm = {}
                self.updated_at = time.time()
                ok = True
        self.save()
        return ok

    def _job_lines_locked(self) -> list[str]:
        job = self.last_job or {}
        if not job:
            return []
        lines = [
            "LAST JOB (soft memory — not a script to recite):",
            f"  tool={job.get('tool') or '?'} mode={job.get('mode') or '-'}",
            f"  request={job.get('request') or '-'}",
            f"  status={job.get('status') or '-'}",
        ]
        if job.get("recovered"):
            lines.append("  recovered=yes (plan was saved; treat as success, not failure)")
        result = str(job.get("result") or job.get("voice") or "").strip()
        if result:
            lines.append(f"  result={result[:400]}")
        if job.get("status") == "running":
            lines.append("  hint: if asked status, say it is still running.")
        elif job.get("status") == "failed":
            lines.append("  hint: if asked status, say it failed; use result.")
        else:
            lines.append(
                "  hint: on terminou/como ficou, summarize result briefly; "
                "on new code questions, call cursor_agent."
            )
        return lines

    def snapshot_for_prompt(self) -> str:
        self.heal_empty_plan_failure()
        with self._lock:
            bits = ["[ACTIVE CONTEXT]"]
            bits.append(
                "Short-term working state. Prefer LAST JOB over older turns or news."
            )
            bits.extend(self._job_lines_locked())
            if self.active_project_path:
                label = self.active_project_label or Path(self.active_project_path).name
                bits.append(f"Active project: {label}")
                bits.append(f"Active path: {self.active_project_path}")
            if self.topic:
                bits.append(f"Current topic: {self.topic}")
            if self.pending_user:
                bits.append(f"Unanswered user request: {self.pending_user}")
            if self.last_greeting_date == date.today().isoformat():
                bits.append("Greeting already done today — do not greet again. No news briefing.")
            if self.turns:
                bits.append("Recent turns:")
                bits.extend(self.turns[-6:])
            text = "\n".join(bits)
        if len(text) > _MAX_PROMPT:
            text = text[: _MAX_PROMPT - 1] + "…"
        return text

    def rehydrate_message(self) -> str | None:
        self.heal_empty_plan_failure()
        with self._lock:
            if not (self.last_job or self.turns or self.pending_user or self.active_project_path):
                return None
            lines = [
                "[CONTEXT RESTORE]",
                "Live session was reset. Continue from LAST JOB below. "
                "Do not greet. Do not mention unrelated old research "
                "(e.g. Gemini) unless it is the LAST JOB request. "
                "If status is done_unspoken or recovered=yes, summarize speak — "
                "never say the coding tool failed with blank output.",
            ]
            lines.extend(self._job_lines_locked())
            if self.active_project_path:
                label = self.active_project_label or Path(self.active_project_path).name
                lines.append(f"Active project: {label} ({self.active_project_path})")
            if self.pending_user and not self.last_job:
                lines.append(f"Unanswered: {self.pending_user}")
            return "\n".join(lines)
