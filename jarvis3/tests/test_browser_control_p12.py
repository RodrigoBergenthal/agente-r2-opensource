"""Offline unit and JobRuntime integration tests for BrowserControlAdapter (P1.2)."""

from __future__ import annotations

import ast
import asyncio
import sys
import threading
import time
import unicodedata
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.browser_control import (
    BROWSER_COMMANDS,
    BrowserControlAdapter,
    BrowserRpcClient,
)
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.router import OrchestratorRouter


class FakeBrowserContainerTransport:
    """In-memory deterministic fake matching jarvis3/containers/browser/server.py."""

    def __init__(
        self,
        *,
        healthy: bool = True,
        down_error: Exception | None = None,
        polls_before_done: int = 1,
        hold_open: bool = False,
        job_delay_s: float = 0.0,
        force_error_code: str = "",
        fail_on_example_fill: bool = False,
    ) -> None:
        self.healthy = healthy
        self.down_error = down_error
        self.polls_before_done = polls_before_done
        self.hold_open = hold_open
        self.job_delay_s = job_delay_s
        self.force_error_code = force_error_code
        self.fail_on_example_fill = fail_on_example_fill

        self._lock = threading.Lock()
        self.requests: list[tuple[str, str, dict[str, Any] | None]] = []
        self.started_payloads: list[dict[str, Any]] = []
        self.cancelled_jobs: list[str] = []
        self.cancel_all_calls: int = 0
        self.jobs: dict[str, dict[str, Any]] = {}
        self.active_count = 0
        self.max_concurrent = 0
        self.started_event = threading.Event()

    def __call__(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        timeout_s: float,
    ) -> tuple[int, dict[str, Any]]:
        if self.down_error is not None:
            raise self.down_error

        with self._lock:
            self.requests.append((method, path, payload))

        if method == "GET" and path == "/health":
            if not self.healthy:
                return 200, {"status": "degraded", "browser": "chromium", "active_jobs": 0}
            return 200, {
                "status": "healthy",
                "browser": "chromium",
                "active_jobs": self.active_count,
            }

        if method == "POST" and path == "/jobs/start":
            assert payload is not None
            job_id = str(payload["job_id"])
            intent = str(payload["intent"])
            with self._lock:
                self.started_payloads.append(dict(payload))
                self.active_count += 1
                self.max_concurrent = max(self.max_concurrent, self.active_count)
                self.jobs[job_id] = {
                    "job_id": job_id,
                    "intent": intent,
                    "url": str(payload.get("url") or "https://example.com"),
                    "selector": str(payload.get("selector") or ""),
                    "text": str(payload.get("text") or ""),
                    "polls": 0,
                    "cancelled": False,
                    "finished": False,
                    "started_at": time.monotonic(),
                }
                self.started_event.set()
            return 202, {"job_id": job_id, "state": "running"}

        if method == "GET" and path.startswith("/jobs/") and path.endswith("/status"):
            job_id = path[len("/jobs/") : -len("/status")]
            with self._lock:
                job = self.jobs.get(job_id)
                if job is None:
                    return 404, {"detail": "job not found"}
                if job["cancelled"]:
                    return 200, {
                        "job_id": job_id,
                        "state": "cancelled",
                        "phase": "cancelled",
                        "message": "Cancelado pelo usuário.",
                        "progress_pct": 100.0,
                    }
                job["polls"] += 1
                elapsed = time.monotonic() - job["started_at"]
                ready = (
                    not self.hold_open
                    and job["polls"] > self.polls_before_done
                    and elapsed >= self.job_delay_s
                )
                if ready:
                    if not job["finished"]:
                        job["finished"] = True
                        self.active_count = max(0, self.active_count - 1)
                    err_code = self._job_error_code(job)
                    if err_code:
                        return 200, {
                            "job_id": job_id,
                            "state": "failed",
                            "phase": "failed",
                            "message": f"Falha ({err_code}).",
                            "progress_pct": 100.0,
                        }
                    return 200, {
                        "job_id": job_id,
                        "state": "done",
                        "phase": "done",
                        "message": f"Concluído ({job['intent']}).",
                        "progress_pct": 100.0,
                    }
                return 200, {
                    "job_id": job_id,
                    "state": "running",
                    "phase": job["intent"],
                    "message": f"Executando {job['intent']}...",
                    "progress_pct": 40.0,
                }

        if method == "POST" and path == "/jobs/cancel_all":
            with self._lock:
                self.cancel_all_calls += 1
                cancelled = 0
                for jid, job in self.jobs.items():
                    if not job["finished"]:
                        job["cancelled"] = True
                        job["finished"] = True
                        self.cancelled_jobs.append(jid)
                        cancelled += 1
                self.active_count = 0
            return 200, {"accepted": True, "cancelled": cancelled}

        if method == "POST" and path.startswith("/jobs/") and path.endswith("/cancel"):
            job_id = path[len("/jobs/") : -len("/cancel")]
            with self._lock:
                self.cancelled_jobs.append(job_id)
                job = self.jobs.get(job_id)
                if job is not None:
                    job["cancelled"] = True
                    if not job["finished"]:
                        job["finished"] = True
                        self.active_count = max(0, self.active_count - 1)
            return 200, {
                "job_id": job_id,
                "accepted": True,
                "message": "Cancelamento aceito.",
            }

        if method == "GET" and path.startswith("/jobs/") and path.endswith("/result"):
            job_id = path[len("/jobs/") : -len("/result")]
            with self._lock:
                job = self.jobs.get(job_id)
                if job is None:
                    return 404, {"detail": "job not found"}
                intent = job["intent"]
                url = job["url"]
                text_sent = job["text"]
                if job["cancelled"]:
                    return 200, {
                        "job_id": job_id,
                        "state": "cancelled",
                        "summary": "Cancelado.",
                        "url": url,
                        "title": "",
                        "text": "",
                        "screenshot_b64": "",
                        "error_code": "JOB_CANCELLED",
                    }
                err_code = self._job_error_code(job)
                if err_code:
                    return 200, {
                        "job_id": job_id,
                        "state": "failed",
                        "summary": f"Erro remoto: {err_code}",
                        "url": url,
                        "title": "Example Domain" if "example.com" in url else "Blocked",
                        "text": "",
                        "screenshot_b64": "",
                        "error_code": err_code,
                    }
                if intent == "screenshot":
                    return 200, {
                        "job_id": job_id,
                        "state": "done",
                        "summary": "Screenshot capturado com sucesso.",
                        "url": url,
                        "title": "Portal Exemplo",
                        "text": "",
                        "screenshot_b64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB",
                        "error_code": "",
                    }
                if intent in {"extract_text", "read"}:
                    return 200, {
                        "job_id": job_id,
                        "state": "done",
                        "summary": "Conteúdo da página extraído.",
                        "url": url,
                        "title": "Relatório pt-BR",
                        "text": "Resultado da análise de ação concluída com êxito.",
                        "screenshot_b64": "",
                        "error_code": "",
                    }
                if intent == "fill":
                    return 200, {
                        "job_id": job_id,
                        "state": "done",
                        "summary": f"Campo preenchido com '{text_sent}'.",
                        "url": url,
                        "title": "Formulário",
                        "text": f"Valor aplicado: {text_sent}",
                        "screenshot_b64": "",
                        "error_code": "",
                    }
                return 200, {
                    "job_id": job_id,
                    "state": "done",
                    "summary": f"Ação {intent} executada.",
                    "url": url,
                    "title": "Página Exemplo",
                    "text": f"OK {intent}",
                    "screenshot_b64": "",
                    "error_code": "",
                }

        return 404, {"detail": f"Unhandled route {method} {path}"}

    def _job_error_code(self, job: dict[str, Any]) -> str:
        if self.force_error_code:
            return self.force_error_code
        if (
            self.fail_on_example_fill
            and job["intent"] == "fill"
            and "example.com" in str(job.get("url") or "")
        ):
            return "SELECTOR_NOT_FOUND"
        return ""


