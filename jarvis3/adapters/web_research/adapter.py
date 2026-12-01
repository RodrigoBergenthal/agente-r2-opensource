"""Unified WebResearchAdapter for Jarvis 3.0 (P0.5.2).

Fuses web_research + web_search into a single non-blocking BaseAdapter supporting
6 modes: search, research, news, price, compare, fetch_page.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jarvis3.adapters.web_research.cache import WebResearchCache
from jarvis3.adapters.web_research.providers import (
    DdgSearchBackend,
    GeminiGroundingBackend,
    GeminiQuotaBreaker,
    GroundingBackend,
    HttpFetcher,
    ReaderBackend,
    SafeHttpFetcher,
    SearchBackend,
)
from jarvis3.adapters.web_research.security import (
    DnsResolver,
    SSRFBlockedError,
    html_to_markdown,
    validate_public_url,
)
from jarvis3.jobs.contracts import (
    Artifact,
    BaseAdapter,
    CancelAck,
    EventEmitter,
    HealthStatus,
    JobHandle,
    JobResult,
    JobSnapshot,
    JobSpec,
    JobState,
)
from jarvis3.orchestrator.outcome import Outcome, wrap_untrusted

WEB_RESEARCH_MODES = frozenset(
    {"search", "research", "news", "price", "compare", "fetch_page"}
)

_MIN_USEFUL_LEN = 80
_MAX_FETCH_TEXT_CHARS = 12_000
_QUICK_MAX_SOURCES = 3
_DEEP_MAX_PAGES = 3
_DEEP_MAX_PAGE_CHARS = 6_000
_QUICK_SCAN_PAGE_CHARS = 30_000
_QUICK_EXCERPT_CHARS = 1_500
_READER_PAGE_CHARS = 12_000
_READER_ANSWER_MAX_CHARS = 320

_URL_RE = re.compile(r"https?://[^\s<>()\[\]\"']+")
_DATE_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{1,2}/\d{1,2}/(?:19|20)\d{2}\b"),
    re.compile(
        r"(?i)\b\d{1,2}\s+de\s+"
        r"(?:janeiro|fevereiro|mar[çc]o|abril|maio|junho|julho|agosto|"
        r"setembro|outubro|novembro|dezembro)\s+de\s+(?:19|20)\d{2}\b"
    ),
    re.compile(
        r"(?i)\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
        r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\s+\d{1,2},?\s+(?:19|20)\d{2}\b"
    ),
)
_WORD_RE = re.compile(r"[a-zA-ZÀ-ÿ0-9][a-zA-ZÀ-ÿ0-9._-]{2,}")
_NUMBER_RE = re.compile(r"(?:R\$|\$|€|£)?\d[\d.,]*(?:\s*(?:%|GB|TB|MB|MHz|GHz|W|ms|s|bi|mi|mil))?")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "para", "como", "mais", "menos", "com", "sem", "uma", "uns", "umas",
        "dos", "das", "nos", "nas", "pelo", "pela", "pelos", "pelas", "sobre",
        "entre", "apos", "após", "antes", "depois", "ainda", "tambem", "também",
        "muito", "muita", "muitos", "muitas", "isso", "isto", "esse", "essa",
        "este", "esta", "eles", "elas", "voce", "você", "que", "por", "não",
        "nao", "sim", "foi", "sao", "são", "ser", "tem", "ter", "seu", "sua",
        "seus", "suas", "the", "and", "for", "with", "that", "this", "from",
        "are", "was", "were", "have", "has", "had", "not", "but", "all", "can",
        "will", "into", "about", "more", "than", "their", "they", "them", "been",
        "its", "http", "https", "www", "com", "org", "net", "html", "source",
        "fonte", "fontes", "pagina", "página", "paginas", "páginas",
    }
)

_LEADING_FILLER_RE = re.compile(
    r"(?i)^(?:"
    r"pesquisa(?:r)?|busca(?:r)?|procura(?:r)?|sobre|"
    r"me\s+fala|me\s+fale|me\s+diz|me\s+diga|"
    r"o\s+que\s+[eé]|quem\s+[eé]|"
    r"aquele|aquela|l[aá]\s+sobre|"
    r"pra\s+mim|para\s+mim|por\s+favor"
    r")\s+"
)
_TRAILING_FILLER_RE = re.compile(
    r"(?i)\s+(?:pra\s+mim|para\s+mim|por\s+favor)\s*$"
)
_LIST_OR_CALENDAR_PREFIX_RE = re.compile(
    r"(?i)^(?:"
    r"list\s+of|lista\s+de|"
    r"how\s+long\s+is|quanto\s+tempo\s+dura|"
    r"calendar(?:io|y)?|calend[áa]rio|"
    r"release\s+calendar|release\s+schedule|schedule\s+of|"
    r"cronograma|[íi]ndice(?:\s+de)?|index\s+of|"
    r"top\s+\d+|"
    r"\d+\s+(?:lan[çc]amentos|melhores|best|new|upcoming|jogos|games|filmes|movies|"
    r"items|itens|t[íi]tulos|titulos|novidades|releases|things)|"
    r"category:|categoria:|archive:|arquivo:|tag:|tags:|"
    r"steam\s+calendar"
    r")\b"
)
_CALENDAR_INDEX_PHRASE_RE = re.compile(
    r"(?i)\b(?:"
    r"release\s+calendar|calend[áa]rio\s+de\s+lan[çc]amentos|"
    r"steam\s+calendar|upcoming\s+releases|all\s+releases|"
    r"release\s+dates?\s+(?:list|calendar|schedule)"
    r")\b"
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_PROPER_NOUN_MULTI_RE = re.compile(
    r"\b[A-ZÀ-Ý][a-zA-ZÀ-ÿ0-9]+(?:\s+[A-ZÀ-Ý][a-zA-ZÀ-ÿ0-9]+)+\b"
)
_ACRONYM_RE = re.compile(r"\b[A-Z]{2,}[0-9]*\b")
_FACT_VERB_RE = re.compile(
    r"(?i)\b(?:"
    r"lan[çc](?:ou|ado|ada|amento)|release[ds]?|publish(?:ed|es)?|publicad[oa]|"
    r"anunci(?:ou|ado|ada)|announced?|confirm(?:ou|ado|ada|ed)|"
    r"custa(?:m)?|cost[s]?|pre[çc]o|price[ds]?|"
    r"introduc(?:es|ed)|apresent(?:a|ou)|atualizad[oa]|"
    r"adot(?:ou|a)|valid(?:ou|a)|mostr(?:a|am)|shows?|"
    r"definid[oa]|estre(?:ia|ou)|cheg(?:a|ou)"
    r")\b"
)


def clean_spoken_query(query: str) -> str:
    """Remove pt-BR voice filler words while preserving the core search topic."""
    raw = " ".join((query or "").split()).strip()
    if not raw:
        return ""
    cleaned = raw
    for _ in range(5):
        updated = _LEADING_FILLER_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    for _ in range(3):
        updated = _TRAILING_FILLER_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return " ".join(cleaned.split()).strip() or raw


def _is_thin(text: str | None, min_len: int = _MIN_USEFUL_LEN) -> bool:
    if not text:
        return True
    stripped = text.strip()
    if not stripped:
        return True
    lower = stripped.lower()
    if lower.startswith("no results") or lower.startswith("no news"):
        return True
    return len(stripped) < min_len


def _format_ddg(query: str, results: list[dict[str, str]]) -> str:
    if not results:
        return ""
    lines = [f"### Search results for: {query}", ""]
    for idx, item in enumerate(results, start=1):
        title = str(item.get("title") or "").strip()
        snippet = str(item.get("snippet") or item.get("body") or "").strip()
        url = str(item.get("url") or item.get("href") or "").strip()
        if title:
            lines.append(f"{idx}. **{title}**")
        if snippet:
            lines.append(f"   {snippet}")
        if url:
            lines.append(f"   Source: {url}")
        lines.append("")
    return "\n".join(lines).strip()


def _format_news(query: str, results: list[dict[str, str]]) -> str:
    if not results:
        return ""
    lines = [f"### Latest news: {query}", ""]
    added = 0
    for item in results:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        added += 1
        source = str(item.get("source") or "").strip()
        snippet = str(item.get("snippet") or item.get("body") or "").strip()
        url = str(item.get("url") or item.get("href") or "").strip()
        src_suffix = f" [{source}]" if source else ""
        lines.append(f"{added}. **{title}**{src_suffix}")
        if snippet:
            lines.append(f"   {snippet[:180]}")
        if url:
            lines.append(f"   {url}")
        lines.append("")
    return "\n".join(lines).strip() if added else ""


def _format_compare(
    items: list[str],
    aspect: str,
    per_item_results: dict[str, list[dict[str, str]]],
) -> str:
    has_any = any(bool(rows) for rows in per_item_results.values())
    if not has_any:
        return ""
    lines = [f"### Comparison — {aspect.upper()}", ""]
    for item in items:
        lines.append(f"#### {item}")
        rows = per_item_results.get(item, [])
        if not rows:
            lines.append("- Sem dados encontrados.")
        else:
            for row in rows[:3]:
                title = str(row.get("title") or "").strip()
                snippet = str(row.get("snippet") or row.get("body") or "").strip()
                url = str(row.get("url") or row.get("href") or "").strip()
                if title and snippet:
                    lines.append(f"- **{title}**: {snippet}")
                elif snippet:
                    lines.append(f"- {snippet}")
                elif title:
                    lines.append(f"- {title}")
                if url:
                    lines.append(f"  {url}")
        lines.append("")
    return "\n".join(lines).strip()


def _build_voice_summary(mode: str, target: str, *, cache_hit: bool = False) -> str:
    short_target = target[:60].strip()
    suffix = " (cache)" if cache_hit else ""
    if mode == "fetch_page":
        return f"Página lida com sucesso{suffix}: {short_target}."
    if mode == "compare":
        return f"Comparação concluída{suffix} para {short_target}."
    if mode == "news":
        return f"Manchetes encontradas{suffix} para {short_target}."
    if mode == "price":
        return f"Consulta de preço concluída{suffix} para {short_target}."
    return f"Pesquisa ({mode}) concluída{suffix} para {short_target}."


def _extract_row_url(item: dict[str, str]) -> str:
    return str(item.get("url") or item.get("href") or "").strip()


def _extract_dates(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for pattern in _DATE_REGEXES:
        for match in pattern.findall(text):
            cleaned = " ".join(str(match).split()).strip()
            key = cleaned.lower()
            if cleaned and key not in seen:
                seen.add(key)
                found.append(cleaned)
    return found


def _extract_row_date(item: dict[str, str]) -> str:
    for key in ("date", "published", "published_at"):
        val = str(item.get(key) or "").strip()
        if val:
            return val
    combined = f"{item.get('title') or ''} {item.get('snippet') or item.get('body') or ''}"
    dates = _extract_dates(combined)
    return dates[0] if dates else ""


def _extract_urls_from_text(text: str) -> list[str]:
    if not text:
        return []
    urls: list[str] = []
    seen: set[str] = set()
    for raw in _URL_RE.findall(text):
        cleaned = raw.rstrip(".,;:!?)'\"]}")
        key = _normalize_url_key(cleaned)
        if cleaned and key not in seen:
            seen.add(key)
            urls.append(cleaned)
    return urls


def _normalize_url_key(url: str) -> str:
    parsed = urlparse((url or "").strip())
    scheme = (parsed.scheme or "").lower()
    netloc = (parsed.netloc or "").lower()
    path = (parsed.path or "").rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def _select_quick_rows(
    rows: list[dict[str, str]], max_sources: int = _QUICK_MAX_SOURCES
) -> list[dict[str, str]]:
    if not rows:
        return []
    with_url = [r for r in rows if _extract_row_url(r)]
    chosen = with_url[:max_sources] if with_url else rows[:max_sources]
    return chosen


def _format_quick_results(
    query: str,
    rows: list[dict[str, str]],
    *,
    grounded: str = "",
    max_sources: int = _QUICK_MAX_SOURCES,
) -> str:
    selected = _select_quick_rows(rows, max_sources=max_sources)
    grounded_clean = (grounded or "").strip()
    if not selected and not grounded_clean:
        return ""

    lines = [f"### Pesquisa rápida: {query}", ""]
    if grounded_clean:
        lines.append(grounded_clean)
        lines.append("")

    if selected:
        if grounded_clean:
            lines.append("#### Fontes")
            lines.append("")
        for idx, item in enumerate(selected, start=1):
            title = str(item.get("title") or "").strip() or _extract_row_url(item) or f"Fonte {idx}"
            snippet = str(item.get("snippet") or item.get("body") or "").strip()
            url = _extract_row_url(item)
            date_str = _extract_row_date(item)
            date_suffix = f" ({date_str})" if date_str else ""
            lines.append(f"{idx}. **{title}**{date_suffix}")
            if snippet:
                lines.append(f"   {snippet}")
            if url:
                lines.append(f"   Fonte: {url}")
            lines.append("")
    return "\n".join(lines).strip()


def _extract_keywords(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in _WORD_RE.findall((text or "").lower()):
        if match not in _STOPWORDS and not match.isdigit():
            tokens.add(match)
    return tokens


def _extract_numbers(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _NUMBER_RE.findall(text or ""):
        val = " ".join(match.split()).strip()
        if val and val not in seen:
            seen.add(val)
            found.append(val)
    return found


def _truncate_clean(text: str, max_chars: int) -> str:
    cleaned = " ".join((text or "").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    cut = cleaned[: max_chars - 3].rsplit(" ", 1)[0].rstrip(" ,;:-")
    if not cut:
        cut = cleaned[: max_chars - 3].rstrip(" ,;:-")
    return f"{cut}..."


def _is_title_or_list_stub(text: str, title: str = "") -> bool:
    """Return True when text is only a list/calendar/index title or echoes page title."""
    clean = " ".join(_MD_LINK_RE.sub(r"\1", text or "").split()).strip(" #*_-•\"'")
    if len(clean) < 12:
        return True

    clean_norm = re.sub(r"[\s.:;!?|—–-]+$", "", clean).lower()
    if title:
        title_clean = " ".join(_MD_LINK_RE.sub(r"\1", title).split()).strip(" #*_-•\"'")
        title_norm = re.sub(r"[\s.:;!?|—–-]+$", "", title_clean).lower()
        if title_norm and (
            clean_norm == title_norm
            or (
                clean_norm.startswith(title_norm)
                and len(clean_norm) - len(title_norm) <= 18
                and not _extract_dates(clean)
            )
        ):
            return True

    has_full_date = bool(_extract_dates(clean))
    has_fact_verb = bool(_FACT_VERB_RE.search(clean))
    if _LIST_OR_CALENDAR_PREFIX_RE.search(clean):
        if len(clean) <= 140 or not (has_full_date and has_fact_verb):
            return True

    if _CALENDAR_INDEX_PHRASE_RE.search(clean) and len(clean) <= 140 and not has_full_date:
        return True

    if len(clean) < 60 and not has_full_date and not _extract_numbers(clean):
        words = clean.split()
        has_title_sep = any(sep in clean for sep in (" | ", " — ", " – ", " - "))
        if len(words) < 9 or has_title_sep or not has_fact_verb:
            return True

    return False


def _has_proper_noun(sentence: str) -> bool:
    if _PROPER_NOUN_MULTI_RE.search(sentence):
        return True
    if _ACRONYM_RE.search(sentence):
        return True
    words = re.findall(r"[A-Za-zÀ-ÿ0-9][A-Za-zÀ-ÿ0-9'-]*", sentence)
    for word in words[1:]:
        if len(word) >= 2 and word[0].isupper() and any(ch.islower() for ch in word[1:]):
            return True
    return False


def _extract_fact_sentences(
    texts: Any,
    query: str,
    *,
    max_sentences: int = 3,
    max_chars: int = 400,
    titles: set[str] | None = None,
) -> str:
    """Extract up to `max_sentences` factual sentences (proper noun, date, or number)."""
    if isinstance(texts, str):
        raw_texts = [texts]
    else:
        raw_texts = [str(t) for t in (texts or []) if t]

    query_kw = _extract_keywords(query)
    candidates: list[tuple[int, int, str]] = []
    seen_norm: set[str] = set()
    seq = 0

    for block in raw_texts:
        for raw_line in block.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("```"):
                continue
            low = line.lower()
            if low.startswith(("fonte:", "source:", "http://", "https://")):
                continue
            if low in ("(page had no readable text)", "(sem trecho extraível)"):
                continue

            cleaned_line = _MD_LINK_RE.sub(r"\1", line)
            cleaned_line = re.sub(r"^[-*>]\s+", "", cleaned_line)
            cleaned_line = re.sub(r"^\d+\.\s+", "", cleaned_line)
            cleaned_line = cleaned_line.replace("**", "").replace("__", "").strip()
            if not cleaned_line:
                continue

            for raw_sent in re.split(r"(?<=[.!?])\s+", cleaned_line):
                sent = " ".join(raw_sent.split()).strip()
                if len(sent) < 15:
                    continue
                if _is_title_or_list_stub(sent):
                    continue
                if titles and any(_is_title_or_list_stub(sent, title=t) for t in titles if t):
                    continue

                has_date = bool(_extract_dates(sent))
                has_number = bool(_extract_numbers(sent))
                has_proper = _has_proper_noun(sent)
                if not (has_date or has_number or has_proper):
                    continue

                norm = sent.lower()
                if norm in seen_norm:
                    continue
                seen_norm.add(norm)

                overlap = len(query_kw & _extract_keywords(sent))
                score = (
                    (4 if has_date else 0)
                    + (3 if has_proper else 0)
                    + (2 if has_number else 0)
                    + (3 * min(overlap, 4))
                    + (1 if _FACT_VERB_RE.search(sent) else 0)
                )
                candidates.append((score, seq, sent))
                seq += 1

    if not candidates:
        return ""

    candidates.sort(key=lambda item: (-item[0], item[1]))
    picked: list[str] = []
    total_len = 0

    for _score, _idx, sent in candidates:
        if len(picked) >= max_sentences:
            break
        formatted = sent if sent.endswith((".", "!", "?")) else f"{sent}."
        sep = 1 if picked else 0
        if total_len + sep + len(formatted) <= max_chars:
            picked.append(formatted)
            total_len += sep + len(formatted)
        elif not picked:
            picked.append(_truncate_clean(formatted, max_chars))
            break

    return " ".join(picked)


def _rank_rows_for_fetch(
    rows: list[dict[str, str]], query: str
) -> list[dict[str, str]]:
    """Order rows so the one whose title/snippet best matches the query is opened first."""
    query_kw = _extract_keywords(query)

    def _score(item: tuple[int, dict[str, str]]) -> tuple[int, int]:
        idx, row = item
        text = f"{row.get('title') or ''} {row.get('snippet') or row.get('body') or ''}"
        return (-len(query_kw & _extract_keywords(text)), idx)

    return [row for _idx, row in sorted(enumerate(rows), key=_score)]


def _relevant_excerpt(page_md: str, query: str, max_chars: int = _QUICK_EXCERPT_CHARS) -> str:
    """Return the page window around the paragraph that best matches the query."""
    text = (page_md or "").strip()
    if len(text) <= max_chars:
        return text
    blocks = [b.strip() for b in re.split(r"\n\s*\n|\n(?=[-*#|] )", text) if b.strip()]
    if not blocks:
        return text[:max_chars].strip()
    query_kw = _extract_keywords(query)

    def _block_score(block: str) -> int:
        overlap = len(query_kw & _extract_keywords(block))
        return 3 * overlap + (2 if _extract_dates(block) else 0) + (1 if _extract_numbers(block) else 0)

    scores = [_block_score(b) for b in blocks]
    best = max(range(len(blocks)), key=lambda i: (scores[i], -i))
    if scores[best] <= 0:
        return text[:max_chars].strip()

    lo = hi = best
    total = len(blocks[best])
    while True:
        grew = False
        if hi + 1 < len(blocks) and total + len(blocks[hi + 1]) + 2 <= max_chars:
            hi += 1
            total += len(blocks[hi]) + 2
            grew = True
        if lo - 1 >= 0 and total + len(blocks[lo - 1]) + 2 <= max_chars:
            lo -= 1
            total += len(blocks[lo]) + 2
            grew = True
        if not grew:
            break
    excerpt = "\n\n".join(blocks[lo : hi + 1])
    return excerpt[:max_chars].strip()


_RECENCY_RE = re.compile(
    r"\b(?:[uú]ltim[oa]s?|mais recentes?|atual|atualmente|hoje|agora|este ano|esse ano|neste ano|"
    r"latest|current|today|this year)\b",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


def _search_query_with_year(query: str, *, year: int | None = None) -> str:
    """Add the current year to "último/atual" queries so the index returns recent pages."""
    if not _RECENCY_RE.search(query or "") or _YEAR_RE.search(query or ""):
        return query
    if year is None:
        from datetime import datetime, timedelta, timezone

        year = datetime.now(timezone(timedelta(hours=-3))).year
    return f"{query} {year}"


def _rows_as_reader_source(rows: list[dict[str, str]]) -> tuple[str, str]:
    lines: list[str] = []
    for row in rows:
        title = str(row.get("title") or "").strip()
        snippet = str(row.get("snippet") or row.get("body") or "").strip()
        url = _extract_row_url(row)
        if title or snippet:
            lines.append(f"- {title} — {snippet} ({url})".strip())
    return ("resultados da busca", "\n".join(lines))


def _rows_have_real_fact(rows: list[dict[str, str]], query: str) -> bool:
    for row in rows:
        title = str(row.get("title") or "").strip()
        snippet = str(row.get("snippet") or row.get("body") or "").strip()
        if snippet and not _is_title_or_list_stub(snippet, title=title):
            return True
    return False


def _extract_short_lead(text: str, rows: list[dict[str, str]] | None = None) -> str:
    if rows:
        for row in rows:
            snippet = " ".join(str(row.get("snippet") or row.get("body") or "").split()).strip()
            if snippet:
                first_sent = re.split(r"(?<=[.!?])\s+", snippet, maxsplit=1)[0].strip()
                if len(first_sent) > 150:
                    first_sent = first_sent[:147].rstrip(" ,;:") + "..."
                return first_sent
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.lower().startswith(("fonte:", "source:", "http://", "https://")):
            continue
        cleaned = re.sub(r"^\d+\.\s+", "", line).replace("**", "").strip()
        if len(cleaned) >= 12:
            first_sent = re.split(r"(?<=[.!?])\s+", cleaned, maxsplit=1)[0].strip()
            if len(first_sent) > 150:
                first_sent = first_sent[:147].rstrip(" ,;:") + "..."
            return first_sent
    return ""


def _build_quick_voice_summary(
    query: str,
    text: str,
    rows: list[dict[str, str]] | None = None,
    *,
    cache_hit: bool = False,
    fetched_facts: str = "",
    fetch_failed: bool = False,
) -> str:
    short_target = query[:60].strip()
    suffix = " (cache)" if cache_hit else ""
    offer = "Quer que eu aprofunde?"

    facts_clean = " ".join((fetched_facts or "").split()).strip()
    if facts_clean:
        prefix = f"Sobre {short_target}{suffix}: "
        avail = max(80, 400 - len(prefix) - len(offer) - 1)
        body = _truncate_clean(facts_clean, avail)
        if not body.endswith((".", "!", "?")):
            body = f"{body}."
        return f"{prefix}{body} {offer}"

    if fetch_failed:
        lead = _extract_short_lead(text, rows=rows)
        warning = "Tentei abrir a página para conferir os detalhes, mas ela não abriu."
        if lead:
            lead_end = lead if lead.endswith((".", "!", "?")) else f"{lead}."
            prefix = f"Nos snippets para {short_target}{suffix}: "
            avail = max(40, 400 - len(prefix) - len(warning) - len(offer) - 2)
            lead_trimmed = _truncate_clean(lead_end, avail)
            if not lead_trimmed.endswith((".", "!", "?")):
                lead_trimmed = f"{lead_trimmed}."
            return f"{prefix}{lead_trimmed} {warning} {offer}"
        return (
            f"Encontrei resultados para {short_target}{suffix}, "
            f"mas a página não abriu para extrair os detalhes. {offer}"
        )

    snippet_texts = [
        str(r.get("snippet") or r.get("body") or "").strip()
        for r in (rows or [])
        if str(r.get("snippet") or r.get("body") or "").strip()
    ]
    row_titles = {str(r.get("title") or "").strip() for r in (rows or []) if r.get("title")}
    extracted = _extract_fact_sentences(
        snippet_texts if snippet_texts else [text],
        query,
        max_sentences=2,
        max_chars=220,
        titles=row_titles,
    )
    lead = extracted or _extract_short_lead(text, rows=rows)

    sources_labels: list[str] = []
    for row in _select_quick_rows(rows or [], max_sources=_QUICK_MAX_SOURCES):
        url = _extract_row_url(row)
        host = urlparse(url).netloc.removeprefix("www.") if url else ""
        title = str(row.get("title") or "").strip()
        label = host or title[:40]
        if label and label not in sources_labels:
            sources_labels.append(label)

    if not sources_labels:
        for url in _extract_urls_from_text(text)[:_QUICK_MAX_SOURCES]:
            host = urlparse(url).netloc.removeprefix("www.")
            if host and host not in sources_labels:
                sources_labels.append(host)

    sentences: list[str] = []
    if lead:
        lead_end = lead if lead.endswith((".", "!", "?")) else f"{lead}."
        sentences.append(f"Sobre {short_target}{suffix}: {lead_end}")
    else:
        sentences.append(f"Pesquisa rápida concluída{suffix} para {short_target}.")

    if sources_labels:
        shown = ", ".join(sources_labels[:3])
        sentences.append(f"Fontes no painel: {shown}.")
    else:
        sentences.append("As referências estão no painel.")

    sentences.append(offer)
    return " ".join(sentences)


@dataclass
class _QuickSearchResult:
    text: str
    backend_used: str
    rows: list[dict[str, str]]
    fetched_facts: str = ""
    fetched_url: str = ""
    fetch_attempted: bool = False
    fetch_failed: bool = False
    blocked_count: int = 0


@dataclass
class _DeepPage:
    url: str
    title: str
    markdown: str
    snippet: str = ""
    dates: list[str] = field(default_factory=list)


@dataclass
class _DeepResearchResult:
    text: str
    voice_summary: str
    backend_used: str
    urls_collected: list[str]
    fetched_urls: list[str]
    failed_urls: list[str]
    blocked_count: int


def _extract_page_title(url: str, markdown: str, row: dict[str, str] | None) -> str:
    if row:
        t = str(row.get("title") or "").strip()
        if t:
            return t
    for line in (markdown or "").splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    return urlparse(url).netloc or url


def _extract_content_lines(markdown: str) -> list[str]:
    lines: list[str] = []
    for raw in (markdown or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("#") or s.startswith("```"):
            continue
        cleaned = re.sub(r"^[-*>]\s+", "", s).strip()
        if len(cleaned) >= 15:
            lines.append(cleaned)
    return lines


def _build_deep_voice_summary(
    query: str,
    *,
    fetched_count: int,
    total_urls: int,
    dates: list[str],
    cache_hit: bool = False,
    facts: str = "",
    page_labels: list[str] | None = None,
) -> str:
    short_target = query[:60].strip()
    suffix = " (cache)" if cache_hit else ""
    facts_clean = " ".join((facts or "").split()).strip()

    if fetched_count == 0 and total_urls > 0:
        return (
            f"Encontrei {total_urls} links para {short_target}, mas não consegui ler "
            f"o corpo das páginas. Deixei as URLs coletadas no painel."
        )
    if fetched_count == 0:
        if facts_clean:
            prefix = f"Sobre {short_target}{suffix}: "
            avail = max(80, 345 - len(prefix))
            body = _truncate_clean(facts_clean, avail)
            return f"{prefix}{body}"
        return f"Não encontrei páginas públicas com fatos legíveis para {short_target}{suffix}."

    page_word = "página pública" if fetched_count == 1 else "páginas públicas"
    if facts_clean:
        prefix = f"Li {fetched_count} {page_word}{suffix}: "
        avail = max(80, 345 - len(prefix))
        body = _truncate_clean(facts_clean, avail)
        return f"{prefix}{body}"

    labels = [lbl.strip() for lbl in (page_labels or []) if lbl and lbl.strip()]
    if labels:
        opened = ", ".join(labels[:2])
        return (
            f"Li {fetched_count} {page_word}{suffix} ({opened}), "
            f"mas o nome ou a data procurados não estavam no texto."
        )
    return (
        f"Li {fetched_count} {page_word}{suffix} para {short_target}, "
        f"mas o nome ou a data procurados não estavam no texto."
    )


def _synthesize_deep_report(
    query: str,
    fetched: list[_DeepPage],
    failed: list[tuple[str, str]],
    collected_rows: dict[str, dict[str, str]],
    *,
    grounded: str = "",
    blocked_count: int = 0,
) -> tuple[str, list[str]]:
    lines = [f"### Pesquisa profunda: {query}", ""]

    all_dates: list[str] = []
    date_entries: list[str] = []
    seen_dates: set[str] = set()

    if not fetched:
        lines.append(
            f"Não consegui ler o corpo das páginas coletadas para \"{query}\". "
            "As URLs encontradas estão listadas abaixo."
        )
        lines.append("")
        lines.append("## Concordâncias")
        lines.append("- Não foi possível comparar concordâncias porque nenhuma página pôde ser lida.")
        lines.append("")
        lines.append("## Divergências")
        lines.append("- Não foi possível identificar divergências porque nenhuma página pôde ser lida.")
        lines.append("")
        lines.append("## Datas encontradas")
        for url, row in collected_rows.items():
            row_dates = _extract_dates(
                f"{row.get('title') or ''} {row.get('snippet') or row.get('body') or ''} {row.get('date') or ''}"
            )
            for d in row_dates:
                if d.lower() not in seen_dates:
                    seen_dates.add(d.lower())
                    all_dates.append(d)
                    date_entries.append(f"- {d} ({url})")
        if date_entries:
            lines.extend(date_entries)
        else:
            lines.append("- Nenhuma data identificada sem a leitura das páginas.")
        lines.append("")
        lines.append("## Fontes (URLs)")
        for idx, (url, reason) in enumerate(failed, start=1):
            row = collected_rows.get(url, {})
            title = str(row.get("title") or "").strip()
            snippet = str(row.get("snippet") or row.get("body") or "").strip()
            label = f"**{title}** — " if title else ""
            lines.append(f"{idx}. {label}{url} *(falha ao ler o corpo: {reason[:120]})*")
            if snippet:
                lines.append(f"   {snippet[:200]}")
        if not failed and blocked_count > 0:
            lines.append(
                f"- Nenhuma URL pública válida disponível ({blocked_count} URL(s) privada(s)/bloqueada(s) por SSRF ignoradas)."
            )
        if grounded.strip():
            lines.append("")
            lines.append("## Contexto adicional")
            lines.append(grounded.strip()[:1200])
        return "\n".join(lines).strip(), all_dates

    # At least 1 page was fetched
    lines.append("## Páginas lidas")
    for idx, page in enumerate(fetched, start=1):
        content_lines = _extract_content_lines(_relevant_excerpt(page.markdown, query, max_chars=1200))
        excerpt = " ".join(content_lines[:3])[:360].strip()
        if not excerpt:
            excerpt = page.snippet[:240].strip() or "(sem trecho extraível)"
        lines.append(f"{idx}. **{page.title}** — {page.url}")
        lines.append(f"   {excerpt}")
    lines.append("")

    # Concordâncias
    lines.append("## Concordâncias")
    if len(fetched) >= 2:
        page_kw = [_extract_keywords(p.markdown) for p in fetched]
        kw_counts: dict[str, int] = {}
        for kws in page_kw:
            for w in kws:
                kw_counts[w] = kw_counts.get(w, 0) + 1
        shared_terms = sorted(
            [w for w, c in kw_counts.items() if c >= 2],
            key=lambda w: (-kw_counts[w], -len(w), w),
        )
        if shared_terms:
            lines.append(
                f"- Pontos em comum entre as {len(fetched)} fontes lidas: "
                + ", ".join(shared_terms[:10])
                + "."
            )
            top_shared = set(shared_terms[:12])
            for idx, page in enumerate(fetched, start=1):
                best_line = ""
                for cl in _extract_content_lines(page.markdown):
                    if _extract_keywords(cl) & top_shared:
                        best_line = cl[:220]
                        break
                if best_line:
                    lines.append(f"- Fonte {idx} ({page.title}): {best_line}")
        else:
            lines.append(
                f"- As {len(fetched)} páginas abordam \"{query}\", mas com recortes distintos sem sobreposição lexical direta."
            )
    else:
        only = fetched[0]
        first_lines = _extract_content_lines(only.markdown)
        summary_line = first_lines[0][:220] if first_lines else (only.snippet[:200] or only.title)
        lines.append(
            f"- Apenas 1 página pública foi lida ({only.title}); confirmação cruzada indisponível. Destaque: {summary_line}"
        )
    lines.append("")

    # Divergências
    lines.append("## Divergências")
    if len(fetched) >= 2:
        page_kw = [_extract_keywords(p.markdown) for p in fetched]
        page_nums = [_extract_numbers(p.markdown) for p in fetched]
        divergences_added = 0
        for idx, page in enumerate(fetched):
            other_kw: set[str] = set()
            other_nums: set[str] = set()
            for j in range(len(fetched)):
                if j != idx:
                    other_kw |= page_kw[j]
                    other_nums.update(page_nums[j])
            unique_nums = [n for n in page_nums[idx] if n not in other_nums][:5]
            unique_terms = sorted(page_kw[idx] - other_kw, key=lambda w: (-len(w), w))[:6]
            details: list[str] = []
            if unique_nums:
                details.append(f"valores/dados exclusivos: {', '.join(unique_nums)}")
            if unique_terms:
                details.append(f"enfoque específico em: {', '.join(unique_terms[:5])}")
            if details:
                lines.append(f"- Fonte {idx + 1} ({page.title}): {'; '.join(details)}.")
                divergences_added += 1
        if divergences_added == 0:
            lines.append("- Não foram identificadas divergências explícitas entre as páginas lidas.")
    else:
        msg = "- Apenas 1 página pôde ser lida; não foi possível verificar divergências entre múltiplas fontes."
        if failed:
            msg += f" ({len(failed)} URL(s) falharam ao abrir.)"
        lines.append(msg)
    lines.append("")

    # Datas encontradas
    lines.append("## Datas encontradas")
    for idx, page in enumerate(fetched, start=1):
        for d in page.dates:
            key = d.lower()
            if key not in seen_dates:
                seen_dates.add(key)
                all_dates.append(d)
                date_entries.append(f"- {d} — Fonte {idx} ({page.title})")
    if date_entries:
        lines.extend(date_entries)
    else:
        lines.append("- Nenhuma data explícita identificada nas páginas lidas.")
    lines.append("")

    # Fontes (URLs)
    lines.append("## Fontes (URLs)")
    src_idx = 0
    for page in fetched:
        src_idx += 1
        lines.append(f"{src_idx}. **{page.title}** — {page.url} *(lida)*")
    for url, reason in failed:
        src_idx += 1
        row = collected_rows.get(url, {})
        title = str(row.get("title") or "").strip()
        label = f"**{title}** — " if title else ""
        lines.append(f"{src_idx}. {label}{url} *(falha ao ler o corpo: {reason[:100]})*")

    if grounded.strip():
        lines.append("")
        lines.append("## Contexto adicional")
        lines.append(grounded.strip()[:1200])

    return "\n".join(lines).strip(), all_dates


@dataclass
class _WebRun:
    spec: JobSpec
    handle: JobHandle
    mode: str
    task: asyncio.Task[JobResult]
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    started_monotonic: float = field(default_factory=time.monotonic)
    phase: str = "starting"
    last_message: str = ""
    progress_pct: float = 0.0


class WebResearchAdapter(BaseAdapter):
    """Non-blocking web research adapter with SSRF guard, locked cache, and 429 breaker."""

    name = "web_research"

    def __init__(
        self,
        *,
        search_backend: SearchBackend | None = None,
        grounding_backend: GroundingBackend | None = None,
        http_fetcher: HttpFetcher | None = None,
        cache: WebResearchCache | None = None,
        quota_breaker: GeminiQuotaBreaker | None = None,
        use_google_grounding: bool = True,
        dns_resolver: DnsResolver | None = None,
        grounding_model: str | None = None,
        reader_backend: ReaderBackend | None = None,
    ) -> None:
        self.reader_backend = reader_backend
        self.quota_breaker = quota_breaker or GeminiQuotaBreaker()
        self.search_backend: SearchBackend = search_backend or DdgSearchBackend()
        grounding_kwargs: dict[str, Any] = {"quota_breaker": self.quota_breaker}
        if grounding_model:
            grounding_kwargs["model"] = grounding_model
        self.grounding_backend: GroundingBackend | None = (
            grounding_backend
            if grounding_backend is not None
            else GeminiGroundingBackend(**grounding_kwargs)
        )
        self.dns_resolver = dns_resolver
        self.http_fetcher: HttpFetcher = http_fetcher or SafeHttpFetcher(
            dns_resolver=dns_resolver
        )
        if cache is not None:
            self.cache: WebResearchCache | None = cache
        else:
            default_dir = (
                Path(__file__).resolve().parents[2]
                / "memory"
                / "web_research_cache"
            )
            self.cache = WebResearchCache(default_dir)
        self.use_google_grounding = use_google_grounding
        self._runs: dict[str, _WebRun] = {}

    async def healthcheck(self) -> HealthStatus:
        if self.quota_breaker.is_open():
            return HealthStatus(
                status="degraded",
                latency_ms=0.0,
                reason="gemini_quota_cooldown",
                details={
                    "quota_breaker_open": True,
                    "remaining_s": round(self.quota_breaker.remaining_s(), 2),
                    "grounding_available": False,
                },
            )
        return HealthStatus(
            status="healthy",
            latency_ms=0.0,
            reason="ready",
            details={
                "quota_breaker_open": False,
                "grounding_available": self.use_google_grounding,
            },
        )

    @staticmethod
    def _resolve_mode(spec: JobSpec) -> str:
        meta = spec.metadata or {}
        raw_mode = str(meta.get("mode") or "").strip().lower()
        if not raw_mode:
            intent_lower = (spec.intent or "").strip().lower()
            if intent_lower in WEB_RESEARCH_MODES:
                raw_mode = intent_lower
        if not raw_mode and meta.get("items"):
            return "compare"
        if raw_mode in WEB_RESEARCH_MODES:
            return raw_mode
        return "search"

    @staticmethod
    def _resolve_depth(spec: JobSpec, mode: str) -> str | None:
        if mode != "search":
            return None
        raw_depth = str((spec.metadata or {}).get("depth") or "quick").strip().lower()
        return "deep" if raw_depth == "deep" else "quick"

    async def _fetch_single_page_markdown(
        self,
        validated_url: str,
        cancel_event: asyncio.Event,
        *,
        max_chars: int = _MAX_FETCH_TEXT_CHARS,
    ) -> str:
        content_type, body = await self._run_cancellable(
            cancel_event,
            self.http_fetcher.fetch,
            validated_url,
        )
        parsed = urlparse(validated_url)
        base_url = f"{parsed.scheme}://{parsed.netloc}"
        ctype_lower = (content_type or "").lower()
        body_str = str(body or "")
        if "html" in ctype_lower or body_str.lstrip().startswith("<"):
            return html_to_markdown(
                body_str,
                base_url=base_url,
                max_chars=max_chars,
            )
        stripped = body_str.strip()
        if len(stripped) > max_chars:
            return stripped[:max_chars].rstrip() + "\n\n…(truncated)"
        return stripped or "(page had no readable text)"

    async def _read_answer(
        self,
        query: str,
        sources: list[tuple[str, str]],
        cancel_event: asyncio.Event,
    ) -> str:
        """Ask the reader model to answer from page text; "" on any failure."""
        if self.reader_backend is None or not any(text.strip() for _label, text in sources):
            return ""
        try:
            answer = await self._run_cancellable(
                cancel_event,
                self.reader_backend.read,
                query,
                sources,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            return ""
        clean = " ".join(str(answer or "").replace("<<<", "").replace(">>>", "").split())
        clean = clean.replace("**", "").strip()
        return _truncate_clean(clean, _READER_ANSWER_MAX_CHARS) if clean else ""

    def _can_use_grounding(self) -> bool:
        return (
            self.use_google_grounding
            and self.grounding_backend is not None
            and not self.quota_breaker.is_open()
        )

    async def _run_cancellable(
        self,
        cancel_event: asyncio.Event,
        fn: Any,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if cancel_event.is_set():
            raise asyncio.CancelledError()

        if inspect.iscoroutinefunction(fn):
            work_task: asyncio.Task[Any] = asyncio.create_task(fn(*args, **kwargs))
        else:
            work_task = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))

        cancel_wait = asyncio.create_task(cancel_event.wait())
        try:
            done_tasks, pending = await asyncio.wait(
                {work_task, cancel_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_wait in done_tasks and cancel_event.is_set():
                work_task.cancel()
                raise asyncio.CancelledError()
            return await work_task
        finally:
            cancel_wait.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await cancel_wait

    async def _try_grounding(
        self,
        prompt: str,
        cancel_event: asyncio.Event,
        *,
        timeout_s: float = 12.0,
    ) -> str:
        if not self._can_use_grounding() or self.grounding_backend is None:
            return ""
        try:
            text = await self._run_cancellable(
                cancel_event,
                self.grounding_backend.ground,
                prompt,
                timeout_s=timeout_s,
            )
            return str(text or "").strip()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.quota_breaker.record_error(exc)
            return ""

    async def _try_ddg_search(
        self,
        query: str,
        cancel_event: asyncio.Event,
        *,
        max_results: int = 5,
    ) -> list[dict[str, str]]:
        try:
            rows = await self._run_cancellable(
                cancel_event,
                self.search_backend.search,
                query,
                max_results=max_results,
            )
            return list(rows or [])
        except asyncio.CancelledError:
            raise
        except Exception:
            return []

    async def _try_ddg_news(
        self,
        query: str,
        cancel_event: asyncio.Event,
        *,
        max_results: int = 8,
    ) -> list[dict[str, str]]:
        try:
            rows = await self._run_cancellable(
                cancel_event,
                self.search_backend.news,
                query,
                max_results=max_results,
            )
            return list(rows or [])
        except asyncio.CancelledError:
            raise
        except Exception:
            return []

    async def _mode_search_quick(
        self, query: str, cancel_event: asyncio.Event
    ) -> _QuickSearchResult:
        rows = await self._try_ddg_search(
            _search_query_with_year(query), cancel_event, max_results=5
        )
        selected_rows = _select_quick_rows(rows)
        has_url = any(_extract_row_url(r) for r in rows)
        text = _format_quick_results(query, rows)
        has_real_fact = _rows_have_real_fact(rows, query)
        use_reader = self.reader_backend is not None
        snippet_source = _rows_as_reader_source(rows)

        if not _is_thin(text) and has_url and has_real_fact and not use_reader:
            return _QuickSearchResult(
                text=text,
                backend_used="ddg",
                rows=selected_rows,
            )

        if rows and has_url and (not has_real_fact or use_reader):
            validated_url = ""
            blocked_count = 0
            for row in _rank_rows_for_fetch(rows, query):
                raw_url = _extract_row_url(row)
                if not raw_url:
                    continue
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                try:
                    validated_url = await self._run_cancellable(
                        cancel_event,
                        validate_public_url,
                        raw_url,
                        dns_resolver=self.dns_resolver,
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except (SSRFBlockedError, Exception):
                    blocked_count += 1
                    continue

            if validated_url:
                try:
                    page_md = await self._fetch_single_page_markdown(
                        validated_url,
                        cancel_event,
                        max_chars=_QUICK_SCAN_PAGE_CHARS,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    answer = await self._read_answer(query, [snippet_source], cancel_event)
                    return _QuickSearchResult(
                        text=text,
                        backend_used="ddg+reader" if answer else "ddg",
                        rows=selected_rows,
                        fetched_facts=answer,
                        fetched_url=validated_url,
                        fetch_attempted=True,
                        fetch_failed=True,
                        blocked_count=blocked_count
                        + (1 if isinstance(exc, SSRFBlockedError) else 0),
                    )

                titles = {
                    str(r.get("title") or "").strip()
                    for r in rows
                    if str(r.get("title") or "").strip()
                }
                excerpt = _relevant_excerpt(page_md, query)
                facts = _extract_fact_sentences(
                    [excerpt],
                    query,
                    max_sentences=3,
                    max_chars=360,
                    titles=titles,
                ) or _extract_fact_sentences(
                    [page_md],
                    query,
                    max_sentences=3,
                    max_chars=360,
                    titles=titles,
                )
                answer = await self._read_answer(
                    query,
                    [
                        snippet_source,
                        (validated_url, _relevant_excerpt(page_md, query, max_chars=_READER_PAGE_CHARS)),
                    ],
                    cancel_event,
                )
                page_block = f"#### Trecho lido ({validated_url})\n\n{excerpt}"
                combined_text = f"{text}\n\n{page_block}".strip() if text else page_block
                return _QuickSearchResult(
                    text=combined_text,
                    backend_used="ddg+quick_fetch+reader" if answer else "ddg+quick_fetch",
                    rows=selected_rows,
                    fetched_facts=answer or facts,
                    fetched_url=validated_url,
                    fetch_attempted=True,
                    fetch_failed=False,
                    blocked_count=blocked_count,
                )

            if blocked_count > 0 or use_reader:
                answer = await self._read_answer(query, [snippet_source], cancel_event)
                return _QuickSearchResult(
                    text=text,
                    backend_used="ddg+reader" if answer else "ddg",
                    rows=selected_rows,
                    fetched_facts=answer,
                    blocked_count=blocked_count,
                )

        if self._can_use_grounding():
            grounded = await self._try_grounding(query, cancel_event)
            if not _is_thin(grounded):
                combined = _format_quick_results(query, rows, grounded=grounded)
                return _QuickSearchResult(
                    text=combined,
                    backend_used="gemini_grounding",
                    rows=selected_rows,
                )
            if len(grounded) > len(text):
                combined = _format_quick_results(query, rows, grounded=grounded)
                return _QuickSearchResult(
                    text=combined,
                    backend_used="gemini_grounding",
                    rows=selected_rows,
                )
        return _QuickSearchResult(
            text=text,
            backend_used="ddg",
            rows=selected_rows,
        )

    async def _mode_search(
        self, query: str, cancel_event: asyncio.Event
    ) -> tuple[str, str]:
        quick_res = await self._mode_search_quick(query, cancel_event)
        return quick_res.text, quick_res.backend_used

    async def _mode_deep_research(
        self,
        query: str,
        cancel_event: asyncio.Event,
        emit_progress: Any | None = None,
    ) -> _DeepResearchResult:
        rows = await self._try_ddg_search(
            _search_query_with_year(query), cancel_event, max_results=8
        )
        grounded = ""
        if self._can_use_grounding():
            deep_prompt = (
                f"Research summary and authoritative public URLs for: {query}. "
                "Include key dates, facts, and source URLs."
            )
            grounded = await self._try_grounding(
                deep_prompt, cancel_event, timeout_s=12.0
            )

        candidates: list[str] = []
        seen_keys: set[str] = set()
        row_by_key: dict[str, dict[str, str]] = {}

        for row in rows:
            raw_url = _extract_row_url(row)
            if not raw_url:
                continue
            key = _normalize_url_key(raw_url)
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(raw_url)
                row_by_key[key] = row

        for raw_url in _extract_urls_from_text(grounded):
            key = _normalize_url_key(raw_url)
            if key not in seen_keys:
                seen_keys.add(key)
                candidates.append(raw_url)

        selected_urls: list[str] = []
        selected_rows: dict[str, dict[str, str]] = {}
        blocked_count = 0

        for candidate in candidates:
            if len(selected_urls) >= _DEEP_MAX_PAGES:
                break
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            try:
                validated = await self._run_cancellable(
                    cancel_event,
                    validate_public_url,
                    candidate,
                    dns_resolver=self.dns_resolver,
                )
            except asyncio.CancelledError:
                raise
            except (SSRFBlockedError, Exception):
                blocked_count += 1
                continue
            selected_urls.append(validated)
            row = row_by_key.get(_normalize_url_key(candidate))
            if row is not None:
                selected_rows[validated] = row

        if not selected_urls and not rows and not grounded:
            return _DeepResearchResult(
                text="",
                voice_summary="",
                backend_used="deep_research",
                urls_collected=[],
                fetched_urls=[],
                failed_urls=[],
                blocked_count=blocked_count,
            )

        fetched: list[_DeepPage] = []
        failed: list[tuple[str, str]] = []

        for idx, url in enumerate(selected_urls, start=1):
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            if callable(emit_progress):
                emit_progress(
                    "deep_fetch",
                    f"Lendo página {idx}/{len(selected_urls)}: {url[:70]}",
                    35.0 + (idx * 15.0),
                )
            try:
                markdown = await self._fetch_single_page_markdown(
                    url,
                    cancel_event,
                    max_chars=_QUICK_SCAN_PAGE_CHARS,
                )
                markdown = _relevant_excerpt(markdown, query, max_chars=_DEEP_MAX_PAGE_CHARS)
            except asyncio.CancelledError:
                raise
            except SSRFBlockedError as exc:
                blocked_count += 1
                failed.append((url, f"bloqueada por SSRF: {exc}"))
                continue
            except Exception as exc:
                failed.append((url, str(exc)))
                continue

            row = selected_rows.get(url)
            title = _extract_page_title(url, markdown, row)
            snippet = str((row or {}).get("snippet") or (row or {}).get("body") or "").strip()
            row_date = _extract_row_date(row) if row else ""
            page_dates = _extract_dates(f"{row_date} {title} {markdown}")
            fetched.append(
                _DeepPage(
                    url=url,
                    title=title,
                    markdown=markdown,
                    snippet=snippet,
                    dates=page_dates,
                )
            )

        report, all_dates = _synthesize_deep_report(
            query,
            fetched,
            failed,
            selected_rows,
            grounded=grounded,
            blocked_count=blocked_count,
        )
        page_titles = {p.title for p in fetched if p.title}
        reader_sources = [(p.url, p.markdown) for p in fetched if p.markdown]
        if not reader_sources:
            reader_sources = [_rows_as_reader_source(list(selected_rows.values()) or rows)]
        if grounded:
            reader_sources.append(("contexto", grounded))
        deep_answer = await self._read_answer(query, reader_sources, cancel_event)
        deep_facts = deep_answer or _extract_fact_sentences(
            [p.markdown for p in fetched if p.markdown],
            query,
            max_sentences=3,
            max_chars=310,
            titles=page_titles,
        )
        if not deep_facts and grounded:
            deep_facts = _extract_fact_sentences(
                [grounded],
                query,
                max_sentences=3,
                max_chars=310,
                titles=page_titles,
            )
        voice_summary = _build_deep_voice_summary(
            query,
            fetched_count=len(fetched),
            total_urls=len(selected_urls),
            dates=all_dates,
            facts=deep_facts,
            page_labels=[p.title or urlparse(p.url).netloc for p in fetched],
        )
        backend_used = "deep_fetch" if fetched else "deep_fallback"
        return _DeepResearchResult(
            text=report,
            voice_summary=voice_summary,
            backend_used=backend_used,
            urls_collected=list(selected_urls),
            fetched_urls=[p.url for p in fetched],
            failed_urls=[u for u, _ in failed],
            blocked_count=blocked_count,
        )

    async def _mode_research(
        self, query: str, cancel_event: asyncio.Event
    ) -> tuple[str, str]:
        research_prompt = (
            f"Comprehensive, detailed explanation of: {query}. "
            "Include background context, key facts, current state, and important nuances. "
            "Cite sources when possible."
        )
        grounded = await self._try_grounding(research_prompt, cancel_event, timeout_s=12.0)
        if not _is_thin(grounded):
            return grounded, "gemini_grounding"
        rows = await self._try_ddg_search(query, cancel_event, max_results=8)
        ddg_text = _format_ddg(query, rows)
        if len(ddg_text) >= len(grounded):
            return ddg_text, "ddg"
        return grounded, "gemini_grounding"

    async def _mode_news(
        self, query: str, cancel_event: asyncio.Event
    ) -> tuple[str, str]:
        rows = await self._try_ddg_news(query, cancel_event, max_results=8)
        text = _format_news(query, rows)
        if not _is_thin(text):
            return text, "ddg_news"
        grounded = await self._try_grounding(
            f"latest news today: {query}", cancel_event, timeout_s=8.0
        )
        if not _is_thin(grounded):
            return grounded, "gemini_grounding"
        if len(grounded) > len(text):
            return grounded, "gemini_grounding"
        return text, "ddg_news"

    async def _mode_price(
        self, query: str, cancel_event: asyncio.Event
    ) -> tuple[str, str]:
        price_prompt = f"current price of {query} — how much does it cost today"
        grounded = await self._try_grounding(price_prompt, cancel_event, timeout_s=12.0)
        if not _is_thin(grounded):
            return grounded, "gemini_grounding"
        rows = await self._try_ddg_search(f"{query} price", cancel_event, max_results=5)
        ddg_text = _format_ddg(query, rows)
        if len(ddg_text) >= len(grounded):
            return ddg_text, "ddg"
        return grounded, "gemini_grounding"

    async def _mode_compare(
        self,
        items: list[str],
        aspect: str,
        prompt_query: str,
        cancel_event: asyncio.Event,
    ) -> tuple[str, str]:
        if items:
            compare_prompt = (
                f"Compare {', '.join(items)} in terms of {aspect}. "
                "Give specific facts and data."
            )
            grounded = await self._try_grounding(
                compare_prompt, cancel_event, timeout_s=12.0
            )
            if not _is_thin(grounded):
                return grounded, "gemini_grounding"

            per_item: dict[str, list[dict[str, str]]] = {}
            for item in items:
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                per_item[item] = await self._try_ddg_search(
                    f"{item} {aspect}", cancel_event, max_results=3
                )
            ddg_text = _format_compare(items, aspect, per_item)
            if len(ddg_text) >= len(grounded):
                return ddg_text, "ddg_compare"
            return grounded, "gemini_grounding"

        compare_prompt = (
            f"Compare in detail ({aspect}): {prompt_query}. "
            "Give specific facts and data."
        )
        grounded = await self._try_grounding(compare_prompt, cancel_event, timeout_s=12.0)
        if not _is_thin(grounded):
            return grounded, "gemini_grounding"
        rows = await self._try_ddg_search(prompt_query, cancel_event, max_results=6)
        ddg_text = _format_ddg(prompt_query, rows)
        if len(ddg_text) >= len(grounded):
            return ddg_text, "ddg_compare"
        return grounded, "gemini_grounding"

    async def _exhaust_search_backends(
        self,
        query: str,
        cancel_event: asyncio.Event,
    ) -> tuple[str, str]:
        best_text = ""
        best_backend = "ddg"

        variants: list[str] = []
        cleaned = clean_spoken_query(query)
        if query.strip():
            variants.append(query.strip())
        if cleaned and cleaned.lower() != query.strip().lower():
            variants.append(cleaned)

        for variant in variants:
            for runner in (self._mode_research, self._mode_search, self._mode_news):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                text, backend_name = await runner(variant, cancel_event)
                if not _is_thin(text):
                    return text, backend_name
                if len(text.strip()) > len(best_text.strip()):
                    best_text = text
                    best_backend = backend_name

        return best_text, best_backend

    async def start(self, spec: JobSpec, emit: EventEmitter) -> JobHandle:
        mode = self._resolve_mode(spec)
        depth = self._resolve_depth(spec, mode)
        backend_mode = "deep" if (mode == "search" and depth == "deep") else mode
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend=f"web_research:{backend_mode}",
            external_ref=f"web:{backend_mode}:{spec.job_id}",
            state=JobState.RUNNING,
        )
        cancel_event = asyncio.Event()

        async def _execute() -> JobResult:
            run = self._runs[spec.job_id]
            meta = spec.metadata or {}

            def _emit_progress(phase: str, message: str, pct: float) -> None:
                run.phase = phase
                run.last_message = message
                run.progress_pct = pct
                emit(
                    "job_progress",
                    {"phase": phase, "message": message, "progress_pct": pct},
                )

            try:
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                if mode == "fetch_page":
                    url = str(meta.get("url") or spec.prompt or "").strip()
                    if not url:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                "Informe uma URL http(s) absoluta para fetch_page.",
                                error_code="INVALID_URL",
                                recoverable=True,
                                meta={"mode": mode},
                            ),
                            metrics={"mode": mode},
                        )

                    _emit_progress("validate_url", f"Validando URL: {url[:80]}", 15.0)
                    try:
                        validated_url = await self._run_cancellable(
                            cancel_event,
                            validate_public_url,
                            url,
                            dns_resolver=self.dns_resolver,
                        )
                    except SSRFBlockedError as exc:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                f"Acesso bloqueado por segurança (SSRF): {exc}",
                                error_code="SSRF_BLOCKED",
                                recoverable=False,
                                meta={"mode": mode, "url": url},
                            ),
                            metrics={"mode": mode, "ssrf_blocked": True},
                        )

                    cache_query = validated_url
                    cache_key = WebResearchCache.cache_key(mode, cache_query)
                    if self.cache is not None:
                        cached = await self._run_cancellable(
                            cancel_event, self.cache.get, mode, cache_query
                        )
                        if cached:
                            _emit_progress("cache_hit", "Resultado encontrado no cache.", 100.0)
                            artifact = Artifact(
                                kind="research",
                                label=f"{mode.upper()} — {validated_url[:40]}",
                                uri=validated_url,
                                metadata={"mode": mode, "cache_hit": True},
                            )
                            return JobResult(
                                job_id=spec.job_id,
                                state=JobState.DONE,
                                outcome=Outcome.done(
                                    voice_summary=_build_voice_summary(
                                        mode, validated_url, cache_hit=True
                                    ),
                                    untrusted_payload=wrap_untrusted("web", cached),
                                    meta={
                                        "mode": mode,
                                        "url": validated_url,
                                        "cache_hit": True,
                                    },
                                ),
                                artifacts=[artifact],
                                metrics={
                                    "mode": mode,
                                    "cache_hit": True,
                                    "backend_used": "cache",
                                },
                            )

                    _emit_progress("fetch_page", f"Baixando página: {validated_url[:80]}", 50.0)
                    try:
                        markdown = await self._fetch_single_page_markdown(
                            validated_url,
                            cancel_event,
                            max_chars=_MAX_FETCH_TEXT_CHARS,
                        )
                    except SSRFBlockedError as exc:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                f"Redirect/host bloqueado por segurança (SSRF): {exc}",
                                error_code="SSRF_BLOCKED",
                                recoverable=False,
                                meta={"mode": mode, "url": validated_url},
                            ),
                            metrics={"mode": mode, "ssrf_blocked": True},
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                f"Falha ao baixar página: {exc}",
                                error_code="FETCH_FAILED",
                                recoverable=True,
                                meta={"mode": mode, "url": validated_url},
                            ),
                            metrics={"mode": mode},
                        )

                    if self.cache is not None and markdown.strip():
                        await self._run_cancellable(
                            cancel_event, self.cache.put, mode, cache_query, markdown
                        )

                    artifact = Artifact(
                        kind="research",
                        label=f"{mode.upper()} — {validated_url[:40]}",
                        uri=validated_url,
                        metadata={"mode": mode, "cache_hit": False},
                    )
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.DONE,
                        outcome=Outcome.done(
                            voice_summary=_build_voice_summary(mode, validated_url),
                            untrusted_payload=wrap_untrusted("web", markdown),
                            meta={
                                "mode": mode,
                                "url": validated_url,
                                "cache_hit": False,
                            },
                        ),
                        artifacts=[artifact],
                        metrics={
                            "mode": mode,
                            "cache_hit": False,
                            "backend_used": "http_fetcher",
                        },
                    )

                # Search / research / news / price / compare modes
                depth = self._resolve_depth(spec, mode)
                raw_items = meta.get("items")
                items: list[str] = (
                    [str(x).strip() for x in raw_items if str(x).strip()]
                    if isinstance(raw_items, (list, tuple))
                    else []
                )
                aspect = str(meta.get("aspect") or "general").strip() or "general"
                query = str(meta.get("query") or spec.prompt or "").strip()

                if mode == "news" and not query:
                    query = "world news today"

                if mode == "compare":
                    if items:
                        target = f"{' vs '.join(items)} ({aspect})"
                        cache_query = f"{'|'.join(items)}|{aspect}"
                    elif query:
                        target = query
                        cache_query = f"{query}|{aspect}"
                    else:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                "Informe itens ou uma consulta para comparar.",
                                error_code="EMPTY_QUERY",
                                recoverable=True,
                                meta={"mode": mode},
                            ),
                            metrics={"mode": mode},
                        )
                else:
                    if not query:
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.FAILED,
                            outcome=Outcome.failed(
                                "Informe um termo de pesquisa.",
                                error_code="EMPTY_QUERY",
                                recoverable=True,
                                meta={"mode": mode},
                            ),
                            metrics={"mode": mode},
                        )
                    target = query
                    cache_query = query

                cache_mode = "deep" if (mode == "search" and depth == "deep") else mode
                cache_key = WebResearchCache.cache_key(cache_mode, cache_query)
                if self.cache is not None:
                    cached = await self._run_cancellable(
                        cancel_event, self.cache.get, cache_mode, cache_query
                    )
                    if cached:
                        _emit_progress("cache_hit", f"Cache hit ({cache_mode}).", 100.0)
                        if mode == "search" and depth == "quick":
                            cached_voice = _build_quick_voice_summary(
                                target, cached, cache_hit=True
                            )
                        elif mode == "search" and depth == "deep":
                            cached_voice = _build_deep_voice_summary(
                                target,
                                fetched_count=1,
                                total_urls=1,
                                dates=_extract_dates(cached),
                                cache_hit=True,
                                facts=_extract_fact_sentences(
                                    [cached],
                                    target,
                                    max_sentences=3,
                                    max_chars=300,
                                ),
                            )
                        else:
                            cached_voice = _build_voice_summary(
                                mode, target, cache_hit=True
                            )
                        artifact_meta: dict[str, Any] = {
                            "mode": mode,
                            "query": target,
                            "cache_hit": True,
                        }
                        outcome_meta: dict[str, Any] = {
                            "mode": mode,
                            "query": target,
                            "cache_hit": True,
                        }
                        result_metrics: dict[str, Any] = {
                            "mode": mode,
                            "cache_hit": True,
                            "backend_used": "cache",
                        }
                        if depth is not None:
                            artifact_meta["depth"] = depth
                            outcome_meta["depth"] = depth
                            result_metrics["depth"] = depth
                        artifact = Artifact(
                            kind="research",
                            label=f"{cache_mode.upper()} — {target[:40]}",
                            uri=f"search://{cache_mode}/{cache_key}",
                            metadata=artifact_meta,
                        )
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.DONE,
                            outcome=Outcome.done(
                                voice_summary=cached_voice,
                                untrusted_payload=wrap_untrusted("web", cached),
                                meta=outcome_meta,
                            ),
                            artifacts=[artifact],
                            metrics=result_metrics,
                        )

                _emit_progress(
                    cache_mode,
                    f"Consultando fontes ({cache_mode}): {target[:80]}",
                    30.0,
                )
                quick_res: _QuickSearchResult | None = None
                quick_rows: list[dict[str, str]] = []
                exhaust_answer = ""
                deep_res: _DeepResearchResult | None = None
                if mode == "search" and depth == "deep":
                    deep_res = await self._mode_deep_research(
                        query, cancel_event, emit_progress=_emit_progress
                    )
                    text = deep_res.text
                    backend_used = deep_res.backend_used
                elif mode == "search":
                    quick_res = await self._mode_search_quick(query, cancel_event)
                    text = quick_res.text
                    backend_used = quick_res.backend_used
                    quick_rows = quick_res.rows
                elif mode == "research":
                    text, backend_used = await self._mode_research(query, cancel_event)
                elif mode == "news":
                    text, backend_used = await self._mode_news(query, cancel_event)
                elif mode == "price":
                    text, backend_used = await self._mode_price(query, cancel_event)
                elif mode == "compare":
                    text, backend_used = await self._mode_compare(
                        items, aspect, query, cancel_event
                    )
                else:
                    quick_res = await self._mode_search_quick(query, cancel_event)
                    text = quick_res.text
                    backend_used = quick_res.backend_used
                    quick_rows = quick_res.rows

                skip_exhaust = (
                    (
                        deep_res is not None
                        and (bool(deep_res.urls_collected) or deep_res.blocked_count > 0)
                    )
                    or (
                        quick_res is not None
                        and (quick_res.fetch_attempted or quick_res.blocked_count > 0)
                        and bool(text.strip())
                    )
                )
                if not skip_exhaust and _is_thin(text):
                    _emit_progress(
                        "exhausting",
                        f"Ampliando busca com termo limpo: {target[:80]}",
                        65.0,
                    )
                    exhaust_query = query or " ".join(items)
                    exhausted_text, exhausted_backend = await self._exhaust_search_backends(
                        exhaust_query, cancel_event
                    )
                    if len(exhausted_text.strip()) > len(text.strip()):
                        text = exhausted_text
                        backend_used = exhausted_backend
                        exhaust_answer = await self._read_answer(
                            target, [("resultados da busca", text)], cancel_event
                        )

                if not skip_exhaust and _is_thin(text):
                    return JobResult(
                        job_id=spec.job_id,
                        state=JobState.DONE,
                        outcome=Outcome.ask(
                            f"Não encontrei resultados úteis para '{target}'. Eu ouvi o termo certo?",
                            meta={"query": target, "mode": mode, "exhausted": True},
                        ),
                        metrics={
                            "mode": mode,
                            "exhausted": True,
                            "backend_used": backend_used,
                        },
                    )

                should_cache = (
                    self.cache is not None
                    and bool(text.strip())
                    and (deep_res is None or bool(deep_res.fetched_urls))
                    and (quick_res is None or not quick_res.fetch_failed)
                )
                if should_cache and self.cache is not None:
                    await self._run_cancellable(
                        cancel_event, self.cache.put, cache_mode, cache_query, text
                    )

                if deep_res is not None and deep_res.voice_summary.strip():
                    voice_summary = deep_res.voice_summary
                elif mode == "search":
                    voice_summary = _build_quick_voice_summary(
                        target,
                        text,
                        rows=quick_rows,
                        fetched_facts=exhaust_answer
                        or (quick_res.fetched_facts if quick_res is not None else ""),
                        fetch_failed=quick_res.fetch_failed if quick_res is not None else False,
                    )
                else:
                    voice_summary = _build_voice_summary(mode, target)

                if not (voice_summary or "").strip():
                    voice_summary = _build_voice_summary(mode, target)

                artifact_meta_out: dict[str, Any] = {
                    "mode": mode,
                    "query": target,
                    "cache_hit": False,
                }
                outcome_meta_out: dict[str, Any] = {
                    "mode": mode,
                    "query": target,
                    "cache_hit": False,
                    "backend_used": backend_used,
                }
                metrics_out: dict[str, Any] = {
                    "mode": mode,
                    "cache_hit": False,
                    "backend_used": backend_used,
                }
                if depth is not None:
                    artifact_meta_out["depth"] = depth
                    outcome_meta_out["depth"] = depth
                    metrics_out["depth"] = depth
                if quick_res is not None:
                    if quick_res.fetch_attempted:
                        metrics_out["quick_fetch_attempted"] = True
                        metrics_out["quick_fetch_failed"] = quick_res.fetch_failed
                        if quick_res.fetched_url:
                            outcome_meta_out["quick_fetched_url"] = quick_res.fetched_url
                    if quick_res.blocked_count > 0:
                        metrics_out["blocked_count"] = quick_res.blocked_count
                if deep_res is not None:
                    outcome_meta_out["fetched_urls"] = list(deep_res.fetched_urls)
                    outcome_meta_out["failed_urls"] = list(deep_res.failed_urls)
                    outcome_meta_out["urls_collected"] = list(deep_res.urls_collected)
                    metrics_out["fetched_count"] = len(deep_res.fetched_urls)
                    metrics_out["failed_count"] = len(deep_res.failed_urls)
                    metrics_out["blocked_count"] = deep_res.blocked_count

                artifact = Artifact(
                    kind="research",
                    label=f"{cache_mode.upper()} — {target[:40]}",
                    uri=f"search://{cache_mode}/{cache_key}",
                    metadata=artifact_meta_out,
                )
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=Outcome.done(
                        voice_summary=voice_summary,
                        untrusted_payload=wrap_untrusted("web", text),
                        meta=outcome_meta_out,
                    ),
                    artifacts=[artifact],
                    metrics=metrics_out,
                )

            except asyncio.CancelledError:
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.CANCELLED,
                    outcome=Outcome.failed(
                        "Pesquisa web cancelada.",
                        error_code="JOB_CANCELLED",
                        recoverable=True,
                        meta={"mode": mode},
                    ),
                    metrics={"mode": mode, "cancelled": True},
                )

        task = asyncio.create_task(_execute(), name=f"web_research:{spec.job_id}")
        self._runs[spec.job_id] = _WebRun(
            spec=spec,
            handle=handle,
            mode=mode,
            task=task,
            cancel_event=cancel_event,
        )
        return handle

    async def status(self, handle: JobHandle) -> JobSnapshot:
        run = self._runs[handle.job_id]
        if run.task.cancelled():
            state = JobState.CANCELLED
        elif run.task.done():
            res = run.task.result()
            state = res.state
        else:
            state = JobState.RUNNING
        return JobSnapshot(
            job_id=handle.job_id,
            team=run.spec.team,
            adapter_name=self.name,
            backend=handle.backend,
            state=state,
            phase=run.phase,
            elapsed_s=round(time.monotonic() - run.started_monotonic, 4),
            progress_pct=run.progress_pct,
            last_message=run.last_message,
            workspace_id=run.spec.workspace_id,
        )

    async def cancel(self, handle: JobHandle, reason: str = "user") -> CancelAck:
        run = self._runs.get(handle.job_id)
        if run is None:
            return CancelAck(job_id=handle.job_id, accepted=False, reason=reason)
        run.cancel_event.set()
        forced = False
        if not run.task.done():
            grace = run.spec.cancel_grace_s if run.spec.cancel_grace_s is not None else 0.5
            wait_budget = max(0.05, min(float(grace), 0.5))
            try:
                await asyncio.wait_for(asyncio.shield(run.task), timeout=wait_budget)
            except asyncio.TimeoutError:
                if not run.task.done():
                    run.task.cancel()
                    forced = True
            except (asyncio.CancelledError, Exception):
                pass
        return CancelAck(
            job_id=handle.job_id,
            accepted=True,
            forced=forced,
            reason=reason,
            message="Cancelamento solicitado ao WebResearchAdapter.",
        )

    async def result(self, handle: JobHandle) -> JobResult:
        run = self._runs[handle.job_id]
        try:
            return await run.task
        except asyncio.CancelledError:
            run.cancel_event.set()
            if not run.task.done():
                run.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await run.task
            return JobResult(
                job_id=handle.job_id,
                state=JobState.CANCELLED,
                outcome=Outcome.failed(
                    "Pesquisa web cancelada.",
                    error_code="JOB_CANCELLED",
                    recoverable=True,
                    meta={"mode": run.mode},
                ),
                metrics={"mode": run.mode, "cancelled": True},
            )
