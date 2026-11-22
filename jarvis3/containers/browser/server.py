"""Isolated Playwright Chromium HTTP/RPC worker for Jarvis 3.0.

Runs exclusively inside the `browser-worker` Docker container and exposes a
minimal asynchronous JSON API consumed by `BrowserControlAdapter` on the host.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import os
import time
import unicodedata
from urllib.parse import urlparse
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException
from playwright.async_api import (
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)
from pydantic import BaseModel, Field

from selector_fallbacks import (
    is_known_search_host,
    resolve_extract_selectors,
    resolve_fill_selectors,
)

ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
SUPPORTED_INTENTS = frozenset(
    {"open_url", "navigate", "fill", "click", "extract_text", "read", "screenshot"}
)
INTERACTION_INTENTS = frozenset({"fill", "click"})
TERMINAL_STATES = frozenset({"done", "failed", "cancelled"})

BROWSER_PROFILE_DIR = os.environ.get("BROWSER_PROFILE_DIR", "/data/browser_profile")
BROWSER_HEADLESS = os.environ.get("BROWSER_HEADLESS", "true").strip().lower() not in {
    "0",
    "false",
    "no",
}
DEFAULT_TIMEOUT_S = 30.0
INTERACTION_TIMEOUT_S = 18.0
SELECTOR_TIMEOUT_MS = 6000
MAX_TIMEOUT_S = 300.0
MAX_TEXT_CHARS = 32_000
MAX_STORED_JOBS = 200

CAPTCHA_SIGNALS = (
    "google.com/sorry",
    "recaptcha",
    "hcaptcha",
    "cf-challenge",
    "verify you are human",
    "não sou um robô",
    "nao sou um robo",
    "unusual traffic",
    "tráfego incomum",
    "trafego incomum",
    # DuckDuckGo headless / datacenter bot wall (not a classic CAPTCHA widget).
    "home-error/418",
    "unexpected error. please try again",
)
SELECTOR_NOT_FOUND_SUMMARY = "Campo ou seletor não encontrado nesta página."
CAPTCHA_BLOCKED_SUMMARY = (
    "O site bloqueou o acesso com CAPTCHA / verificação anti-robô."
)


class UrlValidationError(ValueError):
    """Raised when a requested URL is malformed or uses a forbidden scheme."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


class SelectorNotFoundError(Exception):
    """Raised when a target input/button selector is not found within timeout."""


class CaptchaBlockedError(Exception):
    """Raised when the loaded page shows a CAPTCHA or anti-bot challenge."""


def validate_http_url(raw_url: str) -> str:
    """Validate that `raw_url` uses http:// or https:// with a valid host.

    Explicitly blocks dangerous schemes such as `file://` and `javascript:`.
    """
    cleaned = raw_url.strip()
    if not cleaned:
        raise UrlValidationError("MISSING_URL", "URL is required.")

    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if not scheme:
        raise UrlValidationError(
            "INVALID_URL",
            "URL must include an explicit http:// or https:// scheme.",
        )
    if scheme not in ALLOWED_URL_SCHEMES:
        raise UrlValidationError(
            "BLOCKED_URL_SCHEME",
            f"URL scheme '{scheme}:' is blocked; only http:// and https:// are allowed.",
        )
    if not parsed.netloc:
        raise UrlValidationError("INVALID_URL", "URL must include a valid host.")
    return cleaned


def normalize_ptbr_nfc(text: str) -> str:
    """Normalize text to Unicode NFC so PT-BR diacritics and ç are preserved."""
    return unicodedata.normalize("NFC", text)


def _detect_captcha(url: str, title: str, body_text: str) -> bool:
    """Detect clear CAPTCHA / anti-bot signals without attempting any bypass."""
    haystack = normalize_ptbr_nfc(f"{url}\n{title}\n{body_text}").lower()
    return any(signal in haystack for signal in CAPTCHA_SIGNALS)


def _effective_timeout_s(intent: str, requested_timeout_s: float | None) -> float:
    """Return the hard timeout for an intent, respecting smaller payload values."""
    default_hard = (
        INTERACTION_TIMEOUT_S if intent in INTERACTION_INTENTS else DEFAULT_TIMEOUT_S
    )
    if requested_timeout_s is None:
        return default_hard
    return min(default_hard, float(requested_timeout_s))