def _make_runtime(
    transport: FakeBrowserContainerTransport,
    *,
    poll_interval_s: float = 0.01,
) -> tuple[JobRuntime, BrowserControlAdapter, EventBus]:
    client = BrowserRpcClient(
        base_url="http://127.0.0.1:8765",
        transport=transport,
    )
    adapter = BrowserControlAdapter(
        rpc_client=client,
        poll_interval_s=poll_interval_s,
    )
    registry = AdapterRegistry(
        {
            "version": 1,
            "core_adapters": {
                "browser_control": {
                    "enabled": True,
                    "transport": "container_rpc",
                    "resource_lock": "browser_profile",
                    "timeout_s": 30,
                }
            },
        }
    )
    registry.register_instance("browser_control", adapter)
    bus = EventBus()
    runtime = JobRuntime(registry, event_bus=bus)
    return runtime, adapter, bus


def test_healthcheck_degraded_when_container_down_and_healthy_when_up() -> None:
    async def _run() -> None:
        down_transport = FakeBrowserContainerTransport(
            down_error=urllib.error.URLError("Connection refused")
        )
        down_adapter = BrowserControlAdapter(
            rpc_client=BrowserRpcClient(
                base_url="http://127.0.0.1:8765",
                transport=down_transport,
            )
        )
        st_down = await down_adapter.healthcheck()
        assert st_down.status == "degraded"
        assert st_down.reason == "browser_container_unavailable"
        assert st_down.details["base_url"] == "http://127.0.0.1:8765"

        up_transport = FakeBrowserContainerTransport(healthy=True)
        up_adapter = BrowserControlAdapter(
            rpc_client=BrowserRpcClient(
                base_url="http://127.0.0.1:8765",
                transport=up_transport,
            )
        )
        st_up = await up_adapter.healthcheck()
        assert st_up.status == "healthy"
        assert st_up.is_healthy is True
        assert st_up.details["browser"] == "chromium"

    asyncio.run(_run())


