"""Offline tests for WebResearchAdapter depth=quick|deep and prompt rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.web_research import (
    WebResearchAdapter,
    WebResearchCache,
    validate_public_url,
)
from jarvis3.adapters.web_research.adapter import (
    _extract_fact_sentences,
    _is_title_or_list_stub,
    _rank_rows_for_fetch,
    _relevant_excerpt,
)
from jarvis3.config.prompts.loader import load_system_prompt
from jarvis3.events import EventBus
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime


class FakeSearchBackend:
    """Deterministic in-memory SearchBackend (zero network calls)."""

    def __init__(self, search_results: list[dict[str, str]] | None = None) -> None:
        self.search_results = list(search_results or [])
        self.search_calls: list[tuple[str, int]] = []
        self.news_calls: list[tuple[str, int]] = []

    def search(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        self.search_calls.append((query, max_results))
        return list(self.search_results[:max_results])

    def news(self, query: str, max_results: int = 8) -> list[dict[str, str]]:
        self.news_calls.append((query, max_results))
        return []


class FakeGroundingBackend:
    """Deterministic in-memory GroundingBackend (zero network calls)."""

    def __init__(self, response: str = "", error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[str] = []

    def ground(self, prompt: str, timeout_s: float = 12.0) -> str:
        self.calls.append(prompt)
        if self.error is not None:
            raise self.error
        return self.response


class FakeHttpFetcher:
    """Deterministic in-memory HttpFetcher supporting errors and SSRF checks."""

    def __init__(
        self,
        *,
        pages: dict[str, tuple[str, str]] | None = None,
        errors: dict[str, Exception] | None = None,
        redirects: dict[str, str] | None = None,
        dns_resolver: Any = None,
    ) -> None:
        self.pages = dict(pages or {})
        self.errors = dict(errors or {})
        self.redirects = dict(redirects or {})
        self.dns_resolver = dns_resolver
        self.calls: list[str] = []

    def fetch(
        self,
        url: str,
        *,
        timeout_s: float = 12.0,
        max_redirects: int = 5,
    ) -> tuple[str, str]:
        self.calls.append(url)
        current = url
        for _ in range(max_redirects + 1):
            validate_public_url(current, dns_resolver=self.dns_resolver)
            if current in self.errors:
                raise self.errors[current]
            if current in self.redirects:
                current = self.redirects[current]
                continue
            if current in self.pages:
                return self.pages[current]
            raise RuntimeError(f"404 Not Found: {current}")
        raise RuntimeError("Too many redirects")


def _public_dns(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]


def _noop_emit(event_type: str, payload: dict[str, Any]) -> None:
    return None


def _sample_ddg_5_rows() -> list[dict[str, str]]:
    return [
        {
            "title": "Python 3.14 Release Schedule",
            "snippet": "Python 3.14 was released on 2025-10-07 with free-threaded improvements and deferred annotations.",
            "url": "https://docs.python.org/3.14/whatsnew/3.14.html",
            "date": "2025-10-07",
        },
        {
            "title": "Real Python: What's New in Python 3.14",
            "snippet": "Overview of template strings, incremental garbage collection, and debugging APIs.",
            "url": "https://realpython.com/python314-new-features/",
            "date": "2025-10-08",
        },
        {
            "title": "PEP 745 — Python 3.14 Release Schedule",
            "snippet": "Official PEP detailing milestones and security release dates through 2030.",
            "url": "https://peps.python.org/pep-0745/",
        },
        {
            "title": "Fourth Source Not Shown in Quick Top 3",
            "snippet": "Extra commentary on ecosystem adoption.",
            "url": "https://fourth.example.org/python314",
        },
        {
            "title": "Fifth Source Not Shown in Quick Top 3",
            "snippet": "Benchmarks on Linux and Windows.",
            "url": "https://fifth.example.org/python314",
        },
    ]


@pytest.mark.asyncio
async def test_depth_quick_does_not_fetch_pages_lists_sources_and_offers_deep(
    tmp_path: Path,
) -> None:
    search_be = FakeSearchBackend(search_results=_sample_ddg_5_rows())
    grounding_be = FakeGroundingBackend(response="Should not be called when DDG has rich URLs")
    fetcher = FakeHttpFetcher(dns_resolver=_public_dns)
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "quick_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="web_research",
        prompt="Python 3.14 novidades",
        metadata={"depth": "quick"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.metrics["depth"] == "quick"
    # Quick MUST NOT call fetch_page / http_fetcher
    assert fetcher.calls == []
    # DDG called with up to 5 hits; grounding skipped because DDG is rich + has URLs
    assert search_be.search_calls == [("Python 3.14 novidades", 5)]
    assert grounding_be.calls == []

    payload = res.outcome.untrusted_payload
    assert payload.startswith("<<<UNTRUSTED source=web>>>")
    assert payload.endswith("<<<END_UNTRUSTED>>>")
    # Lists 2-3 sources with title, URL, and date when present
    assert "https://docs.python.org/3.14/whatsnew/3.14.html" in payload
    assert "https://realpython.com/python314-new-features/" in payload
    assert "https://peps.python.org/pep-0745/" in payload
    assert "2025-10-07" in payload
    assert "https://fourth.example.org/python314" not in payload

    # Short pt-BR voice summary ending with offer to deepen
    voice = res.outcome.voice_summary
    assert voice.endswith("Quer que eu aprofunde?")
    assert len(voice) < 420


@pytest.mark.asyncio
async def test_depth_quick_uses_grounding_when_ddg_has_no_urls_still_no_fetch(
    tmp_path: Path,
) -> None:
    no_url_rows = [
        {
            "title": "Resumo sem link",
            "snippet": (
                "Texto suficientemente longo mas sem nenhuma URL associada para "
                "testar o fallback para Gemini grounding no modo quick."
            ),
            "url": "",
        }
    ]
    search_be = FakeSearchBackend(search_results=no_url_rows)
    grounding_be = FakeGroundingBackend(
        response=(
            "A taxa Selic vigente foi definida pelo Copom em 2026-03-18. "
            "Referência: https://www.bcb.gov.br/controleinflacao/taxaselic"
        )
    )
    fetcher = FakeHttpFetcher(dns_resolver=_public_dns)
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "quick_nourl_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="taxa Selic hoje",
        metadata={"depth": "quick"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert fetcher.calls == []
    assert len(grounding_be.calls) == 1
    assert "https://www.bcb.gov.br/controleinflacao/taxaselic" in res.outcome.untrusted_payload
    assert res.outcome.voice_summary.endswith("Quer que eu aprofunde?")


@pytest.mark.asyncio
async def test_missing_depth_behaves_like_quick(tmp_path: Path) -> None:
    search_be = FakeSearchBackend(search_results=_sample_ddg_5_rows())
    grounding_be = FakeGroundingBackend()
    fetcher = FakeHttpFetcher(dns_resolver=_public_dns)
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "default_depth_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="web_research",
        prompt="Python 3.14 novidades",
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.metrics["depth"] == "quick"
    assert fetcher.calls == []
    assert "https://docs.python.org/3.14/whatsnew/3.14.html" in res.outcome.untrusted_payload
    assert "https://realpython.com/python314-new-features/" in res.outcome.untrusted_payload
    assert res.outcome.voice_summary.endswith("Quer que eu aprofunde?")


@pytest.mark.asyncio
async def test_depth_deep_fetches_max_3_public_pages_blocks_ssrf_and_synthesizes(
    tmp_path: Path,
) -> None:
    mixed_rows = [
        {
            "title": "Private Loopback",
            "snippet": "Should be ignored by SSRF guard.",
            "url": "http://127.0.0.1/secret",
        },
        {
            "title": "Cloud Metadata",
            "snippet": "Should be ignored by SSRF guard.",
            "url": "http://169.254.169.254/latest/meta-data",
        },
        {
            "title": "Internal RFC1918",
            "snippet": "Should be ignored by SSRF guard.",
            "url": "http://10.0.0.1/admin",
        },
        {
            "title": "Fonte Alpha — RTX 5090",
            "snippet": "Análise oficial da placa RTX 5090.",
            "url": "https://alpha.example.com/rtx5090",
        },
        {
            "title": "Fonte Alpha Duplicada",
            "snippet": "Mesma URL com barra final.",
            "url": "https://alpha.example.com/rtx5090/",
        },
        {
            "title": "Fonte Beta — Preço RTX 5090",
            "snippet": "Comparativo de mercado em 2026.",
            "url": "https://beta.example.com/rtx5090",
        },
        {
            "title": "Fonte Gamma — Benchmarks RTX 5090",
            "snippet": "Testes de desempenho e consumo.",
            "url": "https://gamma.example.com/rtx5090",
        },
        {
            "title": "Fonte Delta — Quarta página pública",
            "snippet": "Não deve ser baixada (limite 3).",
            "url": "https://delta.example.com/rtx5090",
        },
    ]

    pages = {
        "https://alpha.example.com/rtx5090": (
            "text/html",
            "<html><head><title>Alpha RTX 5090</title></head><body>"
            "<h1>RTX 5090 Oficial</h1>"
            "<p>Lançamento confirmado em 2025-01-30 com 32GB de memória GDDR7 e arquitetura Blackwell.</p>"
            "<p>Preço sugerido inicial de $1999 nos Estados Unidos.</p>"
            "</body></html>",
        ),
        "https://beta.example.com/rtx5090": (
            "text/html",
            "<html><head><title>Beta Mercado</title></head><body>"
            "<h1>Mercado Brasileiro</h1>"
            "<p>Atualizado em 15/03/2026: a RTX 5090 com 32GB GDDR7 e arquitetura Blackwell custa R$18999 no varejo.</p>"
            "<p>Estoque limitado em lojas nacionais.</p>"
            "</body></html>",
        ),
        "https://gamma.example.com/rtx5090": (
            "text/html",
            "<html><head><title>Gamma Benchmarks</title></head><body>"
            "<h1>Benchmarks 4K</h1>"
            "<p>Publicado em 2026-02-10: testes com a RTX 5090 Blackwell de 32GB mostram consumo de 575W.</p>"
            "<p>Ganho de 35% em ray tracing frente à geração anterior.</p>"
            "</body></html>",
        ),
        "https://delta.example.com/rtx5090": (
            "text/html",
            "<html><body><p>Quarta página não deve ser lida.</p></body></html>",
        ),
    }

    search_be = FakeSearchBackend(search_results=mixed_rows)
    grounding_be = FakeGroundingBackend(response="")
    fetcher = FakeHttpFetcher(pages=pages, dns_resolver=_public_dns)
    adapter = WebResearchAdapter(
        search_backend=search_be,
        grounding_backend=grounding_be,
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "deep_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="web_research",
        prompt="RTX 5090 preço e specs",
        metadata={"depth": "deep"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.metrics["depth"] == "deep"
    assert res.metrics["fetched_count"] == 3
    assert res.metrics["blocked_count"] == 3

    # Fetched at most 3 distinct public pages; none of the private/SSRF or 4th URL
    assert fetcher.calls == [
        "https://alpha.example.com/rtx5090",
        "https://beta.example.com/rtx5090",
        "https://gamma.example.com/rtx5090",
    ]
    assert "http://127.0.0.1/secret" not in fetcher.calls
    assert "http://169.254.169.254/latest/meta-data" not in fetcher.calls
    assert "http://10.0.0.1/admin" not in fetcher.calls
    assert "https://delta.example.com/rtx5090" not in fetcher.calls

    payload = res.outcome.untrusted_payload
    assert payload.startswith("<<<UNTRUSTED source=web>>>")
    assert payload.endswith("<<<END_UNTRUSTED>>>")
    assert "## Concordâncias" in payload
    assert "## Divergências" in payload
    assert "## Datas encontradas" in payload
    assert "## Fontes (URLs)" in payload
    # Verify extracted dates and public URLs appear in synthesis
    assert "2025-01-30" in payload
    assert "15/03/2026" in payload
    assert "2026-02-10" in payload
    assert "https://alpha.example.com/rtx5090" in payload
    assert "https://beta.example.com/rtx5090" in payload
    assert "https://gamma.example.com/rtx5090" in payload
    # Short pt-BR voice summary, not dumping whole body
    assert "3 páginas públicas" in res.outcome.voice_summary
    assert len(res.outcome.voice_summary) < 350


@pytest.mark.asyncio
async def test_depth_deep_single_page_failure_preserves_other_pages(
    tmp_path: Path,
) -> None:
    rows = [
        {"title": "Fonte 1 OK", "snippet": "Primeira fonte", "url": "https://ok1.example.com/a"},
        {"title": "Fonte 2 Falha", "snippet": "Timeout", "url": "https://fail.example.com/b"},
        {"title": "Fonte 3 OK", "snippet": "Terceira fonte", "url": "https://ok2.example.com/c"},
    ]
    fetcher = FakeHttpFetcher(
        pages={
            "https://ok1.example.com/a": (
                "text/html",
                "<html><body><h1>Fonte 1</h1><p>Em 2026-04-01 o projeto Jarvis adotou arquitetura assíncrona.</p></body></html>",
            ),
            "https://ok2.example.com/c": (
                "text/html",
                "<html><body><h1>Fonte 3</h1><p>Em 2026-04-02 o projeto Jarvis validou a arquitetura assíncrona em produção.</p></body></html>",
            ),
        },
        errors={
            "https://fail.example.com/b": TimeoutError("connection timed out"),
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "deep_partial_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Jarvis arquitetura assíncrona",
        metadata={"depth": "deep"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.metrics["fetched_count"] == 2
    assert res.metrics["failed_count"] == 1
    payload = res.outcome.untrusted_payload
    assert "<<<UNTRUSTED source=web>>>" in payload
    assert "https://ok1.example.com/a" in payload
    assert "https://ok2.example.com/c" in payload
    assert "https://fail.example.com/b" in payload
    assert "2026-04-01" in payload
    assert "2026-04-02" in payload
    assert "2 páginas públicas" in res.outcome.voice_summary


@pytest.mark.asyncio
async def test_depth_deep_all_pages_fail_returns_urls_and_clear_message(
    tmp_path: Path,
) -> None:
    rows = [
        {"title": "Site A", "snippet": "Snippet A", "url": "https://down-a.example.com/1"},
        {"title": "Site B", "snippet": "Snippet B", "url": "https://down-b.example.com/2"},
    ]
    fetcher = FakeHttpFetcher(
        errors={
            "https://down-a.example.com/1": RuntimeError("503 Service Unavailable"),
            "https://down-b.example.com/2": TimeoutError("read timeout"),
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "deep_allfail_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="web_research",
        prompt="relatório indisponível",
        metadata={"depth": "deep"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.metrics["fetched_count"] == 0
    assert res.metrics["failed_count"] == 2

    payload = res.outcome.untrusted_payload
    assert "<<<UNTRUSTED source=web>>>" in payload
    assert "não consegui ler o corpo das páginas" in payload.lower()
    assert "https://down-a.example.com/1" in payload
    assert "https://down-b.example.com/2" in payload
    assert "não consegui ler o corpo das páginas" in res.outcome.voice_summary.lower()


@pytest.mark.asyncio
async def test_quick_and_deep_do_not_collide_in_cache(tmp_path: Path) -> None:
    rows = [
        {
            "title": "Artigo Público",
            "snippet": "Resumo longo e detalhado sobre WebAssembly no navegador em 2026.",
            "url": "https://wasm.example.com/guide",
        },
        {
            "title": "Spec Oficial",
            "snippet": "Documentação oficial sobre WebAssembly Component Model.",
            "url": "https://spec.example.com/wasm",
        },
    ]
    fetcher = FakeHttpFetcher(
        pages={
            "https://wasm.example.com/guide": (
                "text/html",
                "<html><body><h1>Wasm Guide</h1><p>Conteúdo completo lido no modo deep em 2026-05-01.</p></body></html>",
            ),
            "https://spec.example.com/wasm": (
                "text/html",
                "<html><body><h1>Wasm Spec</h1><p>Especificação técnica atualizada em 2026-05-02.</p></body></html>",
            ),
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "shared_cache"),
        dns_resolver=_public_dns,
    )

    r_quick = await adapter.result(
        await adapter.start(
            JobSpec(
                team="web_research",
                intent="web_research",
                prompt="WebAssembly 2026",
                metadata={"depth": "quick"},
            ),
            _noop_emit,
        )
    )
    assert r_quick.state == JobState.DONE
    assert fetcher.calls == []

    r_deep = await adapter.result(
        await adapter.start(
            JobSpec(
                team="web_research",
                intent="web_research",
                prompt="WebAssembly 2026",
                metadata={"depth": "deep"},
            ),
            _noop_emit,
        )
    )
    assert r_deep.state == JobState.DONE
    assert r_deep.metrics["cache_hit"] is False
    assert r_deep.metrics["depth"] == "deep"
    assert len(fetcher.calls) == 2
    assert "## Concordâncias" in r_deep.outcome.untrusted_payload


def test_system_prompt_enforces_quick_deep_web_research_and_forbids_hermes_dispatch() -> None:
    prompt = load_system_prompt()
    low = prompt.lower()

    # Current-fact rule with web_research + quick + deep
    assert "web_research" in prompt
    assert "quick" in low
    assert "deep" in low
    assert "fato atual" in low or "fatos atuais" in low
    assert "ainda vai lançar" in low
    assert "não me lembro" in low

    # Explicit prohibition of Hermes / OpenBot / dispatch_team for web research
    assert "dispatch_team" in prompt
    assert "hermes" in low
    assert "openbot" in low
    assert "nunca" in low

    # Explicit search phrases routed directly to depth="deep"
    assert "pesquisa direito" in low
    assert "pesquisa profunda" in low
    assert "depth=\"deep\"" in low or "depth='deep'" in low


def test_is_title_or_list_stub_and_extract_fact_sentences() -> None:
    assert _is_title_or_list_stub("List of items released in 2025") is True
    assert _is_title_or_list_stub("How long is Blue Kettle?") is True
    assert _is_title_or_list_stub("Calendar of releases 2025") is True
    assert _is_title_or_list_stub("10 lançamentos de março") is True
    assert _is_title_or_list_stub("Steam calendar 2025") is True
    assert _is_title_or_list_stub("Northwind Gazette", title="Northwind Gazette") is True
    assert (
        _is_title_or_list_stub(
            "Northwind Gazette lançou Blue Kettle em 12 de março de 2025."
        )
        is False
    )

    extracted = _extract_fact_sentences(
        [
            "List of items released in 2025\n"
            "Northwind Gazette lançou Blue Kettle em 12 de março de 2025."
        ],
        "Blue Kettle lançamento",
    )
    assert "Blue Kettle" in extracted
    assert "12 de março de 2025" in extracted
    assert "List of items released in 2025" not in extracted
    assert len(extracted) <= 400


@pytest.mark.asyncio
async def test_quick_opens_one_public_page_when_snippets_are_only_list_title(
    tmp_path: Path,
) -> None:
    stub_rows = [
        {
            "title": "List of items released in 2025",
            "snippet": "List of items released in 2025",
            "url": "https://northwind.example.com/list-2025",
        },
        {
            "title": "Calendar of 2025 releases",
            "snippet": "Calendar of 2025 releases",
            "url": "https://northwind.example.com/calendar-2025",
        },
    ]
    fetcher = FakeHttpFetcher(
        pages={
            "https://northwind.example.com/list-2025": (
                "text/html",
                "<html><head><title>List of items released in 2025</title></head><body>"
                "<h1>List of items released in 2025</h1>"
                "<p>Northwind Gazette lançou Blue Kettle em 12 de março de 2025.</p>"
                "</body></html>",
            ),
            "https://northwind.example.com/calendar-2025": (
                "text/html",
                "<html><body><p>Segunda página não deve ser aberta no modo quick.</p></body></html>",
            ),
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=stub_rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "quick_stub_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Blue Kettle lançamento",
        metadata={"depth": "quick"},
    )
    handle = await adapter.start(spec, _noop_emit)
    res = await adapter.result(handle)

    assert handle.backend == "web_research:search"
    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    # Quick fallback opens at most 1 public URL
    assert fetcher.calls == ["https://northwind.example.com/list-2025"]

    voice = res.outcome.voice_summary
    assert voice.strip() != "List of items released in 2025"
    assert "Blue Kettle" in voice
    assert "12 de março de 2025" in voice
    assert voice.endswith("Quer que eu aprofunde?")
    assert len(voice) <= 420


@pytest.mark.asyncio
async def test_quick_fallback_blocks_ssrf_private_urls(tmp_path: Path) -> None:
    private_stub_rows = [
        {
            "title": "List of items released in 2025",
            "snippet": "List of items released in 2025",
            "url": "http://127.0.0.1/list-2025",
        },
        {
            "title": "Calendar of 2025 releases",
            "snippet": "Calendar of 2025 releases",
            "url": "http://169.254.169.254/latest/meta-data",
        },
        {
            "title": "Steam calendar 2025",
            "snippet": "Steam calendar 2025",
            "url": "http://10.0.0.1/calendar",
        },
    ]
    fetcher = FakeHttpFetcher(dns_resolver=_public_dns)
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=private_stub_rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "quick_ssrf_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Blue Kettle lançamento",
        metadata={"depth": "quick"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert fetcher.calls == []
    assert res.metrics.get("blocked_count") == 3
    assert res.outcome.voice_summary.strip() != ""


@pytest.mark.asyncio
async def test_quick_fallback_fetch_failure_keeps_job_alive_and_warns(
    tmp_path: Path,
) -> None:
    stub_rows = [
        {
            "title": "List of items released in 2025",
            "snippet": "List of items released in 2025",
            "url": "https://unreachable.example.com/list-2025",
        }
    ]
    fetcher = FakeHttpFetcher(
        errors={
            "https://unreachable.example.com/list-2025": TimeoutError("connect timeout")
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=stub_rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "quick_fail_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Blue Kettle lançamento",
        metadata={"depth": "quick"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert fetcher.calls == ["https://unreachable.example.com/list-2025"]
    voice_low = res.outcome.voice_summary.lower()
    assert "não abriu" in voice_low
    assert res.outcome.voice_summary.endswith("Quer que eu aprofunde?")
    assert "List of items released in 2025" in res.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_deep_voice_summary_includes_facts_and_ledger_records_web_research_deep(
    tmp_path: Path,
) -> None:
    class _FakeLedger:
        def __init__(self) -> None:
            self.entries: list[tuple[str, dict[str, Any]]] = []

        def append(self, event_type: str, payload: dict[str, Any]) -> None:
            self.entries.append((event_type, dict(payload)))

    rows = [
        {
            "title": "Northwind Gazette — Archive",
            "snippet": "List of items released in 2025",
            "url": "https://northwind.example.com/blue-kettle",
        }
    ]
    fetcher = FakeHttpFetcher(
        pages={
            "https://northwind.example.com/blue-kettle": (
                "text/html",
                "<html><head><title>Northwind Gazette</title></head><body>"
                "<h1>Northwind Gazette</h1>"
                "<p>Northwind Gazette lançou Blue Kettle em 12 de março de 2025.</p>"
                "</body></html>",
            )
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "deep_ledger_cache"),
        dns_resolver=_public_dns,
    )

    bus = EventBus()
    ledger = _FakeLedger()
    registry = AdapterRegistry(
        {"core_adapters": {"web_research": {"enabled": True}}}
    )
    registry.register_instance("web_research", adapter)
    runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Blue Kettle lançamento",
        metadata={"depth": "deep"},
    )
    handle = await runtime.start(spec)
    res = await runtime.wait(handle.job_id, timeout=5.0)

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"

    voice = res.outcome.voice_summary
    voice_low = voice.lower()
    assert "Blue Kettle" in voice
    assert "12 de março de 2025" in voice
    assert "veja o painel" not in voice_low
    assert "a síntese" not in voice_low
    assert "está no painel" not in voice_low
    assert len(voice) <= 400

    # Artifact still wrapped as UNTRUSTED for HUD
    assert res.outcome.untrusted_payload.startswith("<<<UNTRUSTED source=web>>>")
    assert res.outcome.untrusted_payload.endswith("<<<END_UNTRUSTED>>>")

    # Honest ledger: backend == "web_research:deep" and non-empty short_summary
    done_entries = [p for ev, p in ledger.entries if ev == "job_done"]
    assert len(done_entries) == 1
    assert done_entries[0]["backend"] == "web_research:deep"
    assert done_entries[0]["short_summary"].strip() != ""
    assert "Blue Kettle" in done_entries[0]["short_summary"]
    assert "12 de março de 2025" in done_entries[0]["short_summary"]


@pytest.mark.asyncio
async def test_deep_without_readable_facts_reports_opened_page_honestly(
    tmp_path: Path,
) -> None:
    rows = [
        {
            "title": "Northwind Index",
            "snippet": "List of items released in 2025",
            "url": "https://northwind.example.com/index",
        }
    ]
    fetcher = FakeHttpFetcher(
        pages={
            "https://northwind.example.com/index": (
                "text/html",
                "<html><head><title>Northwind Index</title></head><body>"
                "<h1>Northwind Index</h1>"
                "<p>List of items released in 2025</p>"
                "</body></html>",
            )
        },
        dns_resolver=_public_dns,
    )
    adapter = WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "deep_nofacts_cache"),
        dns_resolver=_public_dns,
    )

    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="Blue Kettle lançamento",
        metadata={"depth": "deep"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    voice = res.outcome.voice_summary
    voice_low = voice.lower()
    assert "Northwind Index" in voice
    assert "não estavam no texto" in voice_low
    assert "não existe" not in voice_low
    assert "as fontes não apontam um título" not in voice_low


def test_quick_fetch_opens_row_that_matches_query_first() -> None:
    rows = [
        {"title": "Calendário de lançamentos 2025", "href": "https://example.com/lista"},
        {
            "title": "Blue Kettle chega ao PC",
            "body": "Blue Kettle, da Northwind, lançou no PC.",
            "href": "https://example.com/blue-kettle",
        },
    ]
    ranked = _rank_rows_for_fetch(rows, "quando lançou Blue Kettle no PC")
    assert ranked[0]["href"] == "https://example.com/blue-kettle"


def test_relevant_excerpt_skips_page_header_and_finds_matching_paragraph() -> None:
    menu = "\n\n".join(f"Menu item {i} da Northwind Gazette" for i in range(200))
    fact = "Blue Kettle lançou em 12 de março de 2025 para PC e consoles."
    page = f"{menu}\n\n{fact}\n\nRodapé com links."
    excerpt = _relevant_excerpt(page, "quando lançou Blue Kettle", max_chars=400)
    assert fact in excerpt
    assert len(excerpt) <= 400


class FakeReaderBackend:
    def __init__(self, answer: str = "", error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []

    def read(self, question: str, sources: list[tuple[str, str]], timeout_s: float = 10.0) -> str:
        self.calls.append((question, sources))
        if self.error is not None:
            raise self.error
        return self.answer


def _blue_kettle_adapter(tmp_path: Path, reader: FakeReaderBackend) -> WebResearchAdapter:
    rows = [
        {
            "title": "Northwind Gazette: lançamentos de março",
            "snippet": "A Northwind publicou vários jogos em março de 2025, incluindo títulos de corrida.",
            "url": "https://gazette.example.com/marco",
        },
    ]
    fetcher = FakeHttpFetcher(
        pages={
            "https://gazette.example.com/marco": (
                "text/html",
                "<html><body><p>Blue Kettle chegou ao PC em 12 de março de 2025.</p></body></html>",
            ),
        },
        dns_resolver=_public_dns,
    )
    return WebResearchAdapter(
        search_backend=FakeSearchBackend(search_results=rows),
        grounding_backend=FakeGroundingBackend(response=""),
        http_fetcher=fetcher,
        cache=WebResearchCache(tmp_path / "reader_cache"),
        dns_resolver=_public_dns,
        reader_backend=reader,
    )


@pytest.mark.asyncio
async def test_quick_reader_answer_becomes_voice_summary(tmp_path: Path) -> None:
    reader = FakeReaderBackend(answer="Blue Kettle lançou no PC em 12 de março de 2025.")
    adapter = _blue_kettle_adapter(tmp_path, reader)
    spec = JobSpec(team="web_research", intent="search", prompt="quando lançou Blue Kettle")
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert "12 de março de 2025" in res.outcome.voice_summary
    question, sources = reader.calls[0]
    assert "Blue Kettle" in question
    assert any("chegou ao PC" in text for _label, text in sources)


@pytest.mark.asyncio
async def test_quick_reader_failure_falls_back_to_extracted_facts(tmp_path: Path) -> None:
    reader = FakeReaderBackend(error=RuntimeError("429 RESOURCE_EXHAUSTED"))
    adapter = _blue_kettle_adapter(tmp_path, reader)
    spec = JobSpec(team="web_research", intent="search", prompt="quando lançou Blue Kettle")
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert "Blue Kettle" in res.outcome.voice_summary
    assert reader.calls


@pytest.mark.asyncio
async def test_deep_reader_answer_is_spoken(tmp_path: Path) -> None:
    reader = FakeReaderBackend(answer="Blue Kettle saiu em 12 de março de 2025, segundo a Northwind Gazette.")
    adapter = _blue_kettle_adapter(tmp_path, reader)
    spec = JobSpec(
        team="web_research",
        intent="search",
        prompt="quando lançou Blue Kettle",
        metadata={"depth": "deep"},
    )
    res = await adapter.result(await adapter.start(spec, _noop_emit))

    assert res.state == JobState.DONE
    assert "12 de março de 2025" in res.outcome.voice_summary


def test_recency_queries_get_current_year_for_search() -> None:
    from jarvis3.adapters.web_research.adapter import _search_query_with_year

    assert _search_query_with_year("quem ganhou a última Copa", year=2026) == "quem ganhou a última Copa 2026"
    assert _search_query_with_year("preço do dólar hoje", year=2026) == "preço do dólar hoje 2026"
    assert _search_query_with_year("último Blue Kettle 2024", year=2026) == "último Blue Kettle 2024"
    assert _search_query_with_year("quando lançou Blue Kettle", year=2026) == "quando lançou Blue Kettle"