class StartJobRequest(BaseModel):
    job_id: str = Field(default="")
    intent: str
    url: str = Field(default="")
    selector: str = Field(default="")
    text: str = Field(default="")
    timeout_s: float | None = Field(default=None, gt=0.0, le=MAX_TIMEOUT_S)


@dataclass
class JobRecord:
    job_id: str
    intent: str
    state: str = "running"
    phase: str = "queued"
    message: str = "Job accepted"
    progress_pct: float = 0.0
    summary: str = ""
    url: str = ""
    title: str = ""
    text: str = ""
    screenshot_b64: str = ""
    error_code: str = ""
    created_at: float = field(default_factory=time.monotonic)
    task: asyncio.Task[None] | None = None


class BrowserSessionManager:
    """Owns a single persistent Chromium context serialized by an asyncio lock."""

    def __init__(self, profile_dir: str, *, headless: bool = True) -> None:
        self._profile_dir = profile_dir
        self._headless = headless
        self._playwright: Playwright | None = None
        self._context: BrowserContext | None = None
        self._lock = asyncio.Lock()

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    async def get_page(self) -> Page:
        """Return an active page in the persistent Chromium profile."""
        if self._playwright is None:
            self._playwright = await async_playwright().start()

        if self._context is None:
            os.makedirs(self._profile_dir, exist_ok=True)
            self._context = await self._playwright.chromium.launch_persistent_context(
                user_data_dir=self._profile_dir,
                headless=self._headless,
                locale="pt-BR",
                args=["--disable-dev-shm-usage"],
            )

        open_pages = [p for p in self._context.pages if not p.is_closed()]
        if open_pages:
            return open_pages[-1]
        return await self._context.new_page()

    async def close(self) -> None:
        """Gracefully close the persistent browser context and Playwright driver."""
        async with self._lock:
            if self._context is not None:
                try:
                    await self._context.close()
                except Exception:
                    pass
                self._context = None
            if self._playwright is not None:
                try:
                    await self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None


class JobStore:
    """In-memory registry of active and recently finished browser jobs."""

    def __init__(self) -> None:
        self._jobs: dict[str, JobRecord] = {}

    def active_count(self) -> int:
        return sum(1 for job in self._jobs.values() if job.state == "running")

    def get(self, job_id: str) -> JobRecord | None:
        return self._jobs.get(job_id)

    def add(self, record: JobRecord) -> None:
        self._jobs[record.job_id] = record
        self._prune()

    def running_jobs(self) -> list[JobRecord]:
        return [
            job
            for job in self._jobs.values()
            if job.state == "running"
            or (job.task is not None and not job.task.done())
        ]

    def all_running_tasks(self) -> list[asyncio.Task[None]]:
        return [
            job.task
            for job in self._jobs.values()
            if job.task is not None and not job.task.done()
        ]

    def _prune(self) -> None:
        if len(self._jobs) <= MAX_STORED_JOBS:
            return
        finished = sorted(
            (job for job in self._jobs.values() if job.state in TERMINAL_STATES),
            key=lambda j: j.created_at,
        )
        excess = len(self._jobs) - MAX_STORED_JOBS
        for job in finished[:excess]:
            self._jobs.pop(job.job_id, None)


session_manager = BrowserSessionManager(
    BROWSER_PROFILE_DIR,
    headless=BROWSER_HEADLESS,
)
job_store = JobStore()


async def _read_page_body_sample(page: Page, timeout_ms: int = 1000) -> str:
    """Safely read a bounded visible-text snippet for CAPTCHA detection."""
    try:
        raw_text = await page.locator("body").first.inner_text(timeout=timeout_ms)
        return normalize_ptbr_nfc(raw_text)[:4000]
    except Exception:
        return ""


async def _safe_page_title(page: Page) -> str:
    try:
        return await page.title()
    except Exception:
        return ""


def _is_non_fillable_error(exc: BaseException) -> bool:
    """True when Playwright resolved a node that cannot accept .fill()."""
    msg = str(exc).lower()
    return (
        "not an <input>" in msg
        or "not a textarea" in msg
        or "contenteditable" in msg
        or "not editable" in msg
    )