def test_from_config_resolves_rpc_url_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BROWSER_RPC_URL", raising=False)
    default_adapter = BrowserControlAdapter.from_config({})
    assert default_adapter.rpc_client.base_url == "http://127.0.0.1:8765"

    explicit_adapter = BrowserControlAdapter.from_config(
        {"rpc_url": "http://127.0.0.1:9999/"}
    )
    assert explicit_adapter.rpc_client.base_url == "http://127.0.0.1:9999"

    monkeypatch.setenv("BROWSER_RPC_URL", "http://127.0.0.1:8888")
    env_adapter = BrowserControlAdapter.from_config(
        {"rpc_url": "${BROWSER_RPC_URL:-http://127.0.0.1:8765}"}
    )
    assert env_adapter.rpc_client.base_url == "http://127.0.0.1:8888"


def test_browser_flow_open_fill_ptbr_click_extract_and_screenshot_via_runtime() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(healthy=True, polls_before_done=1)
        runtime, _adapter, bus = _make_runtime(transport)
        events: list[BaseEvent] = []
        bus.subscribe(None, events.append)

        # 1. open_url
        h_open = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="open_url",
                prompt="Abrir exemplo",
                metadata={"command": "open_url", "url": "https://example.com"},
            )
        )
        r_open = await runtime.wait(h_open.job_id, timeout=5.0)
        assert r_open.state == JobState.DONE
        assert r_open.outcome.status == "done"
        assert "<<<UNTRUSTED source=browser>>>" in r_open.outcome.untrusted_payload
        assert r_open.artifacts and r_open.artifacts[0].kind == "browser_page"

        # 2. fill with decomposed NFD pt-BR text -> must arrive in NFC ("análise de ação")
        nfd_ptbr = unicodedata.normalize("NFD", "análise de ação")
        assert nfd_ptbr != unicodedata.normalize("NFC", "análise de ação")

        h_fill = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="fill",
                prompt="Preencher busca",
                metadata={
                    "command": "fill",
                    "selector": "input[name='q']",
                    "text": nfd_ptbr,
                },
            )
        )
        r_fill = await runtime.wait(h_fill.job_id, timeout=5.0)
        assert r_fill.state == JobState.DONE
        fill_payload = next(
            p for p in transport.started_payloads if p["intent"] == "fill"
        )
        assert fill_payload["text"] == "análise de ação"
        assert unicodedata.is_normalized("NFC", fill_payload["text"])
        assert "<<<UNTRUSTED source=browser>>>" in r_fill.outcome.untrusted_payload

        # 3. click
        h_click = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="click",
                prompt="Clicar pesquisar",
                metadata={"command": "click", "selector": "button[type='submit']"},
            )
        )
        r_click = await runtime.wait(h_click.job_id, timeout=5.0)
        assert r_click.state == JobState.DONE
        assert "<<<UNTRUSTED source=browser>>>" in r_click.outcome.untrusted_payload

        # 4. extract_text / read
        h_read = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="extract_text",
                prompt="Ler resultados",
                metadata={"command": "extract_text"},
            )
        )
        r_read = await runtime.wait(h_read.job_id, timeout=5.0)
        assert r_read.state == JobState.DONE
        assert "<<<UNTRUSTED source=browser>>>" in r_read.outcome.untrusted_payload
        assert "análise de ação" in r_read.outcome.untrusted_payload
        assert r_read.artifacts and r_read.artifacts[0].kind == "browser_page"

        # 5. screenshot -> Artifact(kind="screenshot")
        h_shot = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="screenshot",
                prompt="Capturar tela",
                metadata={"command": "screenshot"},
            )
        )
        r_shot = await runtime.wait(h_shot.job_id, timeout=5.0)
        assert r_shot.state == JobState.DONE
        assert r_shot.artifacts and r_shot.artifacts[0].kind == "screenshot"
        assert r_shot.artifacts[0].metadata.get("has_screenshot") is True

        assert any(ev.event_type == "job_progress" for ev in events)
        assert {"open_url", "navigate", "fill", "click", "extract_text", "read", "screenshot"} == BROWSER_COMMANDS

    asyncio.run(_run())


