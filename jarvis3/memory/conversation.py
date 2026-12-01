"""Local Markdown conversation memory store, deterministic digests, and prompt builder."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from jarvis3.google.sanitize import sanitize_text_for_drive

PROFILE_CATEGORIES: tuple[str, ...] = (
    "identity",
    "preferences",
    "projects",
    "relationships",
    "wishes",
    "notes",
)

IDLE_FLUSH_S: float = 1200.0
MAX_FACT_VALUE_CHARS: int = 380
PROMPT_CORE_CHARS: int = 900
PROMPT_INDEX_CHARS: int = 420
PROMPT_MAX_PER_CATEGORY: int = 6
PROMPT_MAX_DIGESTS: int = 3
PROMPT_MAX_DIGEST_CHARS: int = 450
MAX_DIGEST_TURNS: int = 40
MAX_DIGEST_INPUT_CHARS: int = 8000

MAX_SESSION_SECTION_CHARS: int = 1200
MAX_DAILY_SESSION_FILE_CHARS: int = 12000

_CATEGORY_HEADING_RE = re.compile(r"^##\s+([a-zA-Z0-9_-]+)\s*$")
_FACT_LINE_RE = re.compile(r"^-\s+\*\*(.+?)\*\*:\s*(.*)$")
_SESSION_SECTION_RE = re.compile(r"^##\s+(\d{2}:\d{2})\s+—\s+sessão\s+(.+?)\s*$")
_SESSION_DATE_FILE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")
_LEDGER_FILE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_([0-9a-fA-F]+)\.jsonl$")

_DECISION_MARKERS: tuple[str, ...] = (
    "decid",
    "vamos usar",
    "vamos fazer",
    "escolh",
    "defin",
    "fechado",
    "combinado",
    "aprovad",
    "ficou ",
    "fica ",
    "optamos",
    "optei",
    "preferi",
    "conclu",
    "resolv",
    "mantivemos",
    "manter ",
)

_OPEN_ISSUE_MARKERS: tuple[str, ...] = (
    "?",
    "pendente",
    "em aberto",
    "dúvida",
    "duvida",
    "ainda falta",
    "precisa verificar",
    "investigar",
    "avaliar",
    "bloqueio",
    "problema",
    "erro",
    "bug",
    "não sei",
    "nao sei",
    "a confirmar",
    "a decidir",
)

_NEXT_STEP_MARKERS: tuple[str, ...] = (
    "próximo passo",
    "proximo passo",
    "depois",
    "amanhã",
    "amanha",
    "em seguida",
    "falta ",
    "implementar",
    "testar",
    "rodar",
    "criar",
    "ajustar",
    "revisar",
    "continuar",
    "retomar",
    "lembrar de",
    "preciso ",
    "vou ",
)


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _truncate(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars == 1:
        return "…"
    return text[: max_chars - 1].rstrip() + "…"


def _clean_key(key: str) -> str:
    cleaned = _collapse_ws(key).replace("**", "").strip(":- ")
    return _truncate(cleaned, 120)


def _clean_value(value: str) -> str:
    return _truncate(_collapse_ws(value), MAX_FACT_VALUE_CHARS)


def _normalize_category(category: str | None) -> str:
    cat = _collapse_ws(category or "").lower()
    if cat in PROFILE_CATEGORIES:
        return cat
    return "notes"


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _empty_profile() -> dict[str, list[tuple[str, str]]]:
    return {cat: [] for cat in PROFILE_CATEGORIES}


def _parse_profile_markdown(text: str) -> dict[str, list[tuple[str, str]]]:
    data = _empty_profile()
    current_cat: str | None = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m_cat = _CATEGORY_HEADING_RE.match(line)
        if m_cat:
            cat_name = m_cat.group(1).lower()
            current_cat = cat_name if cat_name in PROFILE_CATEGORIES else None
            continue
        if current_cat is None:
            continue
        m_fact = _FACT_LINE_RE.match(line)
        if m_fact:
            k = _clean_key(m_fact.group(1))
            v = _clean_value(m_fact.group(2))
            if not k or not v:
                continue
            items = data[current_cat]
            items[:] = [(ek, ev) for ek, ev in items if ek.lower() != k.lower()]
            items.append((k, v))
    return data


def _render_profile_markdown(data: dict[str, list[tuple[str, str]]]) -> str:
    lines: list[str] = ["# Memória de Perfil", ""]
    for cat in PROFILE_CATEGORIES:
        lines.append(f"## {cat}")
        for k, v in data.get(cat, []):
            lines.append(f"- **{k}**: {v}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _parse_session_sections(text: str) -> list[tuple[str, str]]:
    """Return list of (session_id, full_section_text) in chronological order."""
    sections: list[tuple[str, str]] = []
    current_sid: str | None = None
    current_lines: list[str] = []

    for raw_line in (text or "").splitlines():
        m = _SESSION_SECTION_RE.match(raw_line.strip())
        if m:
            if current_sid is not None and current_lines:
                sections.append((current_sid, "\n".join(current_lines).strip()))
            current_sid = m.group(2).strip()
            current_lines = [raw_line.rstrip()]
        elif current_sid is not None:
            current_lines.append(raw_line.rstrip())

    if current_sid is not None and current_lines:
        sections.append((current_sid, "\n".join(current_lines).strip()))
    return sections


def _digest_body_hash(section_text: str) -> str:
    """Hash the digest body ignoring the HH:MM header line."""
    lines = (section_text or "").strip().splitlines()
    body = "\n".join(lines[1:]).strip() if len(lines) > 1 else ""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _render_daily_session_file(date_str: str, sections: list[str]) -> str:
    header = f"# Sessões de {date_str}\n\n"
    if not sections:
        return header
    return header + "\n\n".join(s.strip() for s in sections) + "\n"


def load_ledger_turns(ledger_path: Path | str) -> list[dict[str, Any]]:
    """Read user_said and jarvis_spoke turns from a session JSONL ledger.

    Omits any turn that fails drive sanitization and limits output to the most
    recent ``MAX_DIGEST_TURNS`` turns within ``MAX_DIGEST_INPUT_CHARS``.
    """
    path = Path(ledger_path)
    if not path.exists():
        return []

    raw_turns: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if not isinstance(parsed, dict):
                continue
            etype = str(parsed.get("event_type", "")).strip()
            if etype not in ("user_said", "jarvis_spoke"):
                continue
            payload = parsed.get("payload")
            if not isinstance(payload, dict):
                continue
            text = _collapse_ws(str(payload.get("text", "")))
            if not text:
                continue
            if not sanitize_text_for_drive(text, filename="session.md").ok:
                continue
            raw_turns.append(
                {
                    "role": "user" if etype == "user_said" else "assistant",
                    "event_type": etype,
                    "text": text,
                    "ts": float(parsed.get("ts", 0.0) or 0.0),
                }
            )

    if not raw_turns:
        return []

    recent = raw_turns[-MAX_DIGEST_TURNS:]
    kept_rev: list[dict[str, Any]] = []
    used_chars = 0
    for turn in reversed(recent):
        text = turn["text"]
        if not kept_rev and len(text) > MAX_DIGEST_INPUT_CHARS:
            clipped = dict(turn)
            clipped["text"] = _truncate(text, MAX_DIGEST_INPUT_CHARS)
            kept_rev.append(clipped)
            break
        if used_chars + len(text) > MAX_DIGEST_INPUT_CHARS:
            break
        kept_rev.append(turn)
        used_chars += len(text)

    kept_rev.reverse()
    return kept_rev


def _append_unique(bucket: list[str], item: str, *, limit: int = 3) -> None:
    if len(bucket) >= limit:
        return
    clean = _truncate(_collapse_ws(item), 150)
    if not clean:
        return
    norm = clean.lower()
    if any(existing.lower() == norm for existing in bucket):
        return
    bucket.append(clean)


def _matches_any(text_lower: str, markers: tuple[str, ...]) -> bool:
    return any(m in text_lower for m in markers)


def build_deterministic_digest(
    turns: list[dict[str, Any]],
    *,
    session_id: str,
    now_dt: datetime,
) -> str | None:
    """Build a short deterministic pt-BR digest from sanitized turns.

    Returns ``None`` if there is no valid ``user_said`` turn after sanitization.
    """
    safe_turns: list[dict[str, Any]] = []
    for t in turns or []:
        if not isinstance(t, dict):
            continue
        text = _collapse_ws(str(t.get("text", "")))
        if not text or "<<<UNTRUSTED" in text:
            continue
        if not sanitize_text_for_drive(text, filename="session.md").ok:
            continue
        role = str(t.get("role", "")).strip().lower()
        etype = str(t.get("event_type", "")).strip().lower()
        is_user = role == "user" or etype == "user_said"
        safe_turns.append({"is_user": is_user, "text": text})

    user_turns = [t["text"] for t in safe_turns if t["is_user"]]
    if not user_turns:
        return None

    decisions: list[str] = []
    open_issues: list[str] = []
    next_steps: list[str] = []

    # Assistant lines stay out: a wrong reply ("não me lembro desse título")
    # would be re-injected into the next Live session as a fact.
    for txt in user_turns:
        low = txt.lower()
        if _matches_any(low, _DECISION_MARKERS):
            _append_unique(decisions, txt, limit=3)
        if _matches_any(low, _OPEN_ISSUE_MARKERS):
            _append_unique(open_issues, txt, limit=3)
        if _matches_any(low, _NEXT_STEP_MARKERS):
            _append_unique(next_steps, txt, limit=3)

    if not decisions:
        non_q = [u for u in user_turns if "?" not in u]
        if non_q:
            _append_unique(decisions, f"Tema tratado: {non_q[0]}", limit=1)
        else:
            decisions.append("Nenhuma decisão explícita registrada.")

    if not open_issues:
        questions = [u for u in user_turns if "?" in u]
        if questions:
            _append_unique(open_issues, questions[-1], limit=1)
        else:
            open_issues.append("Nenhum assunto em aberto registrado.")

    if not next_steps:
        last_u = user_turns[-1]
        _append_unique(next_steps, f"Retomar: {last_u}", limit=1)

    sid = _collapse_ws(session_id) or "sem-id"
    header = f"## {now_dt.strftime('%H:%M')} — sessão {sid}"
    lines = [
        header,
        "### Decisões",
        *[f"- {item}" for item in decisions],
        "### Assuntos em aberto",
        *[f"- {item}" for item in open_issues],
        "### Próximo passo",
        *[f"- {item}" for item in next_steps],
    ]
    rendered = "\n".join(lines)
    if len(rendered) > MAX_SESSION_SECTION_CHARS:
        rendered = _truncate(rendered, MAX_SESSION_SECTION_CHARS)

    if not sanitize_text_for_drive(rendered, filename="session.md").ok:
        return None
    return rendered


class ConversationMemoryStore:
    """Thread-safe local Markdown store for profile facts, session digests, and index."""

    def __init__(self, memory_dir: Path | str) -> None:
        self.memory_dir = Path(memory_dir)
        self.profile_path = self.memory_dir / "profile.md"
        self.index_path = self.memory_dir / "index.md"
        self.sessions_dir = self.memory_dir / "sessions"
        self._lock = threading.RLock()
        self._last_digest_hashes: dict[str, str] = {}

    def load_profile(self) -> dict[str, list[tuple[str, str]]]:
        with self._lock:
            if not self.profile_path.exists():
                return _empty_profile()
            text = self.profile_path.read_text(encoding="utf-8", errors="replace")
            return _parse_profile_markdown(text)

    def _list_session_dates_unlocked(self) -> list[str]:
        if not self.sessions_dir.exists():
            return []
        dates: list[str] = []
        for entry in self.sessions_dir.iterdir():
            if entry.is_file() and _SESSION_DATE_FILE_RE.match(entry.name):
                dates.append(entry.stem)
        dates.sort(reverse=True)
        return dates

    def _write_index_unlocked(
        self,
        profile_data: dict[str, list[tuple[str, str]]] | None = None,
    ) -> None:
        data = profile_data if profile_data is not None else self.load_profile()
        dates = self._list_session_dates_unlocked()

        lines: list[str] = ["# Índice da Memória", "", "## Perfil"]
        any_profile = False
        for cat in PROFILE_CATEGORIES:
            keys = [k for k, _ in data.get(cat, [])]
            if keys:
                any_profile = True
                lines.append(f"- **{cat}**: {', '.join(keys)}")
        if not any_profile:
            lines.append("- (vazio)")

        lines.extend(["", "## Sessões"])
        if dates:
            for d in dates:
                lines.append(f"- {d}")
        else:
            lines.append("- (nenhuma)")

        content = "\n".join(lines).rstrip() + "\n"
        _atomic_write_text(self.index_path, content)

    def remember(self, category: str, key: str, value: str) -> tuple[bool, str, list[str]]:
        cat = _normalize_category(category)
        raw_key = str(key or "").strip()
        raw_val = str(value or "").strip()
        clean_k = _clean_key(raw_key)
        clean_v = _clean_value(raw_val)
        if not clean_k or not clean_v:
            return (False, "Chave e valor são obrigatórios.", [])

        san = sanitize_text_for_drive(f"{raw_key}: {raw_val}", filename="profile.md")
        if not san.ok:
            return (False, f"Conteúdo bloqueado por segurança ({san.reason}).", [])

        with self._lock:
            data = self.load_profile()
            items = data[cat]
            items[:] = [(ek, ev) for ek, ev in items if ek.lower() != clean_k.lower()]
            items.append((clean_k, clean_v))
            _atomic_write_text(self.profile_path, _render_profile_markdown(data))
            self._write_index_unlocked(data)
            return (True, f"Salvo em {cat}: {clean_k}.", ["profile.md", "index.md"])

    def forget(self, key: str, category: str | None = None) -> tuple[bool, str, list[str]]:
        clean_k = _clean_key(key)
        if not clean_k:
            return (False, "Chave obrigatória para remover.", [])

        if category is not None and str(category).strip():
            target_cats = (_normalize_category(category),)
        else:
            target_cats = PROFILE_CATEGORIES

        with self._lock:
            if not self.profile_path.exists():
                return (False, f"Nada encontrado para '{clean_k}'.", [])
            data = self.load_profile()
            removed = False
            for cat in target_cats:
                before = len(data[cat])
                data[cat] = [(ek, ev) for ek, ev in data[cat] if ek.lower() != clean_k.lower()]
                if len(data[cat]) < before:
                    removed = True

            if not removed:
                return (False, f"Nada encontrado para '{clean_k}'.", [])

            _atomic_write_text(self.profile_path, _render_profile_markdown(data))
            self._write_index_unlocked(data)
            return (True, f"Removido: {clean_k}.", ["profile.md", "index.md"])

    @staticmethod
    def load_ledger_turns(ledger_path: Path | str) -> list[dict[str, Any]]:
        return load_ledger_turns(ledger_path)

    @staticmethod
    def build_deterministic_digest(
        turns: list[dict[str, Any]],
        *,
        session_id: str,
        now_dt: datetime,
    ) -> str | None:
        return build_deterministic_digest(turns, session_id=session_id, now_dt=now_dt)

    def flush_session_digest(
        self,
        ledger_path: Path | str,
        *,
        session_id: str,
        clock: Callable[[], float] | None = None,
    ) -> list[str]:
        ts = clock() if clock is not None else time.time()
        now_dt = datetime.fromtimestamp(ts)
        turns = load_ledger_turns(ledger_path)
        digest = build_deterministic_digest(turns, session_id=session_id, now_dt=now_dt)
        if digest is None:
            return []

        body_hash = _digest_body_hash(digest)
        date_str = now_dt.strftime("%Y-%m-%d")
        rel_session = f"sessions/{date_str}.md"
        session_file = self.sessions_dir / f"{date_str}.md"

        with self._lock:
            if self._last_digest_hashes.get(session_id) == body_hash:
                return []

            existing_sections: list[tuple[str, str]] = []
            if session_file.exists():
                raw = session_file.read_text(encoding="utf-8", errors="replace")
                existing_sections = _parse_session_sections(raw)
                for sid, sec_text in reversed(existing_sections):
                    if sid == session_id:
                        if _digest_body_hash(sec_text) == body_hash:
                            self._last_digest_hashes[session_id] = body_hash
                            return []
                        break

            section_texts = [sec for _, sec in existing_sections]
            section_texts.append(digest)

            rendered = _render_daily_session_file(date_str, section_texts)
            while len(rendered) > MAX_DAILY_SESSION_FILE_CHARS and len(section_texts) > 1:
                section_texts.pop(0)
                rendered = _render_daily_session_file(date_str, section_texts)

            _atomic_write_text(session_file, rendered)
            self._last_digest_hashes[session_id] = body_hash
            self._write_index_unlocked()
            return [rel_session, "index.md"]


def backfill_prior_ledgers(
    store: ConversationMemoryStore,
    ledger_dir: Path | str,
    *,
    exclude_path: Path | str | None = None,
    max_files: int = 3,
) -> list[str]:
    """Digest the newest prior session ledgers that were never flushed.

    A restart used to open with an empty prompt whenever the previous process
    did not reach ``shutdown()`` (old build, kill, or crash). The current
    session file is excluded. Already-flushed digests are left unchanged.
    """
    directory = Path(ledger_dir)
    if max_files <= 0 or not directory.is_dir():
        return []

    exclude = Path(exclude_path).resolve() if exclude_path is not None else None
    candidates: list[Path] = []
    for path in directory.glob("*.jsonl"):
        match = _LEDGER_FILE_RE.match(path.name)
        if match is None:
            continue
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if exclude is not None and resolved == exclude:
            continue
        candidates.append(path)

    candidates.sort(key=lambda path: path.stat().st_mtime)
    chosen = candidates[-max_files:]
    written: list[str] = []
    for path in chosen:
        match = _LEDGER_FILE_RE.match(path.name)
        if match is None:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        rels = store.flush_session_digest(
            path,
            session_id=match.group(1),
            clock=lambda ts=mtime: ts,
        )
        written.extend(rels)
    return list(dict.fromkeys(written))


def _build_core_and_overflow(
    profile_data: dict[str, list[tuple[str, str]]],
    *,
    max_core_chars: int,
    max_per_category: int = PROMPT_MAX_PER_CATEGORY,
) -> tuple[str, dict[str, list[str]]]:
    """Select core facts (identity first, then others by recency) and overflow keys."""
    selected: dict[str, list[tuple[str, str]]] = {cat: [] for cat in PROFILE_CATEGORIES}
    selected_keys: dict[str, set[str]] = {cat: set() for cat in PROFILE_CATEGORIES}

    def _render_core() -> str:
        lines: list[str] = ["### Perfil (núcleo)"]
        for cat in PROFILE_CATEGORIES:
            items = selected[cat]
            if not items:
                continue
            lines.append(f"[{cat}]")
            for k, v in items:
                lines.append(f"- {k}: {v}")
        return "\n".join(lines) if len(lines) > 1 else ""

    def _try_add(cat: str, k: str, v: str) -> bool:
        if len(selected[cat]) >= max_per_category:
            return False
        selected[cat].append((k, v))
        candidate = _render_core()
        if len(candidate) <= max_core_chars:
            selected_keys[cat].add(k.lower())
            return True
        selected[cat].pop()
        return False

    # 1. Identity always included first (newest first, up to max_per_category).
    id_candidates = list(reversed(profile_data.get("identity", [])))[:max_per_category]
    for k, v in id_candidates:
        _try_add("identity", k, v)

    # 2. Remaining categories by recency (round-robin from newest to older).
    other_cats = [c for c in PROFILE_CATEGORIES if c != "identity"]
    per_cat_candidates: dict[str, list[tuple[str, str]]] = {
        c: list(reversed(profile_data.get(c, [])))[:max_per_category] for c in other_cats
    }
    for rank in range(max_per_category):
        for cat in other_cats:
            cands = per_cat_candidates[cat]
            if rank < len(cands):
                k, v = cands[rank]
                _try_add(cat, k, v)

    core_block = _render_core()
    if len(core_block) > max_core_chars:
        core_block = _truncate(core_block, max_core_chars)

    # 3. Overflow keys: any key in profile.md not included in core.
    overflow: dict[str, list[str]] = {}
    for cat in PROFILE_CATEGORIES:
        missed = [
            k for k, _ in profile_data.get(cat, []) if k.lower() not in selected_keys[cat]
        ]
        if missed:
            overflow[cat] = missed

    return core_block, overflow


def _build_index_block(
    overflow: dict[str, list[str]],
    *,
    max_index_chars: int,
) -> str:
    if not overflow or max_index_chars <= 0:
        return ""

    header = (
        "### Índice adicional (nomes sem valor)\n"
        "Nota: são apenas nomes de chaves fora do núcleo; não invente valores nem diga que pesquisou dias antigos."
    )
    if len(header) >= max_index_chars:
        return _truncate(header, max_index_chars)

    lines = [header]
    used = len(header)
    for cat in PROFILE_CATEGORIES:
        keys = overflow.get(cat)
        if not keys:
            continue
        prefix = f"- {cat}: "
        # Fit as many keys as possible within remaining budget.
        avail = max_index_chars - used - 1 - len(prefix)
        if avail <= 0:
            break
        fitted: list[str] = []
        acc_len = 0
        for k in keys:
            sep = ", " if fitted else ""
            if acc_len + len(sep) + len(k) > avail:
                break
            fitted.append(k)
            acc_len += len(sep) + len(k)
        if fitted:
            line = prefix + ", ".join(fitted)
            lines.append(line)
            used += 1 + len(line)

    if len(lines) == 1:
        return ""
    result = "\n".join(lines)
    if len(result) > max_index_chars:
        result = _truncate(result, max_index_chars)
    return result


def _load_recent_digests(
    sessions_dir: Path,
    *,
    max_digests: int,
    max_digest_chars: int,
) -> list[str]:
    if max_digests <= 0 or max_digest_chars <= 0 or not sessions_dir.exists():
        return []

    files = sorted(
        (p for p in sessions_dir.iterdir() if p.is_file() and _SESSION_DATE_FILE_RE.match(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )

    digests: list[str] = []
    for path in files:
        if len(digests) >= max_digests:
            break
        raw = path.read_text(encoding="utf-8", errors="replace")
        sections = _parse_session_sections(raw)
        for _, sec_text in reversed(sections):
            if len(digests) >= max_digests:
                break
            chunk = f"[{path.stem}]\n{sec_text.strip()}"
            if len(chunk) > max_digest_chars:
                chunk = _truncate(chunk, max_digest_chars)
            digests.append(chunk)
    return digests


def build_memory_prompt_block(
    memory_dir: Path | str | ConversationMemoryStore,
    *,
    max_core_chars: int = PROMPT_CORE_CHARS,
    max_index_chars: int = PROMPT_INDEX_CHARS,
    max_digests: int = PROMPT_MAX_DIGESTS,
    max_digest_chars: int = PROMPT_MAX_DIGEST_CHARS,
) -> str:
    """Build a compact prompt block strictly from the local memory cache.

    Reads only ``profile.md`` and ``sessions/*.md``. Returns ``""`` when empty.
    """
    base_dir = (
        memory_dir.memory_dir
        if isinstance(memory_dir, ConversationMemoryStore)
        else Path(memory_dir)
    )
    profile_path = base_dir / "profile.md"
    sessions_dir = base_dir / "sessions"

    profile_data = (
        _parse_profile_markdown(profile_path.read_text(encoding="utf-8", errors="replace"))
        if profile_path.exists()
        else _empty_profile()
    )

    core_block, overflow = _build_core_and_overflow(
        profile_data,
        max_core_chars=max_core_chars,
        max_per_category=PROMPT_MAX_PER_CATEGORY,
    )
    index_block = _build_index_block(overflow, max_index_chars=max_index_chars)
    digests = _load_recent_digests(
        sessions_dir,
        max_digests=max_digests,
        max_digest_chars=max_digest_chars,
    )

    parts: list[str] = []
    if core_block:
        parts.append(core_block)
    if index_block:
        parts.append(index_block)
    if digests:
        parts.append("### Resumos recentes\n" + "\n\n".join(digests))

    if not parts:
        return ""

    preamble = (
        "[MEMÓRIA DE CONVERSAS]\n"
        "Use estas informações de forma natural e discreta quando forem úteis; "
        "não recite a memória mecanicamente."
    )
    return preamble + "\n\n" + "\n\n".join(parts)


def compose_live_system_instruction(base_prompt: str, memory_block: str) -> str:
    """Cleanly append a memory block to the base system prompt without mutating it."""
    base = str(base_prompt or "")
    mem = str(memory_block or "").strip()
    if not mem:
        return base
    if not base.strip():
        return mem
    return f"{base.rstrip()}\n\n{mem}"


def build_live_clock_block(now: datetime | None = None) -> str:
    """Tell Live the real local date so training memory is not treated as today.

    Falls back to a fixed UTC−3 when the tzdata package is missing on Windows.
    """
    try:
        from zoneinfo import ZoneInfo

        brasilia = ZoneInfo("America/Sao_Paulo")
    except Exception:
        brasilia = timezone(timedelta(hours=-3))
    clock = now or datetime.now(brasilia)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=brasilia)
    else:
        clock = clock.astimezone(brasilia)
    weekdays = (
        "segunda-feira",
        "terça-feira",
        "quarta-feira",
        "quinta-feira",
        "sexta-feira",
        "sábado",
        "domingo",
    )
    return (
        "[AGORA]\n"
        f"Hoje é {weekdays[clock.weekday()]}, {clock.strftime('%d/%m/%Y')}, "
        f"{clock.strftime('%H:%M')} no horário de Brasília.\n"
        "Sua memória de treino está desatualizada em relação a esta data. "
        "Não diga que algo ainda vai lançar, estrear ou sair se a data que você lembra "
        "já passou. Antes de afirmar se um lançamento, estreia, versão, preço ou notícia "
        "já aconteceu, chame web_research com depth=quick e responda só depois do retorno."
    )


__all__ = [
    "PROFILE_CATEGORIES",
    "IDLE_FLUSH_S",
    "MAX_FACT_VALUE_CHARS",
    "PROMPT_CORE_CHARS",
    "PROMPT_INDEX_CHARS",
    "PROMPT_MAX_PER_CATEGORY",
    "PROMPT_MAX_DIGESTS",
    "PROMPT_MAX_DIGEST_CHARS",
    "MAX_DIGEST_TURNS",
    "MAX_DIGEST_INPUT_CHARS",
    "MAX_SESSION_SECTION_CHARS",
    "MAX_DAILY_SESSION_FILE_CHARS",
    "ConversationMemoryStore",
    "load_ledger_turns",
    "build_deterministic_digest",
    "backfill_prior_ledgers",
    "build_memory_prompt_block",
    "compose_live_system_instruction",
    "build_live_clock_block",
]
