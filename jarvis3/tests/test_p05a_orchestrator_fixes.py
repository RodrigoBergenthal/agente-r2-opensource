"""P0.5a hardening tests for Narrator, OrchestratorRouter, project_context, and ConfirmPolicy."""

from __future__ import annotations

import asyncio
from pathlib import Path
import time

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs.contracts import JobSpec
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.ledger.store import SessionLedger
from jarvis3.memory.projects import ProjectContextManager
from jarvis3.orchestrator import (
    ConfirmPolicy,
    Narrator,
    OrchestratorRouter,
    PendingConfirm,
)


def _build_stack(
    tmp_path: Path,
    *,
    duration_s: float = 0.02,
    voice_summary: str = "Build finalizado com sucesso.",
    with_project_manager: bool = False,
    with_confirm_policy: bool = False,
    voice_ttl_s: float = 45.0,
    hud_timeout_s: float = 30.0,
) -> tuple[
    EventBus,
    SessionLedger,
    JobRuntime,
    Narrator,
    OrchestratorRouter,
    ProjectContextManager | None,
    ConfirmPolicy | None,
]:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "session.jsonl")
    registry = AdapterRegistry()
    adapter = MockAdapter(
        name="mock_worker",
        duration_s=duration_s,
        voice_summary=voice_summary,
    )
    registry.register_instance("mock", adapter)
    registry.register_team(
        "code_repo",
        primary="mock",
        extra={
            "modes": {
                "ask": {"risk_level": 0, "read_only": True},
                "plan": {"risk_level": 0, "read_only": True},
                "edit": {
                    "risk_level": 1,
                    "read_only": False,
                    "workspace_lock": "exclusive",
                },
            }
        },
    )
    runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)
    narrator = Narrator(event_bus=bus, job_runtime=runtime, ledger=ledger)

    project_manager: ProjectContextManager | None = None
    if with_project_manager:
        root = tmp_path / "workspace"
        (root / "alpha").mkdir(parents=True)
        (root / "beta").mkdir(parents=True)
        project_manager = ProjectContextManager(
            tmp_path / "projects.json",
            search_roots=[root],
            allowed_roots=[root],
            event_bus=bus,
            ledger=ledger,
        )

    confirm_policy: ConfirmPolicy | None = None
    if with_confirm_policy:
        confirm_policy = ConfirmPolicy(
            event_bus=bus,
            ledger=ledger,
            voice_ttl_s=voice_ttl_s,
            hud_timeout_s=hud_timeout_s,
        )

    router = OrchestratorRouter(
        job_runtime=runtime,
        narrator=narrator,
        ledger=ledger,
        project_manager=project_manager,
        confirm_policy=confirm_policy,
    )
    return bus, ledger, runtime, narrator, router, project_manager, confirm_policy