def test_start_job_returns_clear_failure_when_container_unreachable() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(
            down_error=ConnectionRefusedError("WinError 10061")
        )
        runtime, _adapter, _bus = _make_runtime(transport)

        handle = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="open_url",
                prompt="Abrir site",
                metadata={"command": "open_url", "url": "https://example.com"},
            )
        )
        result = await runtime.wait(handle.job_id, timeout=5.0)
        assert result.state == JobState.FAILED
        assert result.outcome.error_code == "BROWSER_CONTAINER_UNAVAILABLE"
        assert "docker compose" in result.outcome.voice_summary
        assert "up -d" in result.outcome.voice_summary

    asyncio.run(_run())


def test_cancel_mid_job_via_runtime() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(healthy=True, hold_open=True)
        runtime, _adapter, _bus = _make_runtime(transport, poll_interval_s=0.02)

        handle = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="open_url",
                prompt="Abrir página lenta",
                metadata={"command": "open_url", "url": "https://slow.example.com"},
            )
        )
        # Wait until start_job reaches the container transport
        deadline = time.monotonic() + 2.0
        while not transport.started_event.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert transport.started_event.is_set()

        acks = await runtime.cancel(handle.job_id, reason="user_voice")
        assert len(acks) == 1
        assert acks[0].accepted is True

        res = await runtime.wait(handle.job_id, timeout=5.0)
        assert res.state == JobState.CANCELLED
        assert handle.job_id in transport.cancelled_jobs

    asyncio.run(_run())


