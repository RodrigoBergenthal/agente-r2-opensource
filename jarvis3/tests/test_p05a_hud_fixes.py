"""P0.5a hardening tests for HUD events, HudRuntimeWiring, and HudMainWindow."""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import json
import logging
import os
import time
import warnings
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.hud import events as hud_events
from jarvis3.hud.bridge import HudRuntimeWiring, NullUiBridge, QtUiBridge
from jarvis3.hud.events import (
    ContentReady,
    JobUpdated,
    LogAppended,
    OpenJobArtifact,
    ProjectChanged,
    SelectProject,
    SubmitUserText,
    TogglePTT,
    UiCommand,
)
from jarvis3.hud.main_window import HudMainWindow
from jarvis3.jobs import AdapterRegistry, Artifact, JobRuntime, JobSpec, JobState
from jarvis3.ledger import SessionLedger
from jarvis3.memory.projects import ProjectContextManager
from jarvis3.orchestrator.narrator import Narrator
from jarvis3.orchestrator.outcome import wrap_untrusted
from jarvis3.orchestrator.router import OrchestratorRouter
from jarvis3.tests.test_hud_window import _drain_qt_events, qapp  # noqa: F401
from jarvis3.voice import (
    BargeInEngine,
    FakeLiveSession,
    LiveClient,
    MockAudioIO,
    VoiceHost,
)


def test_new_hud_commands_frozen_and_pure_python() -> None:
    src = Path(hud_events.__file__).read_text(encoding="utf-8")
    assert "PyQt6" not in src
    assert "tkinter" not in src

    open_cmd = OpenJobArtifact(job_id="j-99")
    ptt_cmd = TogglePTT(active=True)
    assert dataclasses.is_dataclass(open_cmd)
    assert dataclasses.is_dataclass(ptt_cmd)
    with pytest.raises(dataclasses.FrozenInstanceError):
        open_cmd.job_id = "j-100"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        ptt_cmd.active = False  # type: ignore[misc]

    bridge_src = Path(
        hud_events.__file__
    ).with_name("bridge.py").read_text(encoding="utf-8")
    assert "asyncio.run(" not in bridge_src


def test_schedule_coro_without_loop_never_calls_asyncio_run_and_closes_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bus = EventBus()
    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(bridge=bridge, event_bus=bus, loop=None)

    def _forbidden_asyncio_run(*args, **kwargs):
        raise AssertionError("asyncio.run() must never be called from HudRuntimeWiring")

    monkeypatch.setattr(asyncio, "run", _forbidden_asyncio_run)

    executed = False

    async def _sample_coro() -> str:
        nonlocal executed
        executed = True
        return "should-not-run"

    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with caplog.at_level(logging.WARNING, logger="jarvis3.hud.bridge"):
                result = wiring._schedule_coro(_sample_coro())
            gc.collect()

        assert result is None
        assert executed is False
        unawaited = [
            w for w in caught
            if issubclass(w.category, RuntimeWarning)
            and "was never awaited" in str(w.message)
        ]
        assert unawaited == []
        assert any("no running asyncio loop" in rec.message for rec in caplog.records)
    finally:
        wiring.close()


def test_select_project_delegates_to_project_context_manager(tmp_path: Path) -> None:
    allowed_root = tmp_path / "workspace"
    proj_a = allowed_root / "alpha"
    proj_b = allowed_root / "beta"
    outside = tmp_path / "outside_secret"
    for folder in (proj_a, proj_b, outside):
        folder.mkdir(parents=True)

    store_path = tmp_path / "projects.json"
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    pm = ProjectContextManager(
        store_path,
        search_roots=[allowed_root],
        allowed_roots=[allowed_root],
        event_bus=bus,
        ledger=ledger,
    )
    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        ledger=ledger,
        project_manager=pm,
    )

    try:
        # 1) Valid project updates projects.json and emits ProjectChanged
        bridge.dispatch_command(SelectProject(name="alpha", path=str(proj_a)))
        assert pm.get_active() == proj_a.resolve()
        saved = json.loads(store_path.read_text(encoding="utf-8"))
        assert Path(saved["active"]).resolve() == proj_a.resolve()

        project_events = [e for e in bridge.events if isinstance(e, ProjectChanged)]
        assert len(project_events) == 1
        assert project_events[0].name == "alpha"
        assert Path(project_events[0].path).resolve() == proj_a.resolve()

        # 2) Valid project by name (empty path) also works
        bridge.dispatch_command(SelectProject(name="beta"))
        assert pm.get_active() == proj_b.resolve()
        project_events = [e for e in bridge.events if isinstance(e, ProjectChanged)]
        assert len(project_events) == 2
        assert project_events[-1].name == "beta"

        # 3) Invalid project outside allowed_roots fails without changing active or emitting ProjectChanged
        bridge.dispatch_command(SelectProject(name="outside", path=str(outside)))
        assert pm.get_active() == proj_b.resolve()
        saved_after = json.loads(store_path.read_text(encoding="utf-8"))
        assert Path(saved_after["active"]).resolve() == proj_b.resolve()

        project_events = [e for e in bridge.events if isinstance(e, ProjectChanged)]
        assert len(project_events) == 2
        warning_logs = [
            e for e in bridge.events
            if isinstance(e, LogAppended) and e.level == "warning"
        ]
        assert len(warning_logs) >= 1
    finally:
        wiring.close()