def test_narrator_preserves_nudge_on_send_false_and_exception(tmp_path: Path) -> None:
    async def _run() -> None:
        _, ledger, runtime, narrator, _, _, _ = _build_stack(
            tmp_path,
            voice_summary="Análise do módulo concluída.",
        )

        handle = await runtime.start(
            JobSpec(team="code_repo", intent="ask", prompt="analise")
        )
        await runtime.wait(handle.job_id, timeout=2.0)

        # 1. send_fn returns False -> nudge preserved, NOT marked announced
        attempts: list[str] = []

        async def send_false(msg: str) -> bool:
            attempts.append(msg)
            return False

        count = await narrator.flush_if_safe(
            send_false, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert count == 0
        assert len(attempts) == 1
        assert narrator.pending_count >= 1
        assert runtime.status(handle.job_id)[0].announced is False
        assert ledger.project_state().jobs[handle.job_id].announced is False

        # 2. send_fn raises exception -> nudge still preserved, NOT marked announced
        async def send_raises(msg: str) -> bool:
            attempts.append(msg)
            raise RuntimeError("transient live disconnect")

        count = await narrator.flush_if_safe(
            send_raises, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert count == 0
        assert len(attempts) == 2
        assert narrator.pending_count >= 1
        assert runtime.status(handle.job_id)[0].announced is False
        assert ledger.project_state().jobs[handle.job_id].announced is False

        # 3. send_fn returns True -> delivered once and marked announced
        delivered: list[str] = []

        async def send_true(msg: str) -> bool:
            delivered.append(msg)
            return True

        count = await narrator.flush_if_safe(
            send_true, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert count == 1
        assert len(delivered) == 1
        assert "Análise do módulo concluída." in delivered[0]
        assert narrator.pending_count == 0
        assert runtime.status(handle.job_id)[0].announced is True
        assert ledger.project_state().jobs[handle.job_id].announced is True

        # 4. Subsequent flush is a no-op
        count2 = await narrator.flush_if_safe(
            send_true, inflight_tool_calls=0, voice_state="LISTENING"
        )
        assert count2 == 0
        assert len(delivered) == 1

    asyncio.run(_run())


def test_router_no_false_positives_for_status_and_cancel(tmp_path: Path) -> None:
    _, _, _, _, router, _, _ = _build_stack(tmp_path)

    # Normal study/code questions MUST stay in companion mode
    companion_phrases = (
        "me explica o campo status do ledger",
        "como funciona o botão cancela",
        "o que faz o botão cancela no código",
        "qual a diferença entre status 200 e 404",
        "por que o método cancela uma promise em javascript",
    )
    for phrase in companion_phrases:
        action = router.classify_utterance(phrase)
        assert action.kind == "companion", f"False positive for: {phrase!r} -> {action}"
        assert action.mode == "companion"

    # Real cancel commands MUST still match
    for phrase in ("cancela", "cancelar", "cancela o job", "jarvis, cancela"):
        action = router.classify_utterance(phrase)
        assert action.kind == "cancel_job", f"Missed cancel command: {phrase!r}"
        assert action.cancel_target == "latest"

    act_all = router.classify_utterance("cancela tudo")
    assert act_all.kind == "cancel_job"
    assert act_all.cancel_target == "all"

    # Real status commands MUST still match
    for phrase in (
        "como vai?",
        "terminou?",
        "status",
        "status dos jobs",
        "qual o status?",
        "jarvis, status",
    ):
        action = router.classify_utterance(phrase)
        assert action.kind == "status_query", f"Missed status command: {phrase!r}"
        assert action.mode == "foreman"
        assert action.reply_text != ""


def test_router_dispatch_project_context_show_list_set(tmp_path: Path) -> None:
    async def _run() -> None:
        _, _, _, _, router, _, _ = _build_stack(
            tmp_path, with_project_manager=True
        )

        # show before any active project
        out_show_empty = await router.dispatch_tool_call(
            "project_context", {"command": "show"}
        )
        assert out_show_empty.status == "failed"
        assert out_show_empty.error_code == "NO_ACTIVE_PROJECT"

        # list discovered projects
        out_list = await router.dispatch_tool_call(
            "project_context", {"command": "list"}
        )
        assert out_list.status == "done"
        assert out_list.meta["count"] == 2

        # set active project
        out_set = await router.dispatch_tool_call(
            "project_context", {"command": "set", "name": "alpha"}
        )
        assert out_set.status == "done"
        assert out_set.meta["name"] == "alpha"

        # show active project
        out_show = await router.dispatch_tool_call(
            "project_context", {"command": "show"}
        )
        assert out_show.status == "done"
        assert out_show.meta["name"] == "alpha"

        # invalid command fails cleanly
        out_bad = await router.dispatch_tool_call(
            "project_context", {"command": "delete_all"}
        )
        assert out_bad.status == "failed"
        assert out_bad.error_code == "INVALID_PROJECT_COMMAND"

    asyncio.run(_run())


def test_confirm_policy_levels_and_voice_resolution(tmp_path: Path) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "confirm_voice.jsonl")
    events: list[BaseEvent] = []
    bus.subscribe("confirm_requested", events.append)
    bus.subscribe("confirm_resolved", events.append)

    policy = ConfirmPolicy(event_bus=bus, ledger=ledger, voice_ttl_s=30.0)

    # Level mapping
    assert policy.needs_confirmation(0) == 0
    assert policy.needs_confirmation(-1) == 0
    assert policy.needs_confirmation(1) == 1
    assert policy.needs_confirmation(2) == 2
    assert policy.needs_confirmation(3) == 2

    # Level 1 approve ("sim, pode")
    out1 = policy.request_voice_confirm(job_id="job_1", summary="editar main.py")
    assert out1.status == "ask"
    assert out1.voice_summary == "Posso editar main.py?"
    assert out1.meta["level"] == 1
    assert out1.meta["job_id"] == "job_1"
    req_id_1 = out1.meta["request_id"]
    assert isinstance(policy.get_pending(req_id_1), PendingConfirm)

    # Unrelated utterance does not resolve
    assert policy.resolve_voice_reply("espera deixa eu pensar") is None

    res1 = policy.resolve_voice_reply("sim, pode")
    assert res1 is not None
    pending1, approved1 = res1
    assert pending1.request_id == req_id_1
    assert approved1 is True
    assert pending1.resolved is True
    assert pending1.approved is True

    # Level 1 deny ("não")
    out2 = policy.request_voice_confirm(job_id="job_2", summary="refatorar router.py")
    res2 = policy.resolve_voice_reply("não")
    assert res2 is not None
    pending2, approved2 = res2
    assert pending2.request_id == out2.meta["request_id"]
    assert approved2 is False
    assert pending2.resolved is True
    assert pending2.approved is False

    # Natural approve phrases used in Golden Path #7
    from jarvis3.orchestrator.confirm_policy import classify_voice_reply

    for phrase in ("Pode.", "Pode continuar.", "Sim, pode", "Sim, pode continuar."):
        assert classify_voice_reply(phrase) is True, phrase

    out3 = policy.request_voice_confirm(job_id="job_3", summary="editar main.py")
    res3 = policy.resolve_voice_reply("Pode continuar.")
    assert res3 is not None
    assert res3[1] is True

    # Verify EventBus and Ledger recorded requested + resolved
    req_events = [e for e in events if e.event_type == "confirm_requested"]
    res_events = [e for e in events if e.event_type == "confirm_resolved"]
    assert len(req_events) == 3
    assert len(res_events) == 3
    assert res_events[0].payload["approved"] is True
    assert res_events[1].payload["approved"] is False

    ledger_events = ledger.read_all()
    assert sum(1 for e in ledger_events if e.event_type == "confirm_requested") == 3
    assert sum(1 for e in ledger_events if e.event_type == "confirm_resolved") == 3


def test_confirm_policy_voice_ttl_expired_fail_closed(tmp_path: Path) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "confirm_ttl.jsonl")
    resolved_events: list[BaseEvent] = []
    bus.subscribe("confirm_resolved", resolved_events.append)

    policy = ConfirmPolicy(event_bus=bus, ledger=ledger, voice_ttl_s=0.03)
    out = policy.request_voice_confirm(job_id="job_exp", summary="editar config.yaml")
    req_id = out.meta["request_id"]

    time.sleep(0.06)

    res = policy.resolve_voice_reply("sim")
    assert res is not None
    pending, approved = res
    assert pending.request_id == req_id
    assert pending.resolved is True
    assert pending.approved is False
    assert approved is False
    assert len(resolved_events) == 1
    assert resolved_events[0].payload["approved"] is False
    assert resolved_events[0].payload["reason"] == "expired"

    # Already resolved -> subsequent replies return None
    assert policy.resolve_voice_reply("sim") is None


def test_router_confirm_gate_blocks_code_agent_edit_without_confirmed(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        _, _, runtime, _, router, _, _ = _build_stack(
            tmp_path, with_confirm_policy=True
        )

        # Level 0 (ask) executes immediately without confirmation
        ask_out = await router.dispatch_tool_call(
            "code_agent", {"intent": "ask", "prompt": "explique router.py"}
        )
        assert ask_out.status == "started"

        # Level 1 (edit) without confirmed=True -> blocked with Outcome.ask
        edit_blocked = await router.dispatch_tool_call(
            "code_agent", {"intent": "edit", "prompt": "corrija o bug"}
        )
        assert edit_blocked.status == "ask"
        assert edit_blocked.meta["level"] == 1
        assert "Posso " in edit_blocked.voice_summary
        # Job must NOT have been started in JobRuntime
        assert runtime.status(edit_blocked.meta["job_id"]) == []

        # Level 1 (edit) WITH confirmed=True -> starts job
        edit_allowed = await router.dispatch_tool_call(
            "code_agent",
            {"intent": "edit", "prompt": "corrija o bug", "confirmed": True},
        )
        assert edit_allowed.status == "started"
        assert runtime.status(edit_allowed.meta["job_id"]) != []

    asyncio.run(_run())


def test_voice_pode_continuar_resumes_edit_and_status_finds_job(
    tmp_path: Path,
) -> None:
    """Golden Path #7: ask confirm -> 'Pode continuar.' -> job starts -> status works."""

    async def _run() -> None:
        _, _, runtime, _, router, _, policy = _build_stack(
            tmp_path, with_confirm_policy=True
        )
        assert policy is not None

        blocked = await router.dispatch_tool_call(
            "code_agent",
            {
                "intent": "edit",
                "prompt": "Adicione o comentário na linha 2 de main.py",
            },
        )
        assert blocked.status == "ask"
        job_id = blocked.meta["job_id"]
        assert runtime.status(job_id) == []

        # Status while awaiting confirm should explain, not "não encontrei"
        st_pending = router._handle_status_tool({"job_id": job_id})
        assert st_pending.status == "done"
        assert "aguarda confirmação" in st_pending.voice_summary.lower()

        # Local voice resume (VoiceHost confirm_reply path)
        policy.note_user_utterance("Pode continuar.")
        action = router.classify_utterance("Pode continuar.")
        assert action.kind == "confirm_reply"

        resumed = await router.handle_voice_confirm_reply("Pode continuar.")
        assert resumed is not None
        assert resumed.status == "started"
        assert resumed.meta["job_id"] == job_id
        assert runtime.status(job_id) != []

        st = await router.dispatch_tool_call("job_status", {"job_id": job_id})
        assert st.status == "done"
        assert st.meta["job_id"] == job_id
        snaps = runtime.status(job_id)
        assert snaps, "edit job must remain findable after confirm"

    asyncio.run(_run())


def test_live_retry_after_pode_auto_starts_without_second_ask(
    tmp_path: Path,
) -> None:
    """Live re-calls edit without confirmed after user said Pode -> auto-start."""

    async def _run() -> None:
        _, _, runtime, _, router, _, policy = _build_stack(
            tmp_path, with_confirm_policy=True
        )
        assert policy is not None

        first = await router.dispatch_tool_call(
            "code_agent",
            {"intent": "edit", "prompt": "adicione comentário aceito"},
        )
        assert first.status == "ask"
        job_id = first.meta["job_id"]

        # User affirmed; Live forgets confirmed=True and calls again.
        policy.note_user_utterance("Pode.")
        second = await router.dispatch_tool_call(
            "code_agent",
            {"intent": "edit", "prompt": "adicione comentário aceito"},
        )
        assert second.status == "started"
        assert second.meta["job_id"] == job_id
        assert runtime.status(job_id) != []

        # A third Live retry must dedupe, not open another confirm.
        third = await router.dispatch_tool_call(
            "code_agent",
            {"intent": "edit", "prompt": "adicione comentário aceito"},
        )
        assert third.status == "started"
        assert third.meta["job_id"] == job_id

    asyncio.run(_run())


def test_job_status_missing_id_mentions_latest_or_pending(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        _, _, runtime, _, router, _, policy = _build_stack(
            tmp_path, with_confirm_policy=True, duration_s=0.01
        )
        assert policy is not None

        started = await router.dispatch_tool_call(
            "code_agent",
            {"intent": "ask", "prompt": "ping"},
        )
        real_id = started.meta["job_id"]
        await runtime.wait(real_id, timeout=2.0)

        missing = await router.dispatch_tool_call(
            "job_status", {"job_id": "job_phantom_from_live"}
        )
        assert missing.status == "done"
        assert missing.meta.get("found") is False
        assert real_id in missing.voice_summary
        assert "não encontrei" in missing.voice_summary.lower()

    asyncio.run(_run())


def test_confirm_policy_hud_approve_deny_and_timeout_fail_closed(
    tmp_path: Path,
) -> None:
    async def _run() -> None:
        bus = EventBus()
        ledger = SessionLedger(tmp_path / "confirm_hud.jsonl")
        requested: list[BaseEvent] = []
        resolved: list[BaseEvent] = []
        bus.subscribe("confirm_requested", requested.append)
        bus.subscribe("confirm_resolved", resolved.append)

        policy = ConfirmPolicy(event_bus=bus, ledger=ledger, hud_timeout_s=0.05)

        # 1. HUD approve
        task_ok = asyncio.create_task(
            policy.request_hud_confirm(
                job_id="hud_1", summary="apagar pasta temporária", timeout_s=2.0
            )
        )
        await asyncio.sleep(0.01)
        req_id_1 = requested[-1].payload["request_id"]
        assert policy.resolve_hud_confirm(req_id_1, True) is True
        assert await task_ok is True
        assert resolved[-1].payload["approved"] is True

        # 2. HUD deny
        task_no = asyncio.create_task(
            policy.request_hud_confirm(
                job_id="hud_2", summary="enviar e-mail", timeout_s=2.0
            )
        )
        await asyncio.sleep(0.01)
        req_id_2 = requested[-1].payload["request_id"]
        assert policy.resolve_hud_confirm(req_id_2, False) is True
        assert await task_no is False
        assert resolved[-1].payload["approved"] is False

        # 3. HUD timeout -> fail-closed (False)
        approved_timeout = await policy.request_hud_confirm(
            job_id="hud_3", summary="executar comando destrutivo", timeout_s=0.04
        )
        assert approved_timeout is False
        assert resolved[-1].payload["approved"] is False
        assert resolved[-1].payload["reason"] == "timeout"
        req_id_3 = requested[-1].payload["request_id"]
        # Late resolution after timeout returns False
        assert policy.resolve_hud_confirm(req_id_3, True) is False

    asyncio.run(_run())