def test_browser_profile_lock_serializes_concurrent_jobs() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(
            healthy=True,
            polls_before_done=1,
            job_delay_s=0.12,
        )
        runtime, _adapter, _bus = _make_runtime(transport, poll_interval_s=0.01)

        spec1 = JobSpec(
            team="browser_control",
            intent="open_url",
            prompt="Job 1",
            metadata={"command": "open_url", "url": "https://one.example.com"},
        )
        spec2 = JobSpec(
            team="browser_control",
            intent="read",
            prompt="Job 2",
            metadata={"command": "read"},
        )

        h1 = await runtime.start(spec1)
        h2 = await runtime.start(spec2)

        r1, r2 = await asyncio.gather(
            runtime.wait(h1.job_id, timeout=5.0),
            runtime.wait(h2.job_id, timeout=5.0),
        )
        assert r1.state == JobState.DONE
        assert r2.state == JobState.DONE
        assert "browser_profile" in spec1.resource_locks
        assert "browser_profile" in spec2.resource_locks
        assert transport.max_concurrent == 1

    asyncio.run(_run())


def test_playwright_is_never_imported_in_browser_control_adapter() -> None:
    adapter_dir = (
        Path(__file__).resolve().parents[1] / "adapters" / "browser_control"
    )
    py_files = sorted(
        p for p in adapter_dir.rglob("*.py") if "__pycache__" not in p.parts
    )
    assert py_files, "Expected Python files in jarvis3/adapters/browser_control/"

    violations: list[str] = []
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "playwright" in alias.name.lower().split("."):
                        violations.append(f"{path.name}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").lower()
                if "playwright" in mod.split("."):
                    violations.append(f"{path.name}:{node.lineno} imports from {node.module}")
                for alias in node.names:
                    if alias.name.lower() == "playwright":
                        violations.append(f"{path.name}:{node.lineno} imports {alias.name}")

    assert not violations, f"Forbidden playwright imports found: {violations}"
    assert "playwright" not in sys.modules


def test_example_com_fill_returns_selector_not_found_fast_and_caps_timeout() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(
            healthy=True,
            polls_before_done=1,
            fail_on_example_fill=True,
        )
        runtime, _adapter, _bus = _make_runtime(transport, poll_interval_s=0.01)

        t0 = time.monotonic()
        handle = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="fill",
                prompt="Buscar no example.com",
                timeout_s=60.0,
                metadata={
                    "command": "fill",
                    "url": "https://example.com",
                    "selector": "input[name='q']",
                    "text": "jarvis",
                },
            )
        )
        result = await runtime.wait(handle.job_id, timeout=5.0)
        elapsed = time.monotonic() - t0

        assert elapsed < 10.0
        assert result.state == JobState.FAILED
        assert result.outcome.status == "failed"
        assert result.outcome.error_code == "SELECTOR_NOT_FOUND"
        assert result.outcome.recoverable is True
        assert result.outcome.meta.get("reason") == "selector_not_found"
        assert "não tem campo de busca" in result.outcome.voice_summary.lower()
        assert transport.started_payloads[-1]["timeout_s"] == 20.0

    asyncio.run(_run())


def test_browser_blocked_captcha_returns_structured_recoverable_failure() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(
            healthy=True,
            polls_before_done=1,
            force_error_code="BROWSER_BLOCKED_CAPTCHA",
        )
        runtime, _adapter, _bus = _make_runtime(transport, poll_interval_s=0.01)

        handle = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="open_url",
                prompt="Abrir página protegida",
                metadata={"command": "open_url", "url": "https://protected.example.com"},
            )
        )
        result = await runtime.wait(handle.job_id, timeout=5.0)

        assert result.state == JobState.FAILED
        assert result.outcome.status == "failed"
        assert result.outcome.error_code == "BROWSER_BLOCKED_CAPTCHA"
        assert result.outcome.recoverable is True
        assert result.outcome.meta.get("reason") == "browser_blocked_captcha"
        assert "captcha" in result.outcome.voice_summary.lower()
        # P1.2d: neutral wording — never blame the user / mention bypassing.
        assert "contornar" not in result.outcome.voice_summary.lower()
        assert "não consigo ler os resultados" in result.outcome.voice_summary.lower()
        assert "bing" in result.outcome.voice_summary.lower()

    asyncio.run(_run())