@pytest.mark.asyncio
async def test_submit_user_text_forwards_companion_to_voice_host_and_fake_live(
    tmp_path: Path,
) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    registry = AdapterRegistry()
    adapter = MockAdapter(name="mock_adapter", duration_s=0.05)
    registry.register_instance("mock_adapter", adapter)
    registry.register_team("mock", primary="mock_adapter")

    job_runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)
    narrator = Narrator(event_bus=bus, job_runtime=job_runtime, ledger=ledger)
    router = OrchestratorRouter(job_runtime=job_runtime, narrator=narrator, ledger=ledger)
    audio_io = MockAudioIO()
    barge_in = BargeInEngine(profile="notebook_headset", auto_switch=False)

    sessions: list[FakeLiveSession] = []

    def _factory(_handle: str | None):
        sess = FakeLiveSession()
        sessions.append(sess)
        return sess

    live_client = LiveClient(session_factory=_factory)
    voice_host = VoiceHost(
        live_client=live_client,
        audio_io=audio_io,
        barge_in=barge_in,
        router=router,
        narrator=narrator,
        job_runtime=job_runtime,
        ledger=ledger,
        event_bus=bus,
    )

    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        job_runtime=job_runtime,
        ledger=ledger,
        voice_host=voice_host,
        loop=asyncio.get_running_loop(),
    )

    await voice_host.start()
    try:
        user_said_events: list[BaseEvent] = []
        unsub = bus.subscribe("user_said", user_said_events.append)
        try:
            bridge.dispatch_command(
                SubmitUserText(text="Qual a diferença entre asyncio e threading?")
            )
            await asyncio.sleep(0.08)

            assert len(sessions) == 1
            sent = sessions[0].sent_client_contents
            assert any(
                "Qual a diferença entre asyncio e threading?" in item["text"]
                for item in sent
            )
            # No duplicate user_said event
            assert len(user_said_events) == 1
        finally:
            unsub()
    finally:
        wiring.close()
        await voice_host.stop()


@pytest.mark.asyncio
async def test_submit_user_text_without_voice_host_publishes_user_said() -> None:
    bus = EventBus()
    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        voice_host=None,
        loop=asyncio.get_running_loop(),
    )
    try:
        bridge.dispatch_command(SubmitUserText(text="Olá sem voice host"))
        logs = [e for e in bridge.events if isinstance(e, LogAppended)]
        assert len(logs) == 1
        assert logs[0].speaker == "Você"
        assert logs[0].text == "Olá sem voice host"
    finally:
        wiring.close()


def test_main_window_open_job_artifact_and_ptt_toggle_offscreen(
    qapp: object,
    tmp_path: Path,
) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    registry = AdapterRegistry()
    adapter = MockAdapter(
        name="code_agent",
        duration_s=0.02,
        voice_summary="Resumo curto de voz.",
        untrusted_payload=wrap_untrusted(
            "code_agent",
            "## Relatório P0.5a\n\n- Tudo sanitizado com `unwrap_untrusted`.",
        ),
        artifacts=[
            Artifact(
                kind="plan",
                label="Relatório P0.5a",
                uri="memory://plan-p05a",
            )
        ],
    )
    registry.register_instance("code_agent", adapter)
    registry.register_team("code_repo", primary="code_agent")
    job_runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)

    # Complete a real job before opening the HUD window
    async def _run_one_job() -> str:
        handle = await job_runtime.start(
            JobSpec(team="code_repo", intent="plan", prompt="Gerar relatório")
        )
        res = await job_runtime.wait(handle.job_id, timeout=2.0)
        assert res.state == JobState.DONE
        return handle.job_id

    job_id = asyncio.run(_run_one_job())

    class _PttVoiceStub:
        def __init__(self) -> None:
            self.hotkeys: list[str] = []

        def handle_hotkey(self, action: str) -> None:
            self.hotkeys.append(action)

    voice_stub = _PttVoiceStub()
    ptt_events: list[BaseEvent] = []
    unsub_ptt = bus.subscribe("ptt_toggled", ptt_events.append)

    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.command_dispatched.connect(dispatched.append)

    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        job_runtime=job_runtime,
        ledger=ledger,
        voice_host=voice_stub,
    )
    win = HudMainWindow(bridge)
    try:
        # 1) JobsPanel card with has_artifact=True -> click "Abrir no Painel" -> OpenJobArtifact -> ContentReady
        bridge.emit_event(
            JobUpdated(
                job_id=job_id,
                adapter="code_agent",
                backend="mock",
                status="DONE",
                stage="concluído",
                started_at=time.time() - 1.0,
                has_artifact=True,
            )
        )
        _drain_qt_events(40)

        card = win.jobs_panel.get_job_card(job_id)
        assert card is not None
        assert not card.open_button.isHidden()

        card.open_button.click()
        _drain_qt_events(40)

        assert OpenJobArtifact(job_id=job_id) in dispatched
        assert "Relatório P0.5a" in win.content_panel.title_label.text()
        rendered = win.content_panel.browser.toPlainText()
        assert "Tudo sanitizado com" in rendered
        assert "<<<UNTRUSTED" not in rendered
        assert "<<<END_UNTRUSTED>>>" not in rendered

        # 2) VoiceBar PTT button toggle -> TogglePTT -> voice_host.handle_hotkey("ptt") + EventBus ptt_toggled
        win.voice_bar.ptt_button.click()
        _drain_qt_events(30)
        assert TogglePTT(active=True) in dispatched
        assert voice_stub.hotkeys == ["ptt"]
        assert len(ptt_events) == 1
        assert ptt_events[0].payload["active"] is True

        win.voice_bar.ptt_button.click()
        _drain_qt_events(30)
        assert TogglePTT(active=False) in dispatched
        assert voice_stub.hotkeys == ["ptt", "ptt"]
        assert len(ptt_events) == 2
        assert ptt_events[1].payload["active"] is False
    finally:
        unsub_ptt()
        wiring.close()
        win.close()
