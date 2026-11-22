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
    ) -> None:
        self.quota_breaker = quota_breaker or GeminiQuotaBreaker()
        self.search_backend: SearchBackend = search_backend or DdgSearchBackend()
        self.grounding_backend: GroundingBackend | None = (
            grounding_backend
            if grounding_backend is not None
            else GeminiGroundingBackend(quota_breaker=self.quota_breaker)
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

    async def _mode_search(
        self, query: str, cancel_event: asyncio.Event
    ) -> tuple[str, str]:
        rows = await self._try_ddg_search(query, cancel_event, max_results=5)
        text = _format_ddg(query, rows)
        if not _is_thin(text):
            return text, "ddg"
        if self._can_use_grounding():
            grounded = await self._try_grounding(query, cancel_event)
            if not _is_thin(grounded):
                return grounded, "gemini_grounding"
            if len(grounded) > len(text):
                return grounded, "gemini_grounding"
        return text, "ddg"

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
        handle = JobHandle(
            job_id=spec.job_id,
            adapter_name=self.name,
            backend=f"web_research:{mode}",
            external_ref=f"web:{mode}:{spec.job_id}",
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
                        content_type, body = await self._run_cancellable(
                            cancel_event,
                            self.http_fetcher.fetch,
                            validated_url,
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

                    parsed = urlparse(validated_url)
                    base_url = f"{parsed.scheme}://{parsed.netloc}"
                    ctype_lower = (content_type or "").lower()
                    body_str = str(body or "")
                    if (
                        "html" in ctype_lower
                        or body_str.lstrip().startswith("<")
                    ):
                        markdown = html_to_markdown(
                            body_str,
                            base_url=base_url,
                            max_chars=_MAX_FETCH_TEXT_CHARS,
                        )
                    else:
                        stripped = body_str.strip()
                        if len(stripped) > _MAX_FETCH_TEXT_CHARS:
                            markdown = (
                                stripped[:_MAX_FETCH_TEXT_CHARS].rstrip()
                                + "\n\n…(truncated)"
                            )
                        else:
                            markdown = stripped or "(page had no readable text)"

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

                cache_key = WebResearchCache.cache_key(mode, cache_query)
                if self.cache is not None:
                    cached = await self._run_cancellable(
                        cancel_event, self.cache.get, mode, cache_query
                    )
                    if cached:
                        _emit_progress("cache_hit", f"Cache hit ({mode}).", 100.0)
                        artifact = Artifact(
                            kind="research",
                            label=f"{mode.upper()} — {target[:40]}",
                            uri=f"search://{mode}/{cache_key}",
                            metadata={"mode": mode, "query": target, "cache_hit": True},
                        )
                        return JobResult(
                            job_id=spec.job_id,
                            state=JobState.DONE,
                            outcome=Outcome.done(
                                voice_summary=_build_voice_summary(
                                    mode, target, cache_hit=True
                                ),
                                untrusted_payload=wrap_untrusted("web", cached),
                                meta={
                                    "mode": mode,
                                    "query": target,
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

                _emit_progress(mode, f"Consultando fontes ({mode}): {target[:80]}", 30.0)
                if mode == "search":
                    text, backend_used = await self._mode_search(query, cancel_event)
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
                    text, backend_used = await self._mode_search(query, cancel_event)

                if _is_thin(text):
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

                if _is_thin(text):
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

                if self.cache is not None and text.strip():
                    await self._run_cancellable(
                        cancel_event, self.cache.put, mode, cache_query, text
                    )

                artifact = Artifact(
                    kind="research",
                    label=f"{mode.upper()} — {target[:40]}",
                    uri=f"search://{mode}/{cache_key}",
                    metadata={"mode": mode, "query": target, "cache_hit": False},
                )
                return JobResult(
                    job_id=spec.job_id,
                    state=JobState.DONE,
                    outcome=Outcome.done(
                        voice_summary=_build_voice_summary(mode, target),
                        untrusted_payload=wrap_untrusted("web", text),
                        meta={
                            "mode": mode,
                            "query": target,
                            "cache_hit": False,
                            "backend_used": backend_used,
                        },
                    ),
                    artifacts=[artifact],
                    metrics={
                        "mode": mode,
                        "cache_hit": False,
                        "backend_used": backend_used,
                    },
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