def test_ddg_captcha_summary_names_duckduckgo_and_narrator_passes_clean() -> None:
    from jarvis3.adapters.browser_control.adapter import _captcha_blocked_summary

    summary = _captcha_blocked_summary("https://duckduckgo.com/?q=an%C3%A1lise+de+a%C3%A7%C3%A3o")
    low = summary.lower()
    assert low.startswith("o duckduckgo bloqueou")
    assert "captcha" in low and "anti-bot" in low
    assert "não consigo ler os resultados" in low
    assert "bing" in low and "pesquisa web" in low
    for banned in ("contornar", "você não vai", "voce nao vai", "burlar", "recus"):
        assert banned not in low

    nudge = Narrator._format_job_nudge(
        "job-ddg-1",
        state=JobState.FAILED,
        event_type="job_failed",
        summary=summary,
    )
    assert nudge == summary  # no noisy "Falhou:" prefix

    generic = _captcha_blocked_summary("https://www.protected.example.com/")
    assert generic.lower().startswith("o site protected.example.com bloqueou")
    assert "contornar" not in generic.lower()


def test_prompts_forbid_blaming_user_on_captcha_and_require_trying_ddg() -> None:
    from jarvis3.config.prompts import build_tool_declarations, load_system_prompt

    prompt = load_system_prompt().lower()
    assert "sempre tente primeiro" in prompt
    assert "não vai contornar" in prompt  # appears only inside the prohibition
    assert "nunca** diga ou insinue" in prompt
    assert "bing.com/search?q=" in prompt

    browser = next(d for d in build_tool_declarations() if d["name"] == "browser_control")
    desc = browser["description"].lower()
    assert "tente abrir" in desc
    assert "nunca diga que o usuário recusou" in desc


def test_router_cancel_all_phrases_and_job_cancel_all_clears_browser_queue_and_lock() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(healthy=True, hold_open=True)
        runtime, _adapter, bus = _make_runtime(transport, poll_interval_s=0.02)
        narrator = Narrator(event_bus=bus, job_runtime=runtime)
        router = OrchestratorRouter(job_runtime=runtime, narrator=narrator)

        for phrase in ("para todas", "cancela todas", "para tudo", "limpa a fila"):
            action = router.classify_utterance(phrase)
            assert action.kind == "cancel_job", f"Expected cancel_job for {phrase!r}"
            assert action.cancel_target == "all", f"Expected target='all' for {phrase!r}"

        # Start one RUNNING job and one QUEUED job competing for browser_profile lock
        out1 = await router.dispatch_tool_call(
            "browser_control",
            {"command": "open_url", "url": "https://slow.example.com"},
        )
        assert out1.status == "started"
        job1_id = out1.meta["job_id"]

        deadline = time.monotonic() + 2.0
        while not transport.started_event.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert transport.started_event.is_set()

        out2 = await router.dispatch_tool_call(
            "browser_control",
            {"command": "fill", "selector": "input[name='q']", "text": "teste"},
        )
        assert out2.status == "started"
        job2_id = out2.meta["job_id"]
        assert runtime.status(job2_id)[0].state == JobState.QUEUED

        # Cancel all via router tool call
        cancel_out = await router.dispatch_tool_call(
            "job_cancel",
            {"target": "all", "reason": "user_voice"},
        )
        assert cancel_out.status == "done"
        assert transport.cancel_all_calls >= 1

        r1 = await runtime.wait(job1_id, timeout=5.0)
        r2 = await runtime.wait(job2_id, timeout=5.0)
        assert r1.state == JobState.CANCELLED
        assert r2.state == JobState.CANCELLED

        # Lock must be released so a new browser_control job runs immediately
        transport.hold_open = False
        transport.polls_before_done = 1
        out3 = await router.dispatch_tool_call(
            "browser_control",
            {"command": "open_url", "url": "https://duckduckgo.com"},
        )
        assert out3.status == "started"
        r3 = await runtime.wait(out3.meta["job_id"], timeout=5.0)
        assert r3.state == JobState.DONE

    asyncio.run(_run())