async def _fill_first_matching(
    page: Page,
    candidates: list[str],
    text: str,
    timeout_ms: int,
    *,
    submit_enter: bool = False,
    submit_timeout_ms: int = 10_000,
) -> str:
    """Try fill selectors sequentially within a single SELECTOR_TIMEOUT budget.

    Avoids comma-OR locators, which can match a wrapping <form role=search>
    before the real input/textarea. When ``submit_enter`` is set (search hosts),
    presses Enter on the filled locator so SPA search boxes actually navigate.
    """
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    last_exc: BaseException | None = None
    total = len(candidates)
    for index, candidate in enumerate(candidates):
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms < 150:
            break
        remaining_tries = total - index
        per_try = (
            remaining_ms
            if remaining_tries <= 1
            else min(remaining_ms, max(400, remaining_ms // remaining_tries))
        )
        try:
            locator = page.locator(candidate).first
            await locator.wait_for(state="visible", timeout=per_try)
            fill_budget = min(int((deadline - time.monotonic()) * 1000), 2000)
            if fill_budget < 150:
                break
            await locator.fill(text, timeout=fill_budget)
            if submit_enter:
                try:
                    await locator.press("Enter", timeout=min(submit_timeout_ms, 3000))
                    await page.wait_for_load_state(
                        "domcontentloaded",
                        timeout=submit_timeout_ms,
                    )
                except Exception:
                    pass
            return candidate
        except (PlaywrightTimeoutError, TimeoutError) as exc:
            last_exc = exc
            continue
        except Exception as exc:
            if _is_non_fillable_error(exc):
                last_exc = exc
                continue
            raise
    raise SelectorNotFoundError(SELECTOR_NOT_FOUND_SUMMARY) from last_exc


async def _execute_intent(
    job: JobRecord,
    req: StartJobRequest,
    effective_timeout_s: float,
) -> None:
    intent = req.intent.strip().lower()
    if intent not in SUPPORTED_INTENTS:
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = "UNSUPPORTED_INTENT"
        job.message = f"Unsupported intent: {req.intent!r}"
        job.summary = job.message
        return

    validated_url = ""
    if intent in {"open_url", "navigate"} or req.url.strip():
        validated_url = validate_http_url(req.url)

    selector = req.selector.strip()
    # click still requires an explicit selector; fill may use SEARCH_FILL_SELECTORS.
    if intent == "click" and not selector:
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = "MISSING_SELECTOR"
        job.message = f"Selector is required for intent '{intent}'."
        job.summary = job.message
        return

    timeout_ms = max(1000, int(effective_timeout_s * 1000))
    selector_timeout_ms = min(SELECTOR_TIMEOUT_MS, timeout_ms)

    job.phase = "waiting_browser_lock"
    job.message = "Waiting for isolated browser profile"
    job.progress_pct = 10.0

    async with session_manager.lock:
        job.phase = "initializing"
        job.message = "Preparing Chromium page"
        job.progress_pct = 25.0
        page = await session_manager.get_page()

        if validated_url:
            job.phase = "navigating"
            job.message = f"Navigating to {validated_url}"
            job.progress_pct = 45.0
            await page.goto(
                validated_url,
                wait_until="domcontentloaded",
                timeout=timeout_ms,
            )

        if intent in {"open_url", "navigate"}:
            job.phase = "reading_metadata"
            job.message = "Reading loaded page metadata"
            job.progress_pct = 85.0
            job.url = page.url
            job.title = await _safe_page_title(page)
            body_sample = await _read_page_body_sample(page)
            if _detect_captcha(job.url, job.title, body_sample):
                raise CaptchaBlockedError(CAPTCHA_BLOCKED_SUMMARY)
            job.summary = f"Opened {job.url}"

        elif intent == "fill":
            normalized_text = normalize_ptbr_nfc(req.text)
            candidates = resolve_fill_selectors(selector, page.url)
            display_selector = selector or (candidates[0] if candidates else "")
            job.phase = "filling"
            job.message = f"Filling selector '{display_selector}'"
            job.progress_pct = 70.0
            try:
                used_selector = await _fill_first_matching(
                    page,
                    candidates,
                    normalized_text,
                    selector_timeout_ms,
                    submit_enter=is_known_search_host(page.url),
                    submit_timeout_ms=min(timeout_ms, 10_000),
                )
            except SelectorNotFoundError:
                job.url = page.url
                job.title = await _safe_page_title(page)
                body_sample = await _read_page_body_sample(page)
                if _detect_captcha(job.url, job.title, body_sample):
                    raise CaptchaBlockedError(CAPTCHA_BLOCKED_SUMMARY)
                raise
            job.url = page.url
            job.title = await _safe_page_title(page)
            body_sample = await _read_page_body_sample(page)
            if _detect_captcha(job.url, job.title, body_sample):
                raise CaptchaBlockedError(CAPTCHA_BLOCKED_SUMMARY)
            job.text = normalized_text
            job.summary = (
                f"Filled '{used_selector}' with {len(normalized_text)} characters"
            )

        elif intent == "click":
            job.phase = "clicking"
            job.message = f"Clicking selector '{selector}'"
            job.progress_pct = 70.0
            try:
                locator = page.locator(selector).first
                await locator.wait_for(state="visible", timeout=selector_timeout_ms)
                await locator.click(timeout=selector_timeout_ms)
            except (PlaywrightTimeoutError, TimeoutError) as exc:
                job.url = page.url
                job.title = await _safe_page_title(page)
                raise SelectorNotFoundError(SELECTOR_NOT_FOUND_SUMMARY) from exc
            job.url = page.url
            job.title = await _safe_page_title(page)
            job.summary = f"Clicked '{selector}'"

        elif intent in {"extract_text", "read"}:
            job.phase = "extracting"
            job.message = "Extracting visible text from page"
            job.progress_pct = 75.0
            candidates = resolve_extract_selectors(selector, page.url)
            extracted = ""
            used_selector = candidates[-1] if candidates else "body"
            deadline = time.monotonic() + (timeout_ms / 1000.0)

            async def _try_extract(sel: str, wait_ms: int) -> str:
                loc = page.locator(sel).first
                if sel != "body":
                    await loc.wait_for(state="visible", timeout=wait_ms)
                raw = await loc.inner_text(timeout=wait_ms)
                return normalize_ptbr_nfc(raw).strip()

            for idx, cand in enumerate(candidates):
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms < 250:
                    break
                budget_ms = min(remaining_ms, 3000 if idx == 0 else 1500)
                try:
                    text_cand = await _try_extract(cand, budget_ms)
                except Exception:
                    continue
                if len(text_cand) > len(extracted):
                    extracted = text_cand
                    used_selector = cand
                if len(extracted) >= 40:
                    break

            # 1x short retry on body fallback for late-hydrated SERPs (e.g. Bing).
            if len(extracted) < 40:
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms > 900:
                    await asyncio.sleep(0.6)
                    for cand in (candidates[0], "body"):
                        rem = int((deadline - time.monotonic()) * 1000)
                        if rem < 250:
                            break
                        try:
                            text_cand = await _try_extract(cand, min(rem, 2000))
                        except Exception:
                            continue
                        if len(text_cand) > len(extracted):
                            extracted = text_cand
                            used_selector = cand
                        if len(extracted) >= 40:
                            break

            if len(extracted) > MAX_TEXT_CHARS:
                extracted = extracted[:MAX_TEXT_CHARS]
            job.url = page.url
            job.title = await _safe_page_title(page)
            if _detect_captcha(job.url, job.title, extracted):
                raise CaptchaBlockedError(CAPTCHA_BLOCKED_SUMMARY)
            job.text = extracted
            job.summary = (
                f"Extracted {len(extracted)} characters from '{used_selector}'"
            )

        elif intent == "screenshot":
            job.phase = "capturing"
            job.message = "Capturing screenshot"
            job.progress_pct = 75.0
            if selector:
                locator = page.locator(selector).first
                await locator.wait_for(state="visible", timeout=selector_timeout_ms)
                raw_png = await locator.screenshot(type="png", timeout=timeout_ms)
            else:
                raw_png = await page.screenshot(
                    type="png",
                    full_page=False,
                    timeout=timeout_ms,
                )
            job.url = page.url
            job.title = await _safe_page_title(page)
            job.screenshot_b64 = base64.b64encode(raw_png).decode("ascii")
            job.summary = f"Captured PNG screenshot ({len(raw_png)} bytes)"

    job.state = "done"
    job.phase = "done"
    job.message = job.summary or "Completed"
    job.progress_pct = 100.0
    job.error_code = ""


async def _run_job(job: JobRecord, req: StartJobRequest) -> None:
    effective_timeout_s = _effective_timeout_s(job.intent, req.timeout_s)
    try:
        await asyncio.wait_for(
            _execute_intent(job, req, effective_timeout_s),
            timeout=effective_timeout_s,
        )
    except asyncio.CancelledError:
        job.state = "cancelled"
        job.phase = "cancelled"
        job.progress_pct = 100.0
        job.error_code = "CANCELLED"
        job.message = "Job cancelled"
        job.summary = "Job cancelled by request"
        raise
    except UrlValidationError as exc:
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = exc.error_code
        job.message = str(exc)
        job.summary = str(exc)
    except CaptchaBlockedError:
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = "BROWSER_BLOCKED_CAPTCHA"
        job.message = CAPTCHA_BLOCKED_SUMMARY
        job.summary = CAPTCHA_BLOCKED_SUMMARY
    except SelectorNotFoundError:
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = "SELECTOR_NOT_FOUND"
        job.message = SELECTOR_NOT_FOUND_SUMMARY
        job.summary = SELECTOR_NOT_FOUND_SUMMARY
    except asyncio.TimeoutError:
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = "TIMEOUT"
        job.message = f"Job timed out after {effective_timeout_s:.1f}s"
        job.summary = job.message
    except Exception as exc:
        exc_name = type(exc).__name__
        job.state = "failed"
        job.phase = "failed"
        job.progress_pct = 100.0
        job.error_code = "TIMEOUT" if "Timeout" in exc_name else "BROWSER_ERROR"
        job.message = f"{exc_name}: {exc}"
        job.summary = job.message


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        yield
    finally:
        tasks = job_store.all_running_tasks()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await session_manager.close()


app = FastAPI(
    title="Jarvis 3.0 Browser Worker",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "healthy",
        "browser": "chromium",
        "active_jobs": job_store.active_count(),
    }


@app.post("/jobs/start", status_code=202)
async def start_job(req: StartJobRequest) -> dict[str, str]:
    job_id = req.job_id.strip() or uuid.uuid4().hex
    existing = job_store.get(job_id)
    if existing is not None and existing.state == "running":
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' is already running.",
        )

    record = JobRecord(
        job_id=job_id,
        intent=req.intent.strip().lower(),
        state="running",
        phase="queued",
        message="Job started",
        progress_pct=0.0,
    )
    job_store.add(record)
    record.task = asyncio.create_task(_run_job(record, req), name=f"browser-job-{job_id}")
    return {"job_id": job_id, "state": "running"}


@app.get("/jobs/{job_id}/status")
async def job_status(job_id: str) -> dict[str, Any]:
    record = job_store.get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    return {
        "job_id": record.job_id,
        "state": record.state,
        "phase": record.phase,
        "message": record.message,
        "progress_pct": float(record.progress_pct),
    }


@app.post("/jobs/cancel_all")
async def cancel_all_jobs() -> dict[str, Any]:
    cancelled: list[str] = []
    for record in job_store.running_jobs():
        record.phase = "cancelling"
        record.message = "Cancellation requested"
        if record.task is not None and not record.task.done():
            record.task.cancel()
        else:
            record.state = "cancelled"
            record.phase = "cancelled"
            record.progress_pct = 100.0
            record.error_code = "CANCELLED"
            record.summary = "Job cancelled by request"
        cancelled.append(record.job_id)

    return {
        "accepted": True,
        "cancelled": cancelled,
    }


@app.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict[str, Any]:
    record = job_store.get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")

    if record.state in TERMINAL_STATES:
        return {
            "job_id": record.job_id,
            "accepted": False,
            "message": f"Job already in terminal state '{record.state}'.",
        }

    record.phase = "cancelling"
    record.message = "Cancellation requested"
    if record.task is not None and not record.task.done():
        record.task.cancel()
    else:
        record.state = "cancelled"
        record.phase = "cancelled"
        record.progress_pct = 100.0
        record.error_code = "CANCELLED"
        record.summary = "Job cancelled by request"

    return {
        "job_id": record.job_id,
        "accepted": True,
        "message": "Cancellation requested",
    }


@app.get("/jobs/{job_id}/result")
async def job_result(job_id: str) -> dict[str, Any]:
    record = job_store.get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    if record.state == "running":
        raise HTTPException(
            status_code=409,
            detail=f"Job '{job_id}' is still running.",
        )
    return {
        "job_id": record.job_id,
        "state": record.state,
        "summary": record.summary,
        "url": record.url,
        "title": record.title,
        "text": record.text,
        "screenshot_b64": record.screenshot_b64,
        "error_code": record.error_code,
    }
