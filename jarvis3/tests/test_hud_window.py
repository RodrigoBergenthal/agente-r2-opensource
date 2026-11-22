"""Offscreen PyQt6 tests for HudMainWindow, theme, and cross-thread delivery."""

from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QMimeData, Qt, QUrl
from PyQt6.QtGui import QDropEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

import jarvis3.hud as hud_pkg
from jarvis3.events import BaseEvent, EventBus
from jarvis3.hud import (
    HUD_STYLESHEET,
    HudMainWindow,
    HudRuntimeWiring,
    NullUiBridge,
    QtUiBridge,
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
    SetAudioProfile,
    SubmitUserText,
    ToggleMute,
    UiCommand,
    VoiceStateChanged,
)
@pytest.fixture(scope="session")
def qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _drain_qt_events(wait_ms: int = 30) -> None:
    QCoreApplication.sendPostedEvents()
    QTest.qWait(wait_ms)


def test_hud_package_exports_and_theme() -> None:
    assert hud_pkg.NullUiBridge is NullUiBridge
    assert hud_pkg.HudRuntimeWiring is HudRuntimeWiring
    assert hud_pkg.QtUiBridge is QtUiBridge
    assert hud_pkg.HudMainWindow is HudMainWindow
    assert isinstance(HUD_STYLESHEET, str)
    assert "QMainWindow" in HUD_STYLESHEET
    assert "HueWheel" not in HUD_STYLESHEET


def test_main_window_assembly_and_ready_event(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    assert not bridge.ready_event.is_set()

    win = HudMainWindow(bridge)
    try:
        assert bridge.ready_event.is_set()
        assert win.voice_bar is not None
        assert win.project_badge is not None
        assert win.live_health_badge is not None
        assert win.jobs_panel is not None
        assert win.content_panel is not None
        assert win.confirm_banner is not None
        assert win.input_bar is not None
        assert not win.confirm_banner.isVisible()
        assert not win.confirm_banner.is_active()
        assert win.styleSheet() == HUD_STYLESHEET
    finally:
        win.close()


def test_all_ui_events_update_widgets_immediately(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    win = HudMainWindow(bridge)
    try:
        # Voice state + audio level
        bridge.emit_event(
            VoiceStateChanged(state="SPEAKING", profile="notebook_headset", muted=False)
        )
        bridge.emit_event(AudioLevelSample(rms_norm=0.72, ts_monotonic=10.0))

        # Project + Live health
        bridge.emit_event(
            ProjectChanged(
                name="jarvis-3.0",
                path="C:/work/jarvis-3.0",
                locked_by_job_id="j-104",
            )
        )
        bridge.emit_event(
            LiveHealthUpdated(
                status="ONLINE",
                reconnect_count=2,
                last_reconnect_ts=time.time(),
                ledger_status="restaurado",
                last_error="429 quota",
            )
        )

        # Job card
        bridge.emit_event(
            JobUpdated(
                job_id="j-104",
                adapter="code_agent",
                backend="antigravity",
                status="RUNNING",
                stage="lendo jobs/runtime.py",
                started_at=time.time() - 5.0,
                has_artifact=False,
            )
        )

        # Markdown content + instant log (no typewriter)
        long_msg = "Resposta completa imediata sem efeito typewriter de 6ms por caractere."
        bridge.emit_event(
            ContentReady(
                kind="plan",
                title="Plano P0.3",
                markdown_body="## Plano\n\n1. Criar HUD mínimo\n2. Validar offscreen",
            )
        )
        bridge.emit_event(
            LogAppended(ts=time.time(), speaker="Jarvis", text=long_msg, level="info")
        )

        _drain_qt_events()

        assert win.voice_bar.current_state() == "SPEAKING"
        assert win.voice_bar.current_profile() == "notebook_headset"
        assert not win.voice_bar.is_muted()
        assert win.voice_bar.level_bar.value() == 72

        assert win.project_badge.project_name() == "jarvis-3.0"
        assert "j-104" in win.project_badge.lock_status()

        assert win.live_health_badge.health_status() == "ONLINE"
        assert win.live_health_badge.reconnect_count() == 2
        assert win.live_health_badge.ledger_status() == "restaurado"

        assert win.jobs_panel.job_count() == 1
        assert win.jobs_panel.get_job_status("j-104") == "RUNNING"

        assert "Plano P0.3" in win.content_panel.title_label.text()
        assert "Criar HUD mínimo" in win.content_panel.browser.toPlainText()
        assert long_msg in win.content_panel.session_log.log_text()

        # Updating VoiceStateChanged must NOT trigger SetAudioProfile loop
        assert dispatched == []
    finally:
        win.close()


def test_confirm_banner_approve_and_deny(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    win = HudMainWindow(bridge)
    try:
        # Approve flow
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-1",
                summary="Executar shutdown /r /t 0?",
                source="voice",
                timeout_s=25.0,
            )
        )
        _drain_qt_events()

        assert win.confirm_banner.is_active()
        assert not win.confirm_banner.isHidden()
        assert "shutdown /r /t 0" in win.confirm_banner.summary_label.text()

        win.confirm_banner.approve_button.click()
        assert not win.confirm_banner.is_active()
        assert win.confirm_banner.isHidden()
        assert dispatched[-1] == ResolveConfirm(request_id="req-1", approved=True)

        # Deny flow
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-2",
                summary="Apagar pasta temporária?",
                source="voice",
                timeout_s=15.0,
            )
        )
        _drain_qt_events()

        assert win.confirm_banner.is_active()
        win.confirm_banner.deny_button.click()
        assert not win.confirm_banner.is_active()
        assert win.confirm_banner.isHidden()
        assert dispatched[-1] == ResolveConfirm(request_id="req-2", approved=False)

        # External ConfirmResolved clears matching banner
        bridge.emit_event(
            ConfirmRequested(request_id="req-3", summary="Reiniciar serviço?")
        )
        _drain_qt_events()
        assert win.confirm_banner.is_active()

        bridge.emit_event(ConfirmResolved(request_id="req-3", approved=False))
        _drain_qt_events()
        assert not win.confirm_banner.is_active()
        assert win.confirm_banner.isHidden()
    finally:
        win.close()