def test_new_open_url_cancels_previous_pending_browser_control_jobs() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(healthy=True, hold_open=True)
        runtime, _adapter, bus = _make_runtime(transport, poll_interval_s=0.02)
        narrator = Narrator(event_bus=bus, job_runtime=runtime)
        router = OrchestratorRouter(job_runtime=runtime, narrator=narrator)

        out1 = await router.dispatch_tool_call(
            "browser_control",
            {"command": "open_url", "url": "https://first.example.com"},
        )
        job1_id = out1.meta["job_id"]

        deadline = time.monotonic() + 2.0
        while not transport.started_event.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert transport.started_event.is_set()

        out2 = await router.dispatch_tool_call(
            "browser_control",
            {"command": "fill", "selector": "input", "text": "preso na fila"},
        )
        job2_id = out2.meta["job_id"]
        assert runtime.status(job2_id)[0].state == JobState.QUEUED

        # Allow the new open_url to complete once previous jobs are superseded
        transport.hold_open = False
        transport.polls_before_done = 1
        out3 = await router.dispatch_tool_call(
            "browser_control",
            {"command": "open_url", "url": "https://duckduckgo.com/?q=jarvis"},
        )
        assert out3.status == "started"
        job3_id = out3.meta["job_id"]

        r1 = await runtime.wait(job1_id, timeout=5.0)
        r2 = await runtime.wait(job2_id, timeout=5.0)
        r3 = await runtime.wait(job3_id, timeout=5.0)
        assert r1.state == JobState.CANCELLED
        assert r2.state == JobState.CANCELLED
        assert r3.state == JobState.DONE

    asyncio.run(_run())


def test_narrator_status_answer_for_queued_browser_job_is_truthful() -> None:
    async def _run() -> None:
        transport = FakeBrowserContainerTransport(healthy=True, hold_open=True)
        runtime, _adapter, bus = _make_runtime(transport, poll_interval_s=0.02)
        narrator = Narrator(event_bus=bus, job_runtime=runtime)

        h1 = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="open_url",
                prompt="Abrir página",
                metadata={"command": "open_url", "url": "https://slow.example.com"},
            )
        )
        deadline = time.monotonic() + 2.0
        while not transport.started_event.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert transport.started_event.is_set()

        h2 = await runtime.start(
            JobSpec(
                team="browser_control",
                intent="fill",
                prompt="Preencher campo de busca",
                metadata={"command": "fill", "selector": "input", "text": "jarvis"},
            )
        )
        # Simulate a potentially misleading last_message on the queued snapshot
        runtime._jobs[h2.job_id].snapshot.last_message = "Preenchendo campo de busca..."
        assert runtime.status(h2.job_id)[0].state == JobState.QUEUED

        answer = narrator.format_status_answer()
        lower = answer.lower()
        assert "na fila" in lower
        assert "aguardando o navegador" in lower
        assert "preenchendo" not in lower

        await runtime.cancel(target="all", reason="test_cleanup")
        await runtime.wait(h1.job_id, timeout=5.0)
        await runtime.wait(h2.job_id, timeout=5.0)

    asyncio.run(_run())


