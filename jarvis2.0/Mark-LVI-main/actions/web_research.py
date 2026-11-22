"""JARVIS tool: fast textual web research without opening a browser GUI.

Modes:
  search     — DuckDuckGo first (3–5 sources); Gemini only if results are thin
  research   — Gemini grounding with citations; DDG fallback
  fetch_page — known URL → clean markdown (HTTP only, no GUI browser)
  news       — headlines; DDG first
  price      — current cost; Gemini with DDG fallback

Short local cache keyed by mode+query hash, TTL in minutes, so voice does not
repeat the same round-trip.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from actions._progress import progress
from core import outcome

_ACTION = "web_research"
_CACHE_TTL_SEC = 8 * 60
_CACHE_DIR = Path(__file__).resolve().parent.parent / "memory" / "web_research_cache"
_cache_lock = threading.Lock()

# Reuse the battle-tested backends from web_search (quota breaker, DDG, Gemini).
from actions.web_search import (  # noqa: E402
    _ddg_news,
    _ddg_search,
    _format_ddg,
    _format_news,
    _gemini_search,
    _log_gemini_failure,
    _run_bounded,
)


def _cache_key(mode: str, query: str) -> str:
    raw = f"{mode.strip().lower()}|{query.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _cache_get(mode: str, query: str) -> str | None:
    path = _CACHE_DIR / f"{_cache_key(mode, query)}.json"
    try:
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(data.get("ts", 0)) > _CACHE_TTL_SEC:
            return None
        text = data.get("text")
        return text if isinstance(text, str) and text.strip() else None
    except Exception:
        return None


def _cache_put(mode: str, query: str, text: str) -> None:
    if not text or not text.strip():
        return
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = _CACHE_DIR / f"{_cache_key(mode, query)}.json"
        with _cache_lock:
            path.write_text(
                json.dumps({"ts": time.time(), "mode": mode, "query": query, "text": text},
                           ensure_ascii=False),
                encoding="utf-8",
            )
    except Exception as e:
        print(f"[WebResearch] cache write skipped: {e}")


def _thin(text: str | None, min_len: int = 60) -> bool:
    if not text:
        return True
    if text.startswith("No results") or text.startswith("No news"):
        return True
    return len(text.strip()) < min_len


def _clean_spoken_query(query: str) -> str:
    """Drop filler words that voice often prepends; keep the topic core."""
    q = " ".join((query or "").split())
    q = re.sub(
        r"(?i)^(pesquisa|pesquisar|busca|buscar|procura|procurar|sobre|"
        r"me\s+fala|me\s+fale|o\s+que\s+[eé]|quem\s+[eé]|aquele|aquela|"
        r"l[aá]\s+sobre|pra\s+mim|para\s+mim)\s+",
        "",
        q,
    )
    q = re.sub(r"(?i)\s+(pra\s+mim|para\s+mim|por\s+favor)\s*$", "", q)
    return " ".join(q.split()).strip() or (query or "").strip()


def _exhaust_web(query: str, player=None) -> str:
    """Run search + research + news backends before giving up."""
    best = ""
    variants = [query]
    cleaned = _clean_spoken_query(query)
    if cleaned.lower() != query.strip().lower():
        variants.append(cleaned)

    for q in variants:
        progress(player, f"esgotando fontes: {q[:80]}")
        for fn in (
            lambda qq=q: _research(qq, player=player),
            lambda qq=q: _search(qq, player=player),
            lambda qq=q: _news(qq),
        ):
            try:
                text = fn()
            except Exception as exc:
                print(f"[WebResearch] exhaust step failed: {exc}")
                continue
            if not _thin(text, min_len=80):
                return text
            if text and len(text.strip()) > len(best.strip()):
                best = text
    return best


def _search(query: str, player=None) -> str:
    """DDG first; Gemini only when the listing is empty or too thin."""
    progress(player, f"consultando fontes: {query[:80]}")
    results = _ddg_search(query, max_results=5)
    text = _format_ddg(query, results)
    if not _thin(text):
        return text
    progress(player, "ampliando a busca")
    try:
        return _gemini_search(query)
    except Exception as e:
        _log_gemini_failure("Gemini search (after thin DDG)", e)
        return text


def _research(query: str, player=None) -> str:
    research_query = (
        f"Comprehensive, detailed explanation of: {query}. "
        "Include background context, key facts, current state, and important nuances. "
        "Cite sources when possible."
    )
    progress(player, f"pesquisando a fundo: {query[:80]}")
    text = _run_bounded(
        lambda: _gemini_search(research_query),
        timeout=12.0,
        label="Gemini research",
    )
    if text and not _thin(text, min_len=80):
        return text
    progress(player, "cruzando com mais fontes")
    results = _ddg_search(query, max_results=8)
    return _format_ddg(query, results)


def _news(query: str) -> str:
    ddg_query = query if query else "world news today"
    text = _run_bounded(
        lambda: _format_news(ddg_query, _ddg_news(ddg_query, max_results=8)),
        timeout=5.0,
        label="DDG news",
    )
    if text and not _thin(text):
        return text
    gemini_query = f"latest news today: {query}" if query else "top world news today"
    text = _run_bounded(
        lambda: _gemini_search(gemini_query),
        timeout=6.0,
        label="Gemini news",
    )
    if text and not _thin(text):
        return text
    return f"No news found for: {query}"


def _price(query: str) -> str:
    price_query = f"current price of {query} — how much does it cost today"
    try:
        return _gemini_search(price_query)
    except Exception as e:
        _log_gemini_failure("Gemini price", e)
        results = _ddg_search(f"{query} price buy", max_results=5)
        return _format_ddg(query, results)


def _html_to_markdown(html: str, base_url: str = "") -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "nav",
                     "footer", "header", "aside", "form"]):
        tag.decompose()

    lines: list[str] = []
    title = soup.title.string.strip() if soup.title and soup.title.string else ""
    if title:
        lines.append(f"# {title}")
        lines.append("")

    body = soup.body or soup
    for el in body.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "blockquote", "a"]):
        name = el.name
        text = " ".join(el.get_text(" ", strip=True).split())
        if not text or len(text) < 2:
            continue
        if name == "h1":
            lines.append(f"# {text}")
        elif name == "h2":
            lines.append(f"## {text}")
        elif name == "h3":
            lines.append(f"### {text}")
        elif name == "h4":
            lines.append(f"#### {text}")
        elif name == "li":
            lines.append(f"- {text}")
        elif name == "pre":
            lines.append(f"```\n{text}\n```")
        elif name == "blockquote":
            lines.append(f"> {text}")
        elif name == "a":
            href = (el.get("href") or "").strip()
            if href.startswith("/") and base_url:
                href = base_url.rstrip("/") + href
            if href.startswith("http") and text:
                lines.append(f"[{text}]({href})")
            continue
        else:
            lines.append(text)
        lines.append("")

    # Deduplicate consecutive identical lines and cap size for the voice model.
    out: list[str] = []
    prev = None
    for line in lines:
        if line == prev and line.strip() == "":
            continue
        if line == prev:
            continue
        out.append(line)
        prev = line
    md = "\n".join(out).strip()
    if len(md) > 12_000:
        md = md[:12_000].rstrip() + "\n\n…(truncated)"
    return md or "(page had no readable text)"


def _fetch_page(url: str) -> str:
    import requests

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("url must be an absolute http(s) URL")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (compatible; JarvisWebResearch/1.0; +local-assistant)"
        ),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
    }
    resp = requests.get(url, headers=headers, timeout=12, allow_redirects=True)
    resp.raise_for_status()
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "html" not in ctype and "text/" not in ctype and not resp.text.lstrip().startswith("<"):
        # Plain text / markdown-ish — return as-is, capped.
        body = resp.text.strip()
        return body[:12_000] + ("\n\n…(truncated)" if len(body) > 12_000 else "")

    base = f"{parsed.scheme}://{parsed.netloc}"
    return _html_to_markdown(resp.text, base_url=base)


def web_research(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    mode = str(params.get("mode", "search") or "search").lower().strip()
    query = str(params.get("query", "") or "").strip()
    url = str(params.get("url", "") or "").strip()

    if mode == "fetch_page":
        target = url or query
        if not target:
            return outcome.failed(_ACTION, "give an absolute http(s) url for fetch_page")
        if not re.match(r"^https?://", target, re.I):
            return outcome.failed(_ACTION, "url must start with http:// or https://")
        cache_q = target
    else:
        if not query:
            return outcome.failed(_ACTION, "provide a search query")
        cache_q = query
        target = query

    cached = _cache_get(mode, cache_q)
    if cached:
        print(f"[WebResearch] cache hit mode={mode!r}")
        progress(player, f"cache hit — {mode}")
        return outcome.untrusted("web", cached)

    if player:
        print(f"[WebResearch] {mode}: {target}")
    print(f"[WebResearch] mode={mode!r} query={query!r} url={url!r}")
    started = time.monotonic()
    speak_start = mode in {"research", "fetch_page"}
    progress(
        player,
        f"{'pesquisando' if mode != 'fetch_page' else 'lendo a página'}: {target[:90]}",
        speak=speak_start,
    )

    try:
        if mode == "fetch_page":
            progress(player, "baixando a página")
            found = _fetch_page(target)
        elif mode == "news":
            progress(player, "buscando manchetes")
            found = _news(query)
        elif mode == "price":
            progress(player, "consultando preço")
            found = _price(query)
        elif mode == "research":
            found = _research(query, player=player)
        else:
            mode = "search"
            found = _search(query, player=player)
            # Voice “pesquisa X” should not stop at a thin DDG hit — deepen once.
            if _thin(found, min_len=80):
                progress(player, "ampliando para research")
                deeper = _research(query, player=player)
                if not _thin(deeper, min_len=80):
                    found = deeper
                    mode = "research"
    except Exception as e:
        print(f"[WebResearch] failed: {e}")
        progress(player, f"pesquisa falhou: {e}")
        return outcome.failed(_ACTION, f"the research failed: {e}", mode=mode, query=cache_q)

    # Empty / thin: exhaust every backend before telling the model to give up.
    if mode != "fetch_page" and _thin(found, min_len=80):
        progress(player, "nada útil ainda — esgotando search/research/news")
        found = _exhaust_web(query, player=player) or found

    elapsed = time.monotonic() - started
    if elapsed > 12.0:
        progress(player, "quase pronto com a pesquisa", speak=True)

    if mode != "fetch_page" and _thin(found, min_len=80):
        # Do NOT invent an answer from memory — confirm the spoken term first.
        progress(player, "sem resultados úteis — pedir confirmação do termo")
        return outcome.ask(
            _ACTION,
            (
                f"não encontrei nada útil na web para «{query}». "
                "Confirma se ouvi o termo certo? Repete ou soletra o nome "
                "(ex.: produto, modelo, pessoa). Depois de confirmares, "
                "chamo web_research de novo com mode=research e o termo "
                "corrigido — search+research+news. "
                "Não inventes factos de memória e não digas que salvaste nada."
            ),
            query=query,
            exhausted=True,
        )

    if not _thin(found):
        _cache_put(mode, cache_q, found)
    return outcome.untrusted("web", found)


TOOL = {
    "name": "web_research",
    "description": (
        "Fast textual web research WITHOUT opening a browser window. "
        "Use for facts, news, prices, definitions, and reading a known URL as markdown. "
        "Modes: search (DDG first; auto-deepens to research if thin), "
        "research (Gemini grounding + DDG), fetch_page, news, price. "
        "If results are empty after exhausting backends, the tool asks you to "
        "confirm the spoken term with the user — do that, then call again with "
        "the corrected query and mode=research. Never answer from memory alone "
        "and never invent 'I saved it'. "
        "Do NOT use browser_control or open_app for 'what is X', headlines, or a price check."
    ),
    "brief": (
        "Web search/research/fetch. Exhausts backends; if empty, confirm the "
        "term with the user — do not invent from memory."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "mode": {
                "type": "STRING",
                "description": "search | research | fetch_page | news | price",
            },
            "query": {
                "type": "STRING",
                "description": "Search topic, or the URL when mode=fetch_page and url is empty",
            },
            "url": {
                "type": "STRING",
                "description": "Absolute http(s) URL for fetch_page",
            },
        },
        "required": ["mode"],
    },
    "handler": web_research,
}
