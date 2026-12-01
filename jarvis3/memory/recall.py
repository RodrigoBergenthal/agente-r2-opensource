"""Search past voice sessions in the local Session Ledger ("o que falamos sobre X?")."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import unicodedata

from jarvis3.google.sanitize import sanitize_text_for_drive

_LEDGER_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_([0-9a-fA-F]+)\.jsonl$")
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "que", "sobre", "para", "pra", "com", "uma", "uns", "umas", "dos", "das",
        "nos", "nas", "por", "mas", "foi", "era", "ser", "tem", "ter", "voce",
        "isso", "esse", "essa", "este", "esta", "aquele", "aquela", "ele", "ela",
        "falamos", "falou", "falei", "conversamos", "conversa", "conversas",
        "lembra", "lembrar", "disse", "dissemos", "gente", "agente", "tava",
        "estava", "ontem", "hoje", "anteontem", "semana", "passada", "dia",
        "quando", "qual", "quais", "como", "onde", "mais", "muito", "tudo",
        "the", "and",
    }
)
_MAX_FILES = 60
_MAX_TURN_CHARS = 280
_CONTEXT_BEFORE = 1
_CONTEXT_AFTER = 2


def _brasilia() -> object:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/Sao_Paulo")
    except Exception:
        return timezone(timedelta(hours=-3))


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _keywords(text: str) -> set[str]:
    words = (w for w in _WORD_RE.findall(_fold(text)) if w not in _STOPWORDS)
    return {w[:-1] if len(w) > 4 and w.endswith("s") else w for w in words}


def resolve_recall_day(day: str, *, today: date) -> date | None:
    """Parse "hoje", "ontem", "anteontem", "YYYY-MM-DD" or "dd/mm[/yyyy]"."""
    raw = _fold(day).strip()
    if not raw:
        return None
    if raw == "hoje":
        return today
    if raw == "ontem":
        return today - timedelta(days=1)
    if raw == "anteontem":
        return today - timedelta(days=2)
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if iso:
        return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    br = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", raw)
    if br:
        year = int(br.group(3)) if br.group(3) else today.year
        if year < 100:
            year += 2000
        return date(year, int(br.group(2)), int(br.group(1)))
    return None


@dataclass
class RecallHit:
    session_id: str
    day: str
    time: str
    score: int
    lines: list[str] = field(default_factory=list)


def _load_turns(path: Path) -> list[tuple[str, str, float]]:
    turns: list[tuple[str, str, float]] = []
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return turns
    with handle:
        for raw_line in handle:
            try:
                parsed = json.loads(raw_line)
            except (json.JSONDecodeError, ValueError, TypeError):
                continue
            if not isinstance(parsed, dict):
                continue
            etype = str(parsed.get("event_type", ""))
            if etype not in ("user_said", "jarvis_spoke"):
                continue
            payload = parsed.get("payload")
            if not isinstance(payload, dict):
                continue
            text = " ".join(str(payload.get("text", "")).split())
            if not text or "<<<UNTRUSTED" in text or text.startswith("[SYSTEM]"):
                continue
            if not sanitize_text_for_drive(text, filename="session.md").ok:
                continue
            role = "Rodrigo" if etype == "user_said" else "R2"
            turns.append((role, text, float(parsed.get("ts", 0.0) or 0.0)))
    return turns


def search_past_conversations(
    ledger_dir: Path | str,
    query: str,
    *,
    day: str = "",
    now: datetime | None = None,
    exclude_path: Path | str | None = None,
    max_hits: int = 4,
) -> tuple[list[RecallHit], str]:
    """Return (hits, resolved_day_label). Without a query, return the start of that day's sessions."""
    directory = Path(ledger_dir)
    if not directory.is_dir():
        return [], ""
    tz = _brasilia()
    clock = now or datetime.now(tz)  # type: ignore[arg-type]
    target_day = resolve_recall_day(day, today=clock.date()) if day else None
    day_label = target_day.strftime("%d/%m/%Y") if target_day else ""
    exclude = Path(exclude_path).resolve() if exclude_path is not None else None

    files: list[tuple[str, str, Path]] = []
    for path in directory.glob("*.jsonl"):
        match = _LEDGER_FILE_RE.match(path.name)
        if match is None:
            continue
        if exclude is not None and path.resolve() == exclude:
            continue
        if target_day is not None and match.group(1) != target_day.isoformat():
            continue
        files.append((match.group(1), match.group(2), path))
    files.sort(key=lambda item: item[2].stat().st_mtime, reverse=True)
    files = files[:_MAX_FILES]

    query_kw = _keywords(query)
    hits: list[RecallHit] = []
    for file_day, session_id, path in files:
        turns = _load_turns(path)
        if not turns:
            continue
        if query_kw:
            scored = [
                (len(query_kw & _keywords(text)), idx)
                for idx, (_role, text, _ts) in enumerate(turns)
            ]
            scored = [(s, i) for s, i in scored if s > 0]
            if not scored:
                continue
            best_score, best_idx = max(scored, key=lambda item: (item[0], -item[1]))
        elif target_day is not None:
            user_idx = [i for i, (role, _t, _ts) in enumerate(turns) if role == "Rodrigo"]
            if not user_idx:
                continue
            best_score, best_idx = 1, user_idx[0]
        else:
            continue

        lo = max(0, best_idx - _CONTEXT_BEFORE)
        hi = min(len(turns), best_idx + _CONTEXT_AFTER + 1)
        lines = []
        for role, text, _ts in turns[lo:hi]:
            clipped = text if len(text) <= _MAX_TURN_CHARS else text[: _MAX_TURN_CHARS - 1] + "…"
            lines.append(f"{role}: {clipped}")
        ts = turns[best_idx][2]
        when = datetime.fromtimestamp(ts, tz) if ts else None  # type: ignore[arg-type]
        hits.append(
            RecallHit(
                session_id=session_id,
                day=when.strftime("%d/%m/%Y") if when else file_day,
                time=when.strftime("%H:%M") if when else "",
                score=best_score,
                lines=lines,
            )
        )

    hits.sort(key=lambda h: f"{h.day[6:]}{h.day[3:5]}{h.day[:2]}{h.time}", reverse=True)
    hits.sort(key=lambda h: -h.score)
    if query_kw:
        top_score = hits[0].score if hits else 0
        min_score = top_score if top_score <= 2 else top_score - 1
        hits = [h for h in hits if h.score >= max(1, min_score)]
    return hits[:max_hits], day_label


def format_recall_payload(hits: list[RecallHit]) -> str:
    blocks = []
    for hit in hits:
        header = f"Sessão {hit.day} {hit.time}".strip()
        blocks.append(header + "\n" + "\n".join(hit.lines))
    return "\n\n".join(blocks)


__all__ = [
    "RecallHit",
    "format_recall_payload",
    "resolve_recall_day",
    "search_past_conversations",
]
