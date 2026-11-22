"""Offline unit and integration tests for WebResearchAdapter (P0.5.2)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.web_research import (
    WEB_RESEARCH_MODES,
    GeminiQuotaBreaker,
    SSRFBlockedError,
    WebResearchAdapter,
    WebResearchCache,
    clean_spoken_query,
    html_to_markdown,
    validate_public_url,
)
from jarvis3.adapters.web_research.providers import SafeHttpFetcher
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime


class FakeSearchBackend:
    """In-memory deterministic SearchBackend mock (zero network calls)."""

    def __init__(
        self,
        *,
        search_results: list[dict[str, str]] | None = None,
        news_results: list[dict[str, str]] | None = None,
        search_map: dict[str, list[dict[str, str]]] | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self.search_results = search_results if search_results is not None else []
        self.news_results = news_results if news_results is not None else []
        self.search_map = search_map or {}
        self.delay_s = delay_s
        self.search_calls: list[tuple[str, int]] = []
        self.news_calls: list[tuple[str, int]] = []

    def search(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        self.search_calls.append((query, max_results))
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        if query in self.search_map:
            return list(self.search_map[query][:max_results])
        return list(self.search_results[:max_results])

    def news(self, query: str, max_results: int = 8) -> list[dict[str, str]]:
        self.news_calls.append((query, max_results))
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        return list(self.news_results[:max_results])


class FakeGroundingBackend:
    """In-memory deterministic GroundingBackend mock (zero network calls)."""

    def __init__(
        self,
        *,
        response: str = "",
        error: Exception | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self.response = response
        self.error = error
        self.delay_s = delay_s
        self.calls: list[str] = []

    def ground(self, prompt: str, timeout_s: float = 12.0) -> str:
        self.calls.append(prompt)
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        if self.error is not None:
            raise self.error
        return self.response


class FakeHttpFetcher:
    """In-memory HttpFetcher mock supporting redirects and SSRF simulation."""

    def __init__(
        self,
        *,
        pages: dict[str, tuple[str, str]] | None = None,
        redirects: dict[str, str] | None = None,
        dns_resolver: Any = None,
        delay_s: float = 0.0,
    ) -> None:
        self.pages = pages or {}
        self.redirects = redirects or {}
        self.dns_resolver = dns_resolver
        self.delay_s = delay_s
        self.calls: list[str] = []

    def fetch(
        self,
        url: str,
        *,
        timeout_s: float = 12.0,
        max_redirects: int = 5,
    ) -> tuple[str, str]:
        self.calls.append(url)
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        current = url
        for _ in range(max_redirects + 1):
            validate_public_url(current, dns_resolver=self.dns_resolver)
            if current in self.redirects:
                current = self.redirects[current]
                continue
            if current in self.pages:
                return self.pages[current]
            raise RuntimeError(f"404 not found in FakeHttpFetcher: {current}")
        raise RuntimeError("Too many redirects")


def _public_dns(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]


def _noop_emit(event_type: str, payload: dict[str, Any]) -> None:
    return None


def _rich_ddg_rows(topic: str = "Python 3.13") -> list[dict[str, str]]:
    return [
        {
            "title": f"{topic} Release Notes and Official Documentation",
            "snippet": (
                f"{topic} introduces free-threaded experimental mode, improved interactive "
                "interpreter, and performance improvements across the standard library."
            ),
            "url": "https://docs.python.org/3.13/whatsnew/3.13.html",
        },
        {
            "title": f"Deep Dive into {topic}",
            "snippet": "Detailed overview of JIT compiler experiments and typing updates.",
            "url": "https://example.org/python-313",
        },
    ]


# ── Helpers & Query Cleaning ─────────────────────────────────────────────────


def test_clean_spoken_query_strips_ptbr_fillers() -> None:
    assert clean_spoken_query("pesquisa sobre Python 3.13 pra mim") == "Python 3.13"
    assert clean_spoken_query("me fala o que é WebAssembly por favor") == "WebAssembly"
    assert clean_spoken_query("buscar preço RTX 5090 para mim") == "preço RTX 5090"
    assert clean_spoken_query("   ") == ""
    assert WEB_RESEARCH_MODES == frozenset(
        {"search", "research", "news", "price", "compare", "fetch_page"}
    )


# ── All 6 Modes ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_mode_search_ddg_first_and_deepens_on_thin(tmp_path: Path) -> None:
    cache = WebResearchCache(tmp_path / "cache")
    search_be = FakeSearchBackend(search_results=_rich_ddg_rows("Rust async"))
    grounding_be = FakeGroundingBackend(
        response="Grounded deep answer that should not be called when DDG is rich." * 2
    )
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        cache=cache,
        dns_resolver=_public_dns,
    )

    spec = JobSpec(team="web_research", intent="search", prompt="Rust async")
    handle = await adapter.start(spec, _noop_emit)
    res = await adapter.result(handle)

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert len(search_be.search_calls) == 1
    assert len(grounding_be.calls) == 0
    assert "<<<UNTRUSTED source=web>>>" in res.outcome.untrusted_payload
    assert res.artifacts and res.artifacts[0].kind == "research"

    # Now thin DDG -> deepens with Gemini Grounding
    thin_ddg = FakeSearchBackend(
        search_results=[{"title": "Short", "snippet": "tiny", "url": ""}]
    )
    grounded_text = (
        "Comprehensive Gemini grounded explanation about Rust Tokio runtime, "
        "work-stealing scheduler, and async I/O primitives with citations."
    )
    grounding_be2 = FakeGroundingBackend(response=grounded_text)
    adapter2 = WebResearchAdapter(
        search_backend=thin_ddg,
        grounding_backend=grounding_be2,
        cache=WebResearchCache(tmp_path / "cache2"),
        dns_resolver=_public_dns,
    )
    spec2 = JobSpec(team="web_research", intent="search", prompt="Tokio runtime")
    h2 = await adapter2.start(spec2, _noop_emit)
    r2 = await adapter2.result(h2)

    assert r2.state == JobState.DONE
    assert len(thin_ddg.search_calls) == 1
    assert len(grounding_be2.calls) == 1
    assert "Tokio runtime" in r2.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_mode_research_grounding_with_ddg_fallback(tmp_path: Path) -> None:
    grounded_text = (
        "Quantum error correction uses logical qubits encoded across multiple physical "
        "qubits, such as surface codes, to suppress decoherence below threshold."
    )
    search_be = FakeSearchBackend(search_results=_rich_ddg_rows("Quantum error correction"))
    grounding_be = FakeGroundingBackend(response=grounded_text)
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        cache=WebResearchCache(tmp_path / "c1"),
    )

    spec = JobSpec(team="web_research", intent="research", prompt="Quantum error correction")
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert len(grounding_be.calls) == 1
    assert len(search_be.search_calls) == 0
    assert "surface codes" in res.outcome.untrusted_payload

    # Grounding fails -> fallback to DDG
    failing_grounding = FakeGroundingBackend(error=RuntimeError("network timeout"))
    adapter_fb = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=failing_grounding,
        cache=WebResearchCache(tmp_path / "c2"),
    )
    spec_fb = JobSpec(team="web_research", intent="research", prompt="Quantum error correction")
    res_fb = await adapter_fb.result(await adapter_fb.start(spec_fb, _noop_emit))

    assert res_fb.state == JobState.DONE
    assert len(search_be.search_calls) == 1
    assert "Quantum error correction" in res_fb.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_mode_news_ddg_primary_and_grounding_fallback(tmp_path: Path) -> None:
    news_rows = [
        {
            "title": "New Open Source AI Model Released with Apache 2.0 License",
            "source": "TechDaily",
            "snippet": "Researchers publish weights and training recipes for a compact reasoning model.",
            "url": "https://news.example.com/ai-model",
        }
    ]
    search_be = FakeSearchBackend(news_results=news_rows)
    grounding_be = FakeGroundingBackend(response="Should not be called")
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        cache=WebResearchCache(tmp_path / "news1"),
    )

    spec = JobSpec(team="web_research", intent="news", prompt="open source AI")
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert len(search_be.news_calls) == 1
    assert len(grounding_be.calls) == 0
    assert "TechDaily" in res.outcome.untrusted_payload

    # Empty DDG news -> fallback Gemini Grounding
    empty_ddg = FakeSearchBackend(news_results=[])
    grounded_news = (
        "Today's top technology headlines include major breakthroughs in solid-state "
        "batteries and new European AI compliance milestones."
    )
    grounding_fb = FakeGroundingBackend(response=grounded_news)
    adapter_fb = WebResearchAdapter(
        search_backend=empty_ddg,
        grounding_backend=grounding_fb,
        cache=WebResearchCache(tmp_path / "news2"),
    )
    spec_fb = JobSpec(
        team="web_research",
        intent="web_research",
        prompt="solid state batteries",
        metadata={"mode": "news"},
    )
    res_fb = await adapter_fb.result(await adapter_fb.start(spec_fb, _noop_emit))

    assert res_fb.state == JobState.DONE
    assert len(empty_ddg.news_calls) == 1
    assert len(grounding_fb.calls) == 1
    assert "solid-state batteries" in res_fb.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_mode_price_grounding_with_ddg_price_fallback(tmp_path: Path) -> None:
    search_be = FakeSearchBackend(
        search_results=[
            {
                "title": "RTX 5080 Price Tracker — Retailers",
                "snippet": "Current retail price ranges between $999 and $1,199 across major stores.",
                "url": "https://prices.example.com/rtx5080",
            }
        ]
    )
    failing_grounding = FakeGroundingBackend(error=RuntimeError("503 unavailable"))
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=failing_grounding,
        cache=WebResearchCache(tmp_path / "price"),
    )

    spec = JobSpec(team="web_research", intent="price", prompt="RTX 5080")
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert len(failing_grounding.calls) == 1
    assert search_be.search_calls[0][0] == "RTX 5080 price"
    assert "$999" in res.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_mode_compare_items_and_aspect_with_ddg_fallback(tmp_path: Path) -> None:
    search_be = FakeSearchBackend(
        search_map={
            "FastAPI performance": [
                {
                    "title": "FastAPI Benchmarks",
                    "snippet": "FastAPI built on Starlette and Uvicorn handles high async concurrency efficiently.",
                    "url": "https://bench.example.com/fastapi",
                }
            ],
            "Django performance": [
                {
                    "title": "Django Async Benchmarks",
                    "snippet": "Django offers batteries-included ORM and admin with solid ASGI support.",
                    "url": "https://bench.example.com/django",
                }
            ],
        }
    )
    # Grounding unavailable -> comparative DDG fallback
    grounding_be = FakeGroundingBackend(error=RuntimeError("quota error"))
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        cache=WebResearchCache(tmp_path / "compare"),
    )

    spec = JobSpec(
        team="web_research",
        intent="compare",
        prompt="FastAPI vs Django",
        metadata={"mode": "compare", "items": ["FastAPI", "Django"], "aspect": "performance"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert "FastAPI" in res.outcome.untrusted_payload
    assert "Django" in res.outcome.untrusted_payload
    assert "PERFORMANCE" in res.outcome.untrusted_payload
    assert len(search_be.search_calls) == 2


@pytest.mark.asyncio
async def test_mode_fetch_page_converts_html_to_clean_markdown(tmp_path: Path) -> None:
    html = """
    <html>
      <head>
        <title>Jarvis Architecture</title>
        <style>body { color: red; }</style>
        <script>alert('xss')</script>
      </head>
      <body>
        <nav>Skip Navigation</nav>
        <h1>Jarvis 3.0 Overview</h1>
        <p>Modular asynchronous job runtime with strict security boundaries.</p>
        <ul><li>Voice Loop</li><li>HUD Bridge</li></ul>
        <a href="/docs">Read Docs</a>
        <footer>Copyright 2026</footer>
      </body>
    </html>
    """
    fetcher = FakeHttpFetcher(
        pages={"https://docs.example.com/arch": ("text/html; charset=utf-8", html)},
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "fetch"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="fetch_page",
        prompt="https://docs.example.com/arch",
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    payload = res.outcome.untrusted_payload
    assert "<<<UNTRUSTED source=web>>>" in payload
    assert "Jarvis 3.0 Overview" in payload
    assert "Modular asynchronous job runtime" in payload
    assert "alert('xss')" not in payload
    assert "Skip Navigation" not in payload
    assert "https://docs.example.com/docs" in payload
    assert res.artifacts[0].uri == "https://docs.example.com/arch"


# ── Cache: Concurrency, Hit, TTL ─────────────────────────────────────────────


def test_cache_concurrent_threads_no_json_corruption(tmp_path: Path) -> None:
    cache = WebResearchCache(tmp_path / "concurrent_cache", ttl_s=300.0)
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for i in range(25):
                payload = f"thread={tid} iter={i} " + ("x" * 120)
                cache.put("search", "shared_topic", payload)
                got = cache.get("search", "shared_topic")
                assert got is None or got.startswith("thread=")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Concurrent cache errors: {errors}"
    # Ensure final file on disk is valid JSON
    key = WebResearchCache.cache_key("search", "shared_topic")
    raw = (tmp_path / "concurrent_cache" / f"{key}.json").read_text(encoding="utf-8")
    parsed = json.loads(raw)
    assert isinstance(parsed.get("text"), str) and parsed["text"].startswith("thread=")


@pytest.mark.asyncio
async def test_cache_hit_skips_backend_and_ttl_expires(tmp_path: Path) -> None:
    now = [1000.0]
    cache = WebResearchCache(tmp_path / "ttl_cache", ttl_s=60.0, clock=lambda: now[0])
    search_be = FakeSearchBackend(search_results=_rich_ddg_rows("Cache Test"))
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=FakeGroundingBackend(),
        cache=cache,
    )

    spec1 = JobSpec(team="web_research", intent="search", prompt="Cache Test")
    r1 = await adapter.result(await adapter.start(spec1, _noop_emit))
    assert r1.state == JobState.DONE
    assert r1.metrics["cache_hit"] is False
    assert len(search_be.search_calls) == 1

    # Second call within TTL hits cache without calling search_backend again
    now[0] += 30.0
    spec2 = JobSpec(team="web_research", intent="search", prompt="Cache Test")
    r2 = await adapter.result(await adapter.start(spec2, _noop_emit))
    assert r2.state == JobState.DONE
    assert r2.metrics["cache_hit"] is True
    assert len(search_be.search_calls) == 1

    # Advance clock beyond TTL -> cache expires and backend is called again
    now[0] += 61.0
    spec3 = JobSpec(team="web_research", intent="search", prompt="Cache Test")
    r3 = await adapter.result(await adapter.start(spec3, _noop_emit))
    assert r3.state == JobState.DONE
    assert r3.metrics["cache_hit"] is False
    assert len(search_be.search_calls) == 2


# ── Circuit Breaker 429 ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_circuit_breaker_429_opens_skips_grounding_and_recovers(tmp_path: Path) -> None:
    now = [500.0]
    breaker = GeminiQuotaBreaker(cooldown_s=120.0, clock=lambda: now[0])
    search_be = FakeSearchBackend(search_results=_rich_ddg_rows("Breaker Topic"))
    grounding_be = FakeGroundingBackend(
        error=RuntimeError("429 RESOURCE_EXHAUSTED: grounding quota exceeded")
    )
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        quota_breaker=breaker,
        cache=WebResearchCache(tmp_path / "breaker_cache"),
    )

    h_before = await adapter.healthcheck()
    assert h_before.status == "healthy"

    # 1st call: triggers 429, opens breaker, falls back cleanly to DDG
    s1 = JobSpec(team="web_research", intent="research", prompt="Breaker Topic 1")
    r1 = await adapter.result(await adapter.start(s1, _noop_emit))
    assert r1.state == JobState.DONE
    assert breaker.is_open() is True
    assert len(grounding_be.calls) == 1
    assert len(search_be.search_calls) == 1

    h_open = await adapter.healthcheck()
    assert h_open.status == "degraded"

    # 2nd call while breaker is open: skips grounding completely, goes straight to DDG
    s2 = JobSpec(team="web_research", intent="research", prompt="Breaker Topic 2")
    r2 = await adapter.result(await adapter.start(s2, _noop_emit))
    assert r2.state == JobState.DONE
    assert len(grounding_be.calls) == 1  # still 1!
    assert len(search_be.search_calls) == 2

    # Advance past cooldown -> breaker closes and grounding is used again
    now[0] += 121.0
    assert breaker.is_open() is False
    h_after = await adapter.healthcheck()
    assert h_after.status == "healthy"

    grounding_be.error = None
    grounding_be.response = (
        "Recovered Gemini Grounding detailed research answer after cooldown expired, "
        "including verified facts and citations."
    )
    s3 = JobSpec(team="web_research", intent="research", prompt="Breaker Topic 3")
    r3 = await adapter.result(await adapter.start(s3, _noop_emit))
    assert r3.state == JobState.DONE
    assert len(grounding_be.calls) == 2
    assert "Recovered Gemini Grounding" in r3.outcome.untrusted_payload


# ── SSRF Protection ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "blocked_url",
    [
        "http://localhost/admin",
        "http://127.0.0.1:8000",
        "http://10.0.0.1",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "file:///etc/passwd",
    ],
)
async def test_fetch_page_blocks_ssrf_urls(tmp_path: Path, blocked_url: str) -> None:
    fetcher = FakeHttpFetcher(dns_resolver=_public_dns)
    adapter = WebResearchAdapter(
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "ssrf"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(team="web_research", intent="fetch_page", prompt=blocked_url)
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.FAILED
    assert res.outcome.status == "failed"
    assert res.outcome.error_code == "SSRF_BLOCKED"
    assert len(fetcher.calls) == 0


@pytest.mark.asyncio
async def test_fetch_page_blocks_dns_rebinding_to_private_ip(tmp_path: Path) -> None:
    def evil_dns(host: str, port: int) -> list[str]:
        return ["192.168.1.10"]

    fetcher = FakeHttpFetcher(dns_resolver=evil_dns)
    adapter = WebResearchAdapter(
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "ssrf_dns"),
        dns_resolver=evil_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="fetch_page",
        prompt="https://public-looking.example.com/secret",
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "SSRF_BLOCKED"
    assert len(fetcher.calls) == 0


@pytest.mark.asyncio
async def test_fetch_page_blocks_302_redirect_to_loopback(tmp_path: Path) -> None:
    fetcher = FakeHttpFetcher(
        redirects={"https://public.example.com/start": "http://127.0.0.1/admin"},
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "ssrf_redir"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="fetch_page",
        prompt="https://public.example.com/start",
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "SSRF_BLOCKED"


def test_safe_http_fetcher_validates_redirect_hop() -> None:
    """Verify real SafeHttpFetcher blocks a 302 redirect to 127.0.0.1 offline."""
    import urllib.error

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 12.0) -> Any:
            raise urllib.error.HTTPError(
                url=req.full_url,
                code=302,
                msg="Found",
                hdrs={"Location": "http://127.0.0.1/internal"},
                fp=None,
            )

    fetcher = SafeHttpFetcher(dns_resolver=_public_dns, opener=_FakeOpener())
    with pytest.raises(SSRFBlockedError):
        fetcher.fetch("https://public.example.com/jump")


# ── Exhaustion -> Outcome.ask ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_exhausted_search_returns_outcome_ask_without_inventing(tmp_path: Path) -> None:
    empty_search = FakeSearchBackend(search_results=[], news_results=[])
    empty_grounding = FakeGroundingBackend(response="")
    cache = WebResearchCache(tmp_path / "ask_cache")
    adapter = WebResearchAdapter(
        search_backend=empty_search,
        grounding_backend=empty_grounding,
        cache=cache,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="pesquisa sobre XyzzyQuuxTermoInexistente pra mim",
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.outcome.status == "ask"
    assert "ouvi o termo certo" in res.outcome.voice_summary.lower()
    assert not res.artifacts
    # Tried cleaned query as well
    queries_tried = [q for q, _ in empty_search.search_calls]
    assert "XyzzyQuuxTermoInexistente" in queries_tried
    # Must not cache empty/failed disambiguation
    assert cache.get("search", spec.prompt) is None


# ── End-to-End JobRuntime + EventBus + ContentReady Sanitization ─────────────


@pytest.mark.asyncio
async def test_job_runtime_e2e_publishes_sanitized_content_ready_and_keeps_untrusted(
    tmp_path: Path,
) -> None:
    bus = EventBus()
    events: list[BaseEvent] = []
    bus.subscribe(None, lambda ev: events.append(ev))

    search_be = FakeSearchBackend(search_results=_rich_ddg_rows("Jarvis HUD"))
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=FakeGroundingBackend(),
        cache=WebResearchCache(tmp_path / "e2e_cache"),
    )

    registry = AdapterRegistry(
        {"core_adapters": {"web_research": {"enabled": True}}}
    )
    registry.register_instance("web_research", adapter)
    runtime = JobRuntime(registry, event_bus=bus)

    spec = JobSpec(team="web_research", intent="search", prompt="Jarvis HUD")
    handle = await runtime.start(spec)
    res = await runtime.wait(handle.job_id, timeout=5.0)

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.outcome.untrusted_payload.startswith("<<<UNTRUSTED source=web>>>")
    assert res.outcome.untrusted_payload.endswith("<<<END_UNTRUSTED>>>")

    done_events = [e for e in events if e.event_type == "job_done"]
    assert len(done_events) == 1
    assert done_events[0].payload["has_artifact"] is True

    content_events = [e for e in events if e.event_type == "content_ready"]
    assert len(content_events) == 1
    md_body = content_events[0].payload["markdown_body"]
    assert "Jarvis HUD" in md_body
    assert "<<<UNTRUSTED" not in md_body
    assert "<<<END_UNTRUSTED>>>" not in md_body


# ── Cancellation via JobRuntime.cancel() ─────────────────────────────────────


@pytest.mark.asyncio
async def test_job_runtime_cancel_web_research(tmp_path: Path) -> None:
    bus = EventBus()
    slow_search = FakeSearchBackend(
        search_results=_rich_ddg_rows("Slow Query"),
        delay_s=2.0,
    )
    adapter = WebResearchAdapter(
        search_backend=slow_search,
        grounding_backend=FakeGroundingBackend(),
        cache=WebResearchCache(tmp_path / "cancel_cache"),
    )
    registry = AdapterRegistry(
        {"core_adapters": {"web_research": {"enabled": True}}}
    )
    registry.register_instance("web_research", adapter)
    runtime = JobRuntime(registry, event_bus=bus, default_cancel_grace_s=0.2)

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Slow Query",
        cancel_grace_s=0.2,
    )
    handle = await runtime.start(spec)
    await asyncio.sleep(0.05)

    acks = await runtime.cancel(handle.job_id, reason="user_voice")
    assert len(acks) == 1
    assert acks[0].accepted is True

    res = await runtime.wait(handle.job_id, timeout=3.0)
    assert res.state == JobState.CANCELLED


def test_html_to_markdown_smoke() -> None:
    md = html_to_markdown("<h1>Title</h1><p>Hello world</p><script>bad()</script>")
    assert "# Title" in md
    assert "Hello world" in md
    assert "bad()" not in md