def test_manual_audio_profile_switch_and_cancel_job(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    win = HudMainWindow(bridge)
    try:
        # Manual switch in VoiceBar combo -> SetAudioProfile("speakers")
        idx_speakers = win.voice_bar.profile_combo.findData("speakers")
        assert idx_speakers >= 0
        win.voice_bar.profile_combo.setCurrentIndex(idx_speakers)
        assert SetAudioProfile(profile="speakers") in dispatched

        # Cancel job click in JobsPanel -> CancelJob("j-200")
        bridge.emit_event(
            JobUpdated(
                job_id="j-200",
                adapter="web_research",
                status="RUNNING",
                stage="buscando fontes",
                started_at=time.time(),
            )
        )
        _drain_qt_events()

        card = win.jobs_panel.get_job_card("j-200")
        assert card is not None
        assert card.cancel_button.isEnabled()
        card.cancel_button.click()
        assert CancelJob(job_id="j-200") in dispatched
    finally:
        win.close()


def test_shortcuts_input_bar_and_clean_close(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    win = HudMainWindow(bridge)
    win.show()
    _drain_qt_events(20)

    # F4 -> ToggleMute
    win._on_shortcut_mute()
    assert dispatched[-1] == ToggleMute()

    # Escape without active banner -> InterruptSpeech
    win._on_shortcut_escape()
    assert dispatched[-1] == InterruptSpeech()

    # Escape with active banner -> ResolveConfirm(..., False)
    bridge.emit_event(
        ConfirmRequested(request_id="req-esc", summary="Desligar Wi-Fi?")
    )
    _drain_qt_events()
    assert win.confirm_banner.is_active()
    win._on_shortcut_escape()
    assert not win.confirm_banner.is_active()
    assert dispatched[-1] == ResolveConfirm(request_id="req-esc", approved=False)

    # InputBar submit -> SubmitUserText
    win.input_bar.line_edit.setText("cria o plano do módulo de voz")
    win.input_bar.send_button.click()
    assert dispatched[-1] == SubmitUserText(text="cria o plano do módulo de voz")
    assert win.input_bar.line_edit.text() == ""

    # Clean close -> RequestShutdown emitted once
    win.close()
    shutdown_cmds = [c for c in dispatched if isinstance(c, RequestShutdown)]
    assert len(shutdown_cmds) == 1


def test_cross_thread_event_bus_to_hud_main_window(qapp: QApplication) -> None:
    event_bus = EventBus()
    bridge = QtUiBridge()
    wiring = HudRuntimeWiring(
        bridge=bridge,
        event_bus=event_bus,
        audio_level_interval_s=0.0,
    )
    win = HudMainWindow(bridge)
    try:
        worker_done = threading.Event()
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                assert threading.current_thread() is not threading.main_thread()
                event_bus.publish(
                    BaseEvent(
                        event_type="voice_state_changed",
                        payload={
                            "state": "LISTENING",
                            "profile": "speakers",
                            "muted": False,
                        },
                    )
                )
                event_bus.publish(
                    BaseEvent(
                        event_type="job_started",
                        payload={
                            "job_id": "j-thread-1",
                            "adapter": "code_agent",
                            "backend": "antigravity",
                            "stage": "iniciando em worker thread",
                        },
                    )
                )
                event_bus.publish(
                    BaseEvent(
                        event_type="jarvis_spoke",
                        payload={"text": "Atualização cross-thread recebida na thread Qt."},
                    )
                )
                event_bus.publish(
                    BaseEvent(
                        event_type="disconnect",
                        payload={"error": "network drop"},
                    )
                )
            except BaseException as exc:  # pragma: no cover - surfaced in assertion
                errors.append(exc)
            finally:
                worker_done.set()

        t = threading.Thread(target=worker, name="hud-test-worker")
        t.start()
        assert worker_done.wait(timeout=3.0)
        t.join(timeout=3.0)
        assert not errors

        # Drain queued Qt cross-thread signals on the Qt main thread
        _drain_qt_events(50)

        assert win.voice_bar.current_state() == "LISTENING"
        assert win.voice_bar.current_profile() == "speakers"
        assert win.jobs_panel.get_job_status("j-thread-1") == "RUNNING"
        assert (
            "Atualização cross-thread recebida na thread Qt."
            in win.content_panel.session_log.log_text()
        )
        assert win.live_health_badge.health_status() == "RECONNECTING"
    finally:
        wiring.close()
        win.close()


def test_input_bar_drop_emits_attach_path_for_markdown(
    qapp: QApplication, tmp_path: Path
) -> None:
    md = tmp_path / "readme.md"
    md.write_text("# drop me\n", encoding="utf-8")

    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)
    win = HudMainWindow(bridge)
    try:
        assert win.input_bar.acceptDrops() is True
        assert win.input_bar.line_edit.acceptDrops() is False

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(md.resolve()))])
        # Simulate a completed drop on the InputBar (not the child line edit).
        from PyQt6.QtCore import QPointF

        pos = win.input_bar.rect().center()
        drop = QDropEvent(
            QPointF(float(pos.x()), float(pos.y())),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.input_bar.dropEvent(drop)
        _drain_qt_events()

        attach_cmds = [c for c in dispatched if isinstance(c, AttachPath)]
        assert len(attach_cmds) == 1
        assert Path(attach_cmds[0].path).resolve() == md.resolve()
    finally:
        win.close()
