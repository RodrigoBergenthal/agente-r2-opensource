"""Pure CSS selector fallbacks for browser-worker fill (no Playwright deps).

Kept separate from server.py so host offline tests can import this module
without pulling FastAPI/Playwright into the Jarvis 3.0 pytest process.
"""

from __future__ import annotations

from urllib.parse import urlparse

# Short fallback list for search boxes (DDG modern UI uses #searchbox_input /
# textarea[name=q]; bare duckduckgo.com PT-BR landing often lacks input[name=q]).
# Keep aria-* scoped to input/textarea so we never match a wrapping <form>.
SEARCH_FILL_SELECTORS: tuple[str, ...] = (
    "#searchbox_input",
    "textarea[name=q]",
    "input[name=q]",
    "input[type=search]",
    "textarea[type=search]",
    "input[aria-label*='Search' i]",
    "textarea[aria-label*='Search' i]",
    "input[aria-label*='Pesquisar' i]",
    "textarea[aria-label*='Pesquisar' i]",
    "input[aria-label*='Buscar' i]",
    "textarea[aria-label*='Buscar' i]",
)
KNOWN_SEARCH_HOST_SUFFIXES: tuple[str, ...] = (
    "duckduckgo.com",
    "bing.com",
)

SERP_EXTRACT_SELECTORS: dict[str, tuple[str, ...]] = {
    "bing.com": ("#b_results", "ol#b_results", "main", "body"),
    "duckduckgo.com": ("#links", "[data-testid='mainline']", "main", "body"),
    "google.com": ("#search", "#rso", "main", "body"),
}


def page_host(url: str) -> str:
    """Return lowercase hostname without a leading www."""
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def is_known_search_host(url: str) -> bool:
    """True when the page host is a known search engine (DDG, Bing, …)."""
    host = page_host(url)
    if not host:
        return False
    return any(
        host == suffix or host.endswith("." + suffix)
        for suffix in KNOWN_SEARCH_HOST_SUFFIXES
    )


def resolve_fill_selectors(selector: str, page_url: str = "") -> list[str]:
    """Ordered CSS selectors to try for fill (sequential, not comma-OR).

    - Explicit non-search selector on a non-search page → that selector only.
    - Empty selector → SEARCH_FILL_SELECTORS (modern searchbox first).
    - Known search engine → SEARCH_FILL_SELECTORS order; custom primary prepended
      only when it is not already in the fallback list (avoids stale name=q first).
    """
    primary = selector.strip()
    broaden = (not primary) or is_known_search_host(page_url)
    if not broaden:
        return [primary]
    ordered: list[str] = list(SEARCH_FILL_SELECTORS)
    if primary and primary not in ordered:
        ordered.insert(0, primary)
    return ordered


def resolve_extract_selectors(selector: str, page_url: str = "") -> list[str]:
    """Ordered CSS selectors for extract_text/read with SERP-aware body fallback.

    On SERP hosts (e.g. Bing ``?q=...``), prioritizes stable result containers
    (``#b_results``) over generic ``main`` and always ends with ``body`` so the
    first read does not come back empty.
    """
    primary = selector.strip()
    host = page_host(page_url)
    serp_chain: tuple[str, ...] = ()
    for suffix, chain in SERP_EXTRACT_SELECTORS.items():
        if host == suffix or host.endswith("." + suffix):
            serp_chain = chain
            break

    ordered: list[str] = []
    if serp_chain:
        if primary and primary.lower() not in {"body", "main"}:
            ordered.append(primary)
        for item in serp_chain:
            if item not in ordered:
                ordered.append(item)
        return ordered

    if primary and primary.lower() != "body":
        ordered.append(primary)
    ordered.append("body")
    return ordered
