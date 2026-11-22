"""Tests for jarvis3.hud.events, NullUiBridge, QtUiBridge, and HudRuntimeWiring."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import threading
import time
from pathlib import Path

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.hud import events as hud_events
from jarvis3.hud.bridge import (
    HudRuntimeWiring,
    NullUiBridge,
    QtUiBridge,
    UiBridgeProtocol,
)
from jarvis3.hud.events import (
    AttachPath,
    AudioLevelSample,
    CancelJob,
    ConfirmRequested,
    ConfirmResolved,
    ContentReady,
    InterruptSpeech,
    JobUpdated,
    LiveHealthUpdated,
    LogAppended,
    ProjectChanged,
    RequestShutdown,
    ResolveConfirm,
    SelectProject,
    SetAudioProfile,
    SubmitUserText,
    ToggleMute,
    VoiceStateChanged,
)
from jarvis3.jobs import AdapterRegistry, JobRuntime, JobSpec, JobState
from jarvis3.ledger import SessionLedger


def _make_runtime(
    adapter: MockAdapter,
    *,
    event_bus: EventBus,
    ledger: SessionLedger | None = None,
    team: str = "mock_team",
) -> JobRuntime:
    registry = AdapterRegistry()
    registry.register_instance(adapter.name, adapter)
    registry.register_team(team, primary=adapter.name)
    return JobRuntime(
        registry,
        event_bus=event_bus,
        ledger=ledger,
        default_cancel_grace_s=0.2,
    )


class _StubVoiceHost:
    """Minimal VoiceHost stub verifying manual profile switches and controls."""

    def __init__(self, event_bus: EventBus) -> None:
        self.event_bus = event_bus
        self.state = "LISTENING"
        self.profile = "notebook_headset"
        self.profile_calls: list[str] = []
        self.interrupt_reasons: list[str] = []
        self.hotkeys: list[str] = []
        self.transcripts: list[str] = []
        self.stopped = False

    def set_audio_profile(self, profile: str) -> str:
        self.profile = profile
        self.profile_calls.append(profile)
        self.event_bus.publish(
            BaseEvent(
                event_type="audio_profile_changed",
                payload={"profile": profile, "manual": True},
            )
        )
        return profile

    async def interrupt(self, *, reason: str = "barge_in") -> int:
        self.interrupt_reasons.append(reason)
        self.state = "LISTENING"
        self.event_bus.publish(
            BaseEvent(
                event_type="barge_in_triggered",
                payload={"reason": reason},
            )
        )
        return 1

    async def handle_hotkey(self, action: str) -> None:
        self.hotkeys.append(action)
        if action == "mute":
            muted = self.state != "MUTED"
            self.state = "MUTED" if muted else "LISTENING"
            self.event_bus.publish(
                BaseEvent(event_type="mute_toggled", payload={"muted": muted})
            )

    async def handle_input_transcript(self, text: str) -> bool:
        self.transcripts.append(text)
        return True

    async def stop(self) -> None:
        self.stopped = True


def test_events_module_is_pure_python_and_frozen() -> None:
    src = Path(hud_events.__file__).read_text(encoding="utf-8")
    assert "PyQt6" not in src
    assert "tkinter" not in src

    ev = VoiceStateChanged(state="LISTENING")
    assert dataclasses.is_dataclass(ev)
    assert ev.profile == "notebook_headset"
    assert ev.muted is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        ev.state = "MUTED"  # type: ignore[misc]

    cmd = CancelJob(job_id="j-1")
    assert dataclasses.is_dataclass(cmd)
    with pytest.raises(dataclasses.FrozenInstanceError):
        cmd.job_id = "j-2"  # type: ignore[misc]


@pytest.mark.asyncio
async def test_wiring_job_lifecycle_emits_job_updated(tmp_path: Path) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    adapter = MockAdapter(
        duration_s=0.12,
        progress_steps=[
            ("analyzing", "Lendo arquivos", 40.0),
            ("writing", "Gerando plano", 85.0),
        ],
    )
    runtime = _make_runtime(adapter, event_bus=bus, ledger=ledger)
    bridge = NullUiBridge()
    assert isinstance(bridge, UiBridgeProtocol)

    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        job_runtime=runtime,
        ledger=ledger,
    )
    try:
        handle = await runtime.start(
            JobSpec(team="mock_team", intent="plan", prompt="Cria plano P0.3")
        )
        res = await runtime.wait(handle.job_id, timeout=2.0)
        assert res.state == JobState.DONE

        job_events = [e for e in bridge.events if isinstance(e, JobUpdated)]
        assert len(job_events) >= 3
        statuses = [e.status for e in job_events]
        assert statuses[0] in ("RUNNING", "QUEUED")
        assert statuses[-1] == "DONE"
        assert all(e.job_id == handle.job_id for e in job_events)
        assert all(e.adapter == adapter.name for e in job_events)
        assert any("Lendo arquivos" in e.stage for e in job_events)
    finally:
        wiring.close()


@pytest.mark.asyncio
async def test_wiring_cancel_job_command_cancels_real_job(tmp_path: Path) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    adapter = MockAdapter(duration_s=5.0)
    runtime = _make_runtime(adapter, event_bus=bus, ledger=ledger)
    bridge = NullUiBridge()

    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        job_runtime=runtime,
        ledger=ledger,
        loop=asyncio.get_running_loop(),
    )
    try:
        handle = await runtime.start(
            JobSpec(team="mock_team", intent="edit", prompt="Tarefa longa")
        )
        await asyncio.sleep(0.05)

        bridge.dispatch_command(CancelJob(job_id=handle.job_id))
        res = await runtime.wait(handle.job_id, timeout=2.0)

        assert res.state == JobState.CANCELLED
        assert CancelJob(job_id=handle.job_id) in bridge.commands
        job_events = [e for e in bridge.events if isinstance(e, JobUpdated)]
        assert any(
            e.job_id == handle.job_id and e.status == "CANCELLED"
            for e in job_events
        )
    finally:
        wiring.close()


def test_wiring_disconnect_reconnect_and_logs(tmp_path: Path) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(bridge=bridge, event_bus=bus, ledger=ledger)

    try:
        bus.publish(BaseEvent("disconnect", payload={"reason": "1011 internal"}))
        bus.publish(
            BaseEvent(
                "reconnect",
                payload={"resumed_handle": False, "restored_from_ledger": True},
            )
        )
        bus.publish(BaseEvent("user_said", payload={"text": "Status dos jobs"}))
        bus.publish(BaseEvent("jarvis_spoke", payload={"text": "Tudo limpo."}))
        bus.publish(
            BaseEvent(
                "project_changed",
                payload={"name": "jarvis-3.0", "path": "C:/repo", "locked_by_job_id": "j-7"},
            )
        )
        bus.publish(
            BaseEvent(
                "content_ready",
                payload={
                    "kind": "plan",
                    "title": "Plano HUD",
                    "markdown_body": "# Ok",
                    "metadata": {"job_id": "j-7"},
                },
            )
        )

        health_events = [e for e in bridge.events if isinstance(e, LiveHealthUpdated)]
        assert len(health_events) == 2
        assert health_events[0].status == "RECONNECTING"
        assert health_events[0].last_error == "1011 internal"
        assert health_events[0].reconnect_count == 0
        assert health_events[1].status == "ONLINE"
        assert health_events[1].reconnect_count == 1
        assert health_events[1].ledger_status == "restaurado"

        logs = [e for e in bridge.events if isinstance(e, LogAppended)]
        assert len(logs) == 2
        assert logs[0].speaker == "Você"
        assert logs[0].text == "Status dos jobs"
        assert logs[1].speaker == "Jarvis"
        assert logs[1].text == "Tudo limpo."

        projects = [e for e in bridge.events if isinstance(e, ProjectChanged)]
        assert projects == [
            ProjectChanged(name="jarvis-3.0", path="C:/repo", locked_by_job_id="j-7")
        ]

        contents = [e for e in bridge.events if isinstance(e, ContentReady)]
        assert len(contents) == 1
        assert contents[0].kind == "plan"
        assert contents[0].title == "Plano HUD"
        assert contents[0].markdown_body == "# Ok"
    finally:
        wiring.close()


@pytest.mark.asyncio
async def test_wiring_voice_commands_manual_profile_and_confirm(tmp_path: Path) -> None:
    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    voice_host = _StubVoiceHost(bus)
    bridge = NullUiBridge()
    loop = asyncio.get_running_loop()

    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        ledger=ledger,
        voice_host=voice_host,
        loop=loop,
    )
    try:
        # Manual audio profile switch
        bridge.dispatch_command(SetAudioProfile(profile="speakers"))
        assert voice_host.profile_calls == ["speakers"]
        voice_events = [e for e in bridge.events if isinstance(e, VoiceStateChanged)]
        assert voice_events[-1].profile == "speakers"

        with pytest.raises(ValueError):
            bridge.dispatch_command(SetAudioProfile(profile="invalid_profile"))

        # Interrupt & ToggleMute & SubmitUserText
        bridge.dispatch_command(InterruptSpeech())
        bridge.dispatch_command(ToggleMute())
        bridge.dispatch_command(SubmitUserText(text="abre o plano"))
        bridge.dispatch_command(SelectProject(name="jarvis-3.0", path="C:/repo"))
        bridge.dispatch_command(AttachPath(path="C:/repo/README.md"))
        await asyncio.sleep(0.05)

        assert voice_host.interrupt_reasons == ["hud_button"]
        assert voice_host.hotkeys == ["mute"]
        assert voice_host.transcripts == ["abre o plano"]
        assert len(wiring.attached_paths) == 1
        assert "README.md" in wiring.attached_paths[0].replace("\\", "/")

        # Confirm flow (request -> human resolve -> Future + EventBus + Ledger)
        bus.publish(
            BaseEvent(
                "confirm_requested",
                payload={
                    "request_id": "req-42",
                    "summary": "Reiniciar PC",
                    "source": "voice",
                    "timeout_s": 25.0,
                },
            )
        )
        assert any(
            isinstance(e, ConfirmRequested) and e.request_id == "req-42"
            for e in bridge.events
        )

        fut: asyncio.Future[bool] = loop.create_future()
        wiring.register_confirm("req-42", fut)
        bridge.dispatch_command(ResolveConfirm(request_id="req-42", approved=True))
        approved = await asyncio.wait_for(fut, timeout=1.0)
        assert approved is True

        assert any(
            isinstance(e, ConfirmResolved)
            and e.request_id == "req-42"
            and e.approved is True
            for e in bridge.events
        )
        ledger_types = [ev.event_type for ev in ledger.read_all()]
        assert "confirm_resolved" in ledger_types

        # RequestShutdown stops voice_host
        bridge.dispatch_command(RequestShutdown())
        await asyncio.sleep(0.05)
        assert voice_host.stopped is True
    finally:
        wiring.close()


def test_wiring_audio_level_throttle_and_close() -> None:
    bus = EventBus()
    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        audio_level_interval_s=0.05,
    )

    t0 = 100.0
    # 10 rapid samples at 10ms intervals -> only t=100.00 and t=100.05 pass
    for idx in range(10):
        bus.publish(
            BaseEvent(
                "audio_level",
                payload={"rms_norm": 0.1 * idx, "ts_monotonic": t0 + idx * 0.01},
            )
        )

    samples = [e for e in bridge.events if isinstance(e, AudioLevelSample)]
    assert len(samples) == 2
    assert samples[0].rms_norm == pytest.approx(0.0)
    assert samples[1].rms_norm == pytest.approx(0.5)

    # Clamping above 1.0
    bus.publish(
        BaseEvent(
            "audio_level",
            payload={"rms_norm": 2.5, "ts_monotonic": t0 + 0.20},
        )
    )
    samples = [e for e in bridge.events if isinstance(e, AudioLevelSample)]
    assert len(samples) == 3
    assert samples[-1].rms_norm == pytest.approx(1.0)

    # Close unsubscribes from EventBus
    count_before = len(bridge.events)
    wiring.close()
    wiring.close()  # idempotent
    bus.publish(BaseEvent("user_said", payload={"text": "ignorado"}))
    assert len(bridge.events) == count_before


def test_qt_ui_bridge_cross_thread_delivery_offscreen() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtCore import QCoreApplication, QEventLoop, QThread, QTimer, Qt
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    bridge = QtUiBridge()
    assert isinstance(bridge, UiBridgeProtocol)

    received: list[tuple[object, bool]] = []
    dispatched_cmds: list[object] = []
    handled_cmds: list[object] = []

    event_loop = QEventLoop()

    def _on_event(ev: object) -> None:
        on_main_thread = QThread.currentThread() == app.thread()
        received.append((ev, on_main_thread))
        if len(received) >= 2:
            event_loop.quit()

    bridge.event_received.connect(_on_event, Qt.ConnectionType.QueuedConnection)
    bridge.command_dispatched.connect(dispatched_cmds.append)
    bridge.set_command_handler(handled_cmds.append)

    # Emit from a separate Python worker thread (no Qt calls except pyqtSignal.emit)
    def _worker() -> None:
        bridge.emit_event(VoiceStateChanged(state="LISTENING", profile="notebook_headset"))
        bridge.emit_event(
            JobUpdated(
                job_id="j-cross",
                adapter="code_agent",
                backend="antigravity",
                status="RUNNING",
                stage="analisando",
            )
        )

    worker = threading.Thread(target=_worker, name="test-runtime-worker")
    worker.start()
    worker.join(timeout=2.0)
    assert not worker.is_alive()

    # Safety timeout on Qt main thread only (never in worker thread)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(event_loop.quit)
    timer.start(2000)
    event_loop.exec()
    timer.stop()

    assert len(received) == 2
    assert received[0] == (
        VoiceStateChanged(state="LISTENING", profile="notebook_headset"),
        True,
    )
    assert received[1] == (
        JobUpdated(
            job_id="j-cross",
            adapter="code_agent",
            backend="antigravity",
            status="RUNNING",
            stage="analisando",
        ),
        True,
    )

    # Verify command dispatch
    cmd = ToggleMute()
    bridge.dispatch_command(cmd)
    QCoreApplication.sendPostedEvents()
    assert dispatched_cmds == [cmd]
    assert handled_cmds == [cmd]


def test_publish_active_project_syncs_hud_badge(tmp_path: Path) -> None:
    from jarvis3.memory.projects import ProjectContextManager

    root = tmp_path / "Jarvis 3.0"
    root.mkdir()
    store = tmp_path / "projects.json"
    bus = EventBus()
    pm = ProjectContextManager(
        store,
        search_roots=[tmp_path],
        allowed_roots=[tmp_path],
        event_bus=bus,
    )
    assert pm.set_project(str(root), alias="Jarvis 3.0").status == "done"

    bridge = NullUiBridge()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        project_manager=pm,
    )
    try:
        # Clear events from set_project (published before wiring existed... wait,
        # wiring wasn't subscribed yet during set_project above — bus had no wiring).
        bridge.events.clear()
        assert wiring.publish_active_project() is True
        projects = [e for e in bridge.events if isinstance(e, ProjectChanged)]
        assert len(projects) == 1
        assert projects[0].name == root.name
        assert Path(projects[0].path).resolve() == root.resolve()
    finally:
        wiring.close()


@pytest.mark.asyncio
async def test_attach_path_reads_markdown_and_sets_folder_project(
    tmp_path: Path,
) -> None:
    from jarvis3.memory.projects import ProjectContextManager

    project = tmp_path / "demo_proj"
    project.mkdir()
    md = project / "notes.md"
    md.write_text("# Hello\nconteúdo anexado\n", encoding="utf-8")

    bus = EventBus()
    ledger = SessionLedger(tmp_path / "ledger.jsonl")
    pm = ProjectContextManager(
        tmp_path / "projects.json",
        search_roots=[tmp_path],
        allowed_roots=[tmp_path],
        event_bus=bus,
        ledger=ledger,
    )
    bridge = NullUiBridge()
    loop = asyncio.get_running_loop()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=bus,
        ledger=ledger,
        project_manager=pm,
        loop=loop,
    )
    try:
        bridge.dispatch_command(AttachPath(path=str(md)))
        await asyncio.sleep(0.05)
        assert wiring.attached_paths == [str(md.resolve())]
        contents = [e for e in bridge.events if isinstance(e, ContentReady)]
        assert contents and "conteúdo anexado" in contents[0].markdown_body
        assert pm.get_active() is None  # file drop does not steal project

        bridge.dispatch_command(AttachPath(path=str(project)))
        await asyncio.sleep(0.05)
        assert pm.get_active() == project.resolve()
        projects = [e for e in bridge.events if isinstance(e, ProjectChanged)]
        assert projects and Path(projects[-1].path).resolve() == project.resolve()
    finally:
        wiring.close()
