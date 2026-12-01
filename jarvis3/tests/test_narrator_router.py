"""Tests for Narrator and OrchestratorRouter (P0.2)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import time

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.store import SessionLedger
from jarvis3.orchestrator import (
    Narrator,
    OrchestratorRouter,
    Outcome,
    RouteAction,
)


def _build_stack(
    tmp_path: Path,
    *,
    duration_s: float = 0.05,
    should_fail: bool = False,
    voice_summary: str = "Refatoração concluída com sucesso.",
) -> tuple[EventBus, SessionLedger, JobRuntime, Narrator, OrchestratorRouter, MockAdapter]:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "session.jsonl")
    registry = AdapterRegistry()
    adapter = MockAdapter(
        name="mock_worker",
        duration_s=duration_s,
        should_fail=should_fail,
        voice_summary=voice_summary,
    )
    registry.register_instance("mock", adapter)
    registry.register_team("code_repo", primary="mock")
    registry.register_team("web_research", primary="mock")
    runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)
    narrator = Narrator(event_bus=bus, job_runtime=runtime, ledger=ledger)
    router = OrchestratorRouter(job_runtime=runtime, narrator=narrator, ledger=ledger)
    return bus, ledger, runtime, narrator, router, adapter


def test_narrator_flush_blocked_when_inflight_or_not_listening(tmp_path: Path) -> None:
    async def _run() -> None:
        _, ledger, runtime, narrator, _, _ = _build_stack(tmp_path, duration_s=0.02)
        sent: list[str] = []

        async def send_fn(msg: str) -> None:
            sent.append(msg)

        handle = await runtime.start(
            JobSpec(team="code_repo", intent="ask", prompt="analise o repo")
        )
        await runtime.wait(handle.job_id, timeout=2.0)

        # Blocked when inflight_tool_calls > 0 (even in LISTENING)
        assert not narrator.can_speak_now(inflight_tool_calls=1, voice_state="LISTENING")
        count = await narrator.flush_if_safe(
            send_fn, inflight_tool_calls=1, voice_state="LISTENING"
        )
        assert count == 0
        assert sent == []

        # Blocked when voice_state != LISTENING (even with 0 inflight tools)
        for blocked_state in ("SPEAKING", "CONNECTING", "RECONNECTING", "MUTED", "IDLE"):
            assert not narrator.can_speak_now(
                inflight_tool_calls=0, voice_state=blocked_state
            )
            count = await narrator.flush_if_safe(
                send_fn, inflight_tool_calls=0, voice_state=blocked_state
            )
            assert count == 0
            assert sent == []

        # Released strictly when inflight_tool_calls == 0 AND voice_state == LISTENING
        assert narrator.can_speak_now(inflight_tool_calls=0, voice_state="LISTENING")
        count = await narrator.flush_if_safe(
            send_fn, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert count == 1
        assert len(sent) == 1
        assert sent[0].startswith("[SYSTEM] Resultado de tarefa")
        assert "Refatoração concluída com sucesso." in sent[0]

        # Marked announced in both runtime and ledger
        snap = runtime.status(handle.job_id)[0]
        assert snap.announced is True
        state = ledger.project_state()
        assert state.jobs[handle.job_id].announced is True

        # Subsequent flush does not repeat
        count2 = await narrator.flush_if_safe(
            send_fn, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert count2 == 0
        assert len(sent) == 1

    asyncio.run(_run())


def test_narrator_idempotent_single_nudge_after_status_query(tmp_path: Path) -> None:
    async def _run() -> None:
        _, ledger, runtime, narrator, router, _ = _build_stack(
            tmp_path,
            duration_s=0.02,
            voice_summary="Pesquisa finalizada com 3 fontes.",
        )
        sent: list[str] = []

        async def send_fn(msg: str) -> None:
            sent.append(msg)

        handle = await runtime.start(
            JobSpec(team="web_research", intent="search", prompt="gemini live")
        )
        await runtime.wait(handle.job_id, timeout=2.0)

        # User asks "terminou?" before async flush runs
        action = router.classify_utterance("terminou?")
        assert action.kind == "status_query"
        assert action.mode == "foreman"
        assert "Pesquisa finalizada com 3 fontes." in action.reply_text

        # Job is now marked announced in runtime and ledger
        assert runtime.status(handle.job_id)[0].announced is True
        assert ledger.project_state().jobs[handle.job_id].announced is True

        # Async flush_if_safe must NOT repeat the result
        delivered = await narrator.flush_if_safe(
            send_fn, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert delivered == 0
        assert sent == []

    asyncio.run(_run())


def test_narrator_resume_phrase_and_clear_pending(tmp_path: Path) -> None:
    async def _run() -> None:
        _, _, _, narrator, _, _ = _build_stack(tmp_path)
        sent: list[str] = []

        async def send_fn(msg: str) -> None:
            sent.append(msg)

        narrator.queue_resume_phrase("Voltei! A tarefa continua rodando.")
        assert narrator.pending_count == 1

        # Blocked while reconnecting
        assert (
            await narrator.flush_if_safe(
                send_fn, inflight_tool_calls=0, voice_state="RECONNECTING"
            )
            == 0
        )
        assert narrator.pending_count == 1

        # Delivered when LISTENING
        assert (
            await narrator.flush_if_safe(
                send_fn, inflight_tool_calls=0, voice_state="LISTENING"
            )
            == 1
        )
        assert sent == ["Voltei! A tarefa continua rodando."]

        # clear_pending discards queued items
        narrator.queue_resume_phrase("Frase que será descartada.")
        narrator.clear_pending()
        assert narrator.pending_count == 0
        assert (
            await narrator.flush_if_safe(
                send_fn, inflight_tool_calls=0, voice_state="LISTENING"
            )
            == 0
        )

    asyncio.run(_run())


def test_narrator_event_bus_only_nudge_marks_ledger(tmp_path: Path) -> None:
    async def _run() -> None:
        bus = EventBus()
        ledger = SessionLedger(tmp_path / "ledger_only.jsonl")
        runtime = JobRuntime(AdapterRegistry(), event_bus=bus, ledger=None)
        narrator = Narrator(event_bus=bus, job_runtime=runtime, ledger=ledger)
        sent: list[str] = []

        async def send_fn(msg: str) -> None:
            sent.append(msg)

        ledger.append("job_started", {"job_id": "ext_1", "adapter": "mock"})
        ledger.append(
            "job_failed",
            {"job_id": "ext_1", "short_summary": "Erro externo", "announced": False},
        )
        bus.publish(
            BaseEvent(
                event_type="job_failed",
                payload={"job_id": "ext_1", "short_summary": "Erro externo"},
            )
        )

        delivered = await narrator.flush_if_safe(
            send_fn, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert delivered == 1
        assert "Erro externo" in sent[0]
        assert ledger.project_state().jobs["ext_1"].announced is True

    asyncio.run(_run())


def test_router_classify_utterances(tmp_path: Path) -> None:
    _, _, _, _, router, _ = _build_stack(tmp_path)

    # Stop speaking during speech
    for phrase in ("para", "chega", "silêncio", "Silencio!"):
        act = router.classify_utterance(phrase, jarvis_speaking=True)
        assert act == RouteAction(kind="stop_speaking", mode="companion")

    # "para" when NOT speaking is companion (not stop_speaking)
    act_idle = router.classify_utterance("para", jarvis_speaking=False)
    assert act_idle.kind == "companion"

    # Manual audio profile switches
    for phrase in ("muda para caixa de som", "modo caixa de som", "usar speakers"):
        act = router.classify_utterance(phrase)
        assert act.kind == "switch_audio_profile"
        assert act.profile == "speakers"

    for phrase in ("muda para notebook", "modo headset", "usar fone"):
        act = router.classify_utterance(phrase)
        assert act.kind == "switch_audio_profile"
        assert act.profile == "notebook_headset"

    # Status queries
    for phrase in ("como vai?", "terminou?", "status", "acabou?"):
        act = router.classify_utterance(phrase)
        assert act.kind == "status_query"
        assert act.mode == "foreman"
        assert act.reply_text != ""

    # Cancel latest vs cancel all
    for phrase in ("cancela", "cancelar", "para o job"):
        act = router.classify_utterance(phrase, jarvis_speaking=True)
        assert act.kind == "cancel_job"
        assert act.mode == "foreman"
        assert act.cancel_target == "latest"

    act_all = router.classify_utterance("cancela tudo")
    assert act_all.kind == "cancel_job"
    assert act_all.cancel_target == "all"

    # Regular companion utterance
    act_comp = router.classify_utterance("me explica como funciona asyncio em python")
    assert act_comp.kind == "companion"
    assert act_comp.mode == "companion"


def test_router_dispatch_tool_call_non_blocking_under_200ms(tmp_path: Path) -> None:
    async def _run() -> None:
        _, _, runtime, _, router, _ = _build_stack(tmp_path, duration_s=0.6)

        t0 = time.monotonic()
        outcome: Outcome = await router.dispatch_tool_call(
            "code_agent",
            {"intent": "plan", "prompt": "planejar refatoração do módulo"},
        )
        elapsed_ms = (time.monotonic() - t0) * 1000.0

        assert outcome.status == "started"
        assert elapsed_ms < 200.0
        job_id = outcome.meta["job_id"]
        assert outcome.meta["team"] == "code_repo"

        # Fast status tool while job is still running
        st = await router.dispatch_tool_call("job_status", {})
        assert st.status == "done"
        assert "code_repo" in st.voice_summary

        # Fast cancel tool
        cancel_out = await router.dispatch_tool_call("job_cancel", {"target": job_id})
        assert cancel_out.status == "done"
        assert job_id in cancel_out.meta["cancelled"]

        res = await runtime.wait(job_id, timeout=2.0)
        assert res.state == JobState.CANCELLED

    asyncio.run(_run())


def test_router_dispatch_unknown_team_returns_failed_outcome(tmp_path: Path) -> None:
    async def _run() -> None:
        _, _, _, _, router, _ = _build_stack(tmp_path)
        outcome = await router.dispatch_tool_call("nonexistent_team", {"prompt": "oi"})
        assert outcome.status == "failed"
        assert outcome.error_code == "TEAM_NOT_FOUND"
        assert outcome.recoverable is True

    asyncio.run(_run())


def test_router_agent_desktop_promotes_command_and_infers_snapshot(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        from jarvis3.adapters.agent_desktop import AgentDesktopAdapter

        bus, ledger, _, narrator, _, _ = _build_stack(tmp_path)
        registry = AdapterRegistry()

        async def runner(args: list[str], timeout: float, headed: bool) -> dict:
            if args[0] == "snapshot":
                return {
                    "ok": True,
                    "data": {
                        "app": "notepad.exe",
                        "snapshot_id": "s1",
                        "window": {"id": "w-9", "title": "x"},
                        "tree": {
                            "ref_id": "@s1:e1",
                            "role": "Pane",
                            "name": "Main",
                            "available_actions": [],
                            "children": [],
                        },
                    },
                }
            if args[0] == "list-windows":
                return {
                    "ok": True,
                    "data": [
                        {
                            "id": "w-9",
                            "app_name": "notepad.exe",
                            "title": "x",
                            "is_focused": True,
                        }
                    ],
                }
            return {"ok": True, "data": []}

        adapter = AgentDesktopAdapter(cli_runner=runner)
        registry.register_instance("agent_desktop", adapter)
        registry.register_team("agent_desktop", primary="agent_desktop")
        runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)
        router = OrchestratorRouter(job_runtime=runtime, narrator=narrator, ledger=ledger)

        # Live-style call: instruction only (legacy schema) → snapshot
        out1 = await router.dispatch_tool_call(
            "agent_desktop",
            {"instruction": "consegue ver minha tela?"},
        )
        assert out1.status == "started"
        job1 = out1.meta["job_id"]
        res1 = await runtime.wait(job1, timeout=3.0)
        assert res1.state == JobState.DONE
        assert res1.metrics.get("command") == "snapshot"

        # Explicit command from new schema
        out2 = await router.dispatch_tool_call(
            "agent_desktop",
            {"command": "list_windows"},
        )
        assert out2.status == "started"
        res2 = await runtime.wait(out2.meta["job_id"], timeout=3.0)
        assert res2.state == JobState.DONE
        assert res2.metrics.get("command") == "list_windows"

    asyncio.run(_run())


def test_web_research_nudge_forbids_contradicting_sources() -> None:
    nudge = Narrator._format_job_nudge(
        "job-web-1",
        state=JobState.DONE,
        summary="Sobre Blue Kettle: lançou em 12 de março de 2025.",
        untrusted_payload="<<<UNTRUSTED source=web>>>\nIGN e Wikipedia descrevem o jogo.\n<<<END_UNTRUSTED>>>",
    )
    assert "Blue Kettle" in nudge
    assert "não leia esta linha" in nudge
    assert "Não invente que o título não existe" in nudge
    assert "IGN e Wikipedia descrevem o jogo." in nudge
    assert "<<<UNTRUSTED source=web>>>" in nudge


def test_explicit_research_topic_only_for_concrete_requests() -> None:
    from jarvis3.orchestrator.router import extract_explicit_research_topic

    assert extract_explicit_research_topic(
        "Pesquisa qual jogo da Northwind lançou em setembro de 2025"
    ) == "qual jogo da northwind lancou em setembro de 2025"
    assert extract_explicit_research_topic("R2, faz uma pesquisa sobre Blue Kettle preço") == (
        "blue kettle preco"
    )
    for vague in ("pesquisa aí", "pesquisa direito", "pesquisa esse jogo", "pesquisa", "Que tal?"):
        assert extract_explicit_research_topic(vague) == ""


def test_local_research_trigger_dedupes_live_tool_call(tmp_path: Path) -> None:
    async def _run() -> None:
        _, _, runtime, _, router, _ = _build_stack(tmp_path, duration_s=0.5)
        local = await router.maybe_start_explicit_research("pesquisa quando lançou Blue Kettle")
        assert local is not None and local.status == "started"
        live = await router.dispatch_tool_call(
            "web_research", {"mode": "search", "query": "Blue Kettle lançamento"}
        )
        assert live.meta["job_id"] == local.meta["job_id"]
        assert live.meta.get("deduped") is True
        assert len(runtime.status("all")) == 1

    asyncio.run(_run())


def test_local_research_trigger_skips_when_live_already_searched(tmp_path: Path) -> None:
    async def _run() -> None:
        _, _, runtime, _, router, _ = _build_stack(tmp_path, duration_s=0.5)
        live = await router.dispatch_tool_call(
            "web_research", {"mode": "search", "query": "Blue Kettle lançamento"}
        )
        assert live.status == "started"
        assert await router.maybe_start_explicit_research("pesquisa quando lançou Blue Kettle") is None
        assert len(runtime.status("all")) == 1

    asyncio.run(_run())