def _load_selector_fallbacks():
    """Import container-local pure module without pulling Playwright into host tests."""
    import importlib.util

    path = (
        Path(__file__).resolve().parents[1]
        / "containers"
        / "browser"
        / "selector_fallbacks.py"
    )
    spec = importlib.util.spec_from_file_location("jarvis3_browser_selector_fallbacks", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_resolve_fill_selectors_broadens_on_ddg_and_empty_selector() -> None:
    mod = _load_selector_fallbacks()
    resolve = mod.resolve_fill_selectors
    fallbacks = list(mod.SEARCH_FILL_SELECTORS)

    assert "#searchbox_input" in fallbacks
    assert "textarea[name=q]" in fallbacks
    assert "input[name=q]" in fallbacks

    # Empty selector → full fallback list
    assert resolve("") == fallbacks
    assert resolve("  ") == fallbacks

    # Explicit form selector on non-search page stays narrow
    assert resolve("input[name=custname]", "https://httpbin.org/forms/post") == [
        "input[name=custname]"
    ]

    # DDG: modern searchbox first (stale name=q must NOT win over #searchbox_input)
    ddg = resolve("input[name=q]", "https://duckduckgo.com/")
    assert ddg[0] == "#searchbox_input"
    assert "textarea[name=q]" in ddg
    assert "input[name=q]" in ddg
    assert ddg == fallbacks

    # Custom non-fallback selector on DDG is still tried first
    custom = resolve("#my-custom-box", "https://duckduckgo.com/")
    assert custom[0] == "#my-custom-box"
    assert custom[1:] == fallbacks

    # aria fallbacks must target input/textarea (not wrapping forms)
    for sel in fallbacks:
        if "aria-label" in sel:
            assert sel.startswith("input[") or sel.startswith("textarea[")

    assert mod.is_known_search_host("https://www.duckduckgo.com/?q=x") is True
    assert mod.is_known_search_host("https://example.com") is False


def test_browser_prompts_prefer_ddg_query_url_over_fill() -> None:
    from jarvis3.config.prompts import build_tool_declarations, load_system_prompt

    prompt = load_system_prompt().lower()
    assert "duckduckgo.com/?q=" in prompt
    assert "extract_text" in prompt
    # Prefer ?q= navigation; avoid fill on DDG marketing landing
    assert "fill" in prompt and ("não" in prompt or "nao" in prompt)

    browser = next(d for d in build_tool_declarations() if d["name"] == "browser_control")
    desc = browser["description"].lower()
    assert "duckduckgo.com/?q=" in desc or "bing.com/search?q=" in desc
    assert "extract_text" in desc
    assert "#searchbox_input" in desc or "textarea[name=q]" in desc


def test_resolve_extract_selectors_prioritizes_bing_results_and_body_fallback() -> None:
    mod = _load_selector_fallbacks()
    resolve = mod.resolve_extract_selectors

    # Bing SERP: #b_results first even when caller asks for generic "main" or ""
    bing_default = resolve("", "https://www.bing.com/search?q=an%C3%A1lise+de+a%C3%A7%C3%A3o")
    assert bing_default[0] == "#b_results"
    assert bing_default[-1] == "body"

    bing_main = resolve("main", "https://www.bing.com/search?q=an%C3%A1lise+de+a%C3%A7%C3%A3o")
    assert bing_main[0] == "#b_results"
    assert "main" in bing_main
    assert bing_main[-1] == "body"

    # Non-SERP page with explicit selector still falls back to body
    generic = resolve("article", "https://example.com/")
    assert generic == ["article", "body"]


def test_narrator_nudge_selector_not_found_is_clean_and_browser_read_includes_serp() -> None:
    # 1) SELECTOR_NOT_FOUND nudge: clean message, zero mention of QUEUED/fila
    nudge_fail = Narrator._format_job_nudge(
        "job-sel-1",
        state=JobState.FAILED,
        event_type="job_failed",
        summary="Esta página não tem campo de busca ou o seletor não foi encontrado.",
    )
    low_fail = nudge_fail.lower()
    assert "não tem campo de busca" in low_fail
    assert not low_fail.startswith("falhou:")
    assert "queued" not in low_fail
    assert "fila" not in low_fail
    assert "aguardando" not in low_fail

    # 2) Browser extract_text/read done: forwards capped UNTRUSTED SERP results on 1st nudge
    serp_untrusted = (
        "<<<UNTRUSTED source=browser>>>\n"
        "Title: análise de ação - Bing\n"
        "URL: https://www.bing.com/search?q=analise+de+acao\n"
        "InfoMoney - Guia de análise de ações | Suno Research | Modalmais\n"
        "<<<END_UNTRUSTED>>>"
    )
    nudge_ok = Narrator._format_job_nudge(
        "job-bing-1",
        state=JobState.DONE,
        event_type="job_done",
        summary="Conteúdo lido em bing.com.",
        untrusted_payload=serp_untrusted,
    )
    assert "InfoMoney" in nudge_ok
    assert "Suno Research" in nudge_ok
    assert "<<<UNTRUSTED source=browser>>>" in nudge_ok
