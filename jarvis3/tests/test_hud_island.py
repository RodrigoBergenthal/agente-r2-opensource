"""Offscreen PyQt6 tests for DynamicIslandWindow, MascotWidget, and HUD shell wiring."""

from __future__ import annotations

import os
import time
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QPointF, Qt
from PyQt6.QtGui import QEnterEvent, QGuiApplication
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

import jarvis3.hud as hud_pkg
from jarvis3.app import _parse_args, main as app_main
from jarvis3.hud import (
    DynamicIslandWindow,
    HudMainWindow,
    MascotWidget,
    QtUiBridge,
)
from jarvis3.hud.events import (
    AudioLevelSample,
    CancelJob,
    ConfirmRequested,
    ConfirmResolved,
    JobUpdated,
    LiveHealthUpdated,
    LogAppended,
    RequestShutdown,
    ResolveConfirm,
    SubmitUserText,
    UiCommand,
    VoiceStateChanged,
)
from jarvis3.hud.island_window import MAX_RECENT_LOGS
from jarvis3.hud.main_window import create_hud_shell
from jarvis3.hud.widgets.input_bar import is_island_return_command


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


def test_hud_package_exports_island_and_mascot() -> None:
    assert hud_pkg.DynamicIslandWindow is DynamicIslandWindow
    assert hud_pkg.MascotWidget is MascotWidget
    assert "DynamicIslandWindow" in hud_pkg.__all__
    assert "MascotWidget" in hud_pkg.__all__


def test_island_window_flags_attributes_and_top_center_position(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    island = DynamicIslandWindow(bridge)
    try:
        assert bridge.ready_event.is_set()

        flags = island.windowFlags()
        assert bool(flags & Qt.WindowType.FramelessWindowHint)
        assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
        assert bool(flags & Qt.WindowType.Tool)

        assert island.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
        assert island.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True
        assert island.is_expanded is False
        assert island.has_pending_confirm is False

        island.show()
        _drain_qt_events(20)

        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            expected_x = geo.x() + max(0, (geo.width() - island.width()) // 2)
            assert abs(island.x() - expected_x) <= 2
            assert island.y() == geo.y() + island._top_margin
    finally:
        island.close()


def test_mascot_and_voice_states_plus_audio_level(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    island = DynamicIslandWindow(bridge)
    try:
        assert isinstance(island.mascot, MascotWidget)
        assert island.mascot.voice_state == "IDLE"
        assert island.mascot.muted is False

        transitions = [
            ("IDLE", False, "IDLE", False),
            ("LISTENING", False, "LISTENING", False),
            ("THINKING", False, "THINKING", False),
            ("SPEAKING", False, "SPEAKING", False),
            ("SPEAKING", True, "MUTED", True),
            ("MUTED", False, "MUTED", True),
        ]
        for state, muted, expected_state, expected_muted in transitions:
            bridge.emit_event(
                VoiceStateChanged(state=state, profile="notebook_headset", muted=muted)
            )
            _drain_qt_events(20)
            assert island.mascot.voice_state == expected_state
            assert island.mascot.muted is expected_muted
            assert island.voice_label.text() == expected_state

        # AudioLevelSample updates mascot level during active listening/speaking
        bridge.emit_event(VoiceStateChanged(state="SPEAKING", profile="notebook_headset", muted=False))
        bridge.emit_event(AudioLevelSample(rms_norm=0.68, ts_monotonic=12.5))
        _drain_qt_events(20)
        assert island.mascot.audio_level == pytest.approx(0.68, abs=0.01)

        # Verify offscreen QPainter rendering succeeds without error
        pixmap = island.mascot.grab()
        assert not pixmap.isNull()
    finally:
        island.close()


def test_job_updated_strip_cancel_and_terminal_cleanup(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    island = DynamicIslandWindow(bridge)
    try:
        assert island.active_job_count == 0
        assert island.jobs_badge.isHidden()

        # First active job
        bridge.emit_event(
            JobUpdated(
                job_id="j-island-1",
                adapter="code_agent",
                backend="antigravity",
                status="RUNNING",
                stage="aplicando patch",
                started_at=time.time(),
            )
        )
        _drain_qt_events()

        assert island.active_job_count == 1
        assert not island.jobs_badge.isHidden()
        assert island.jobs_badge.text() == "1 job"
        assert not island.jobs_strip.isHidden()

        # Second active job
        bridge.emit_event(
            JobUpdated(
                job_id="j-island-2",
                adapter="web_research",
                status="QUEUED",
                stage="na fila",
                started_at=time.time(),
            )
        )
        _drain_qt_events()
        assert island.active_job_count == 2
        assert island.jobs_badge.text() == "2 jobs"

        # Click Cancelar on j-island-1 -> CancelJob(job_id="j-island-1")
        row = island._job_rows["j-island-1"]
        row.cancel_button.click()
        assert CancelJob(job_id="j-island-1") in dispatched

        # Terminal updates remove jobs and hide badge when empty
        bridge.emit_event(
            JobUpdated(
                job_id="j-island-1",
                adapter="code_agent",
                status="CANCELLED",
                stage="cancelado",
            )
        )
        _drain_qt_events()
        assert island.active_job_count == 1
        assert island.jobs_badge.text() == "1 job"

        bridge.emit_event(
            JobUpdated(
                job_id="j-island-2",
                adapter="web_research",
                status="DONE",
                stage="concluído",
            )
        )
        _drain_qt_events()
        assert island.active_job_count == 0
        assert island.jobs_badge.isHidden()
        assert island.jobs_strip.isHidden()
    finally:
        island.close()


def test_live_health_updated_refreshes_compact_and_expanded_line(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    island = DynamicIslandWindow(bridge)
    try:
        bridge.emit_event(
            LiveHealthUpdated(
                status="RECONNECTING",
                reconnect_count=3,
                last_reconnect_ts=time.time(),
                ledger_status="restaurado",
                last_error="ws drop",
            )
        )
        _drain_qt_events()

        assert island.health_tag.text() == "RECONNECTING"
        assert island.health_line_label.text() == "Live: RECONNECTING | recon:3 | ledger:restaurado"

        bridge.emit_event(
            LiveHealthUpdated(
                status="OFFLINE",
                reconnect_count=4,
                ledger_status="ok",
            )
        )
        _drain_qt_events()
        assert island.health_tag.text() == "OFFLINE"
        assert island.health_line_label.text() == "Live: OFFLINE | recon:4 | ledger:ok"
    finally:
        island.close()


def test_confirm_inline_lock_approve_deny_resolved_and_fail_closed_timeout(
    qapp: QApplication,
) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    island = DynamicIslandWindow(bridge)
    try:
        # 1. ConfirmRequested auto-expands and locks open on leaveEvent
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-isl-1",
                summary="Criar evento no Google Calendar?",
                source="voice",
                timeout_s=20.0,
            )
        )
        _drain_qt_events()

        assert island.has_pending_confirm is True
        assert island.is_expanded is True
        assert not island.confirm_card.isHidden()
        assert "Google Calendar" in island.confirm_summary_label.text()

        # leaveEvent and set_expanded(False) MUST keep it expanded while confirm is pending
        island.leaveEvent(QEvent(QEvent.Type.Leave))
        assert island.is_expanded is True
        island.set_expanded(False)
        assert island.is_expanded is True

        # Click Autorizar -> ResolveConfirm(..., approved=True)
        island.approve_button.click()
        assert dispatched[-1] == ResolveConfirm(request_id="req-isl-1", approved=True)
        assert island.has_pending_confirm is False
        assert island.confirm_card.isHidden()

        # 2. Click Negar -> ResolveConfirm(..., approved=False)
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-isl-2",
                summary="Apagar arquivo temporário?",
                source="voice",
                timeout_s=15.0,
            )
        )
        _drain_qt_events()
        assert island.has_pending_confirm is True

        island.deny_button.click()
        assert dispatched[-1] == ResolveConfirm(request_id="req-isl-2", approved=False)
        assert island.has_pending_confirm is False
        assert island.confirm_card.isHidden()

        # 3. External ConfirmResolved clears matching banner
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-isl-3",
                summary="Reiniciar serviço?",
                source="voice",
                timeout_s=15.0,
            )
        )
        _drain_qt_events()
        assert island.has_pending_confirm is True

        before_count = len(dispatched)
        bridge.emit_event(ConfirmResolved(request_id="req-isl-3", approved=True))
        _drain_qt_events()
        assert island.has_pending_confirm is False
        assert island.confirm_card.isHidden()
        assert len(dispatched) == before_count

        # 4. Expired timeout fails closed (approved=False)
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-isl-timeout",
                summary="Ação sensível com timeout curto",
                source="voice",
                timeout_s=1.0,
            )
        )
        _drain_qt_events()
        assert island.has_pending_confirm is True
        assert island._confirm_timer.isActive() is True

        # Wait past the 1s deadline so the 1Hz QTimer expires naturally (bounded polling)
        deadline = time.monotonic() + 2.0
        while island.has_pending_confirm and time.monotonic() < deadline:
            _drain_qt_events(50)
        assert island.has_pending_confirm is False
        assert island.confirm_card.isHidden()
        assert island._confirm_timer.isActive() is False
        assert dispatched[-1] == ResolveConfirm(request_id="req-isl-timeout", approved=False)

        # Non-positive timeout fails closed immediately
        bridge.emit_event(
            ConfirmRequested(
                request_id="req-isl-zero",
                summary="Timeout zero",
                source="voice",
                timeout_s=0.0,
            )
        )
        _drain_qt_events()
        assert island.has_pending_confirm is False
        assert dispatched[-1] == ResolveConfirm(request_id="req-isl-zero", approved=False)
    finally:
        island.close()


def test_confirm_inline_deterministic_clock_fail_closed(qapp: QApplication) -> None:
    now = [100.0]
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)

    island = DynamicIslandWindow(bridge, clock=lambda: now[0])
    try:
        assert island._confirm_timer.timerType() == Qt.TimerType.PreciseTimer

        island.handle_ui_event(
            ConfirmRequested(
                request_id="req-det-1",
                summary="Ação determinística",
                source="voice",
                timeout_s=3.0,
            )
        )
        assert island.has_pending_confirm is True
        assert island._confirm_timer.isActive() is True
        assert "3s" in island.confirm_meta_label.text()

        # Advance 1s -> still pending, countdown updates to 2s
        now[0] = 101.0
        island._on_confirm_tick()
        assert island.has_pending_confirm is True
        assert "2s" in island.confirm_meta_label.text()
        assert dispatched == []

        # Sub-50ms early tick before deadline (delta=0.04 <= 0.05) -> fails closed immediately
        now[0] = 102.96
        island._on_confirm_tick()
        assert island.has_pending_confirm is False
        assert island.confirm_card.isHidden()
        assert island._confirm_timer.isActive() is False
        assert dispatched == [ResolveConfirm(request_id="req-det-1", approved=False)]
    finally:
        island.close()


def test_hover_expand_shows_coalesced_log_tail_without_typewriter(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    island = DynamicIslandWindow(bridge)
    try:
        # Emit more than MAX_RECENT_LOGS entries
        for i in range(MAX_RECENT_LOGS + 4):
            bridge.emit_event(
                LogAppended(
                    ts=time.time(),
                    speaker="Jarvis",
                    text=f"Mensagem instantânea número {i}",
                    level="info",
                )
            )
        _drain_qt_events()

        assert len(island.recent_logs) == MAX_RECENT_LOGS
        assert f"Mensagem instantânea número {MAX_RECENT_LOGS + 3}" in island.log_tail.toPlainText()
        assert "Mensagem instantânea número 0" not in island.log_tail.toPlainText()

        # Hover enter expands, leave collapses (no pending confirm)
        assert island.is_expanded is False
        enter = QEnterEvent(QPointF(10.0, 10.0), QPointF(10.0, 10.0), QPointF(10.0, 10.0))
        island.enterEvent(enter)
        assert island.is_expanded is True
        assert not island.expanded_container.isHidden()
        assert not island.log_tail.isHidden()

        island.leaveEvent(QEvent(QEvent.Type.Leave))
        assert island.is_expanded is False
        assert island.expanded_container.isHidden()
    finally:
        island.close()


def test_toggle_full_hud_shares_bridge_and_switches_windows(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    island, full_win, _toggle = create_hud_shell(bridge, mode="island")
    try:
        _drain_qt_events(20)
        assert island.isVisible() is True
        assert full_win.isVisible() is False

        # Emit an event while in island mode; BOTH windows share the same bridge
        bridge.emit_event(
            VoiceStateChanged(state="LISTENING", profile="speakers", muted=False)
        )
        bridge.emit_event(
            LogAppended(ts=time.time(), speaker="Jarvis", text="Estado compartilhado OK")
        )
        _drain_qt_events()

        assert island.mascot.voice_state == "LISTENING"
        assert full_win.voice_bar.current_state() == "LISTENING"
        assert "Estado compartilhado OK" in full_win.content_panel.session_log.log_text()

        # Toggle via island signal -> switches to HudMainWindow fallback
        island.toggle_full_hud_requested.emit()
        _drain_qt_events(20)
        assert island.isVisible() is False
        assert full_win.isVisible() is True

        # Toggle back via HudMainWindow signal -> returns to DynamicIslandWindow
        full_win.toggle_island_requested.emit()
        _drain_qt_events(20)
        assert island.isVisible() is True
        assert full_win.isVisible() is False
    finally:
        full_win.close_returns_to_island = False
        island.close()
        full_win.close()


def test_create_hud_shell_full_mode_starts_with_main_window(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    island, full_win, _toggle = create_hud_shell(
        bridge,
        title="Jarvis 3.0 — Custom",
        mode="full",
    )
    try:
        _drain_qt_events(20)
        assert island.isVisible() is False
        assert full_win.isVisible() is True
        assert full_win.windowTitle() == "Jarvis 3.0 — Custom"
    finally:
        full_win.close_returns_to_island = False
        island.close()
        full_win.close()


def test_island_return_phrases_normalize() -> None:
    assert is_island_return_command("volta ilha")
    assert is_island_return_command("Voltar à Ilha")
    assert is_island_return_command("mostra ilha")
    assert is_island_return_command("modo ilha")
    assert is_island_return_command("voltar island")
    assert not is_island_return_command("cria um plano")
    assert not is_island_return_command("ilha amanhã")


def test_full_hud_ilha_button_and_close_returns_to_island(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    dispatched: list[UiCommand] = []
    bridge.set_command_handler(dispatched.append)
    island, full_win, _toggle = create_hud_shell(bridge, mode="full")
    try:
        _drain_qt_events(20)
        assert full_win.close_returns_to_island is False
        assert full_win.island_mode_button.objectName() == "IslandModeButton"
        assert full_win.quit_button.text() == "Sair"
        assert full_win.restart_button.text() == "Reiniciar"
        assert island.quit_button.text() == "Sair"
        assert island.restart_button.text() == "Reiniciar"
        assert "Dynamic Island" in (full_win.island_mode_button.toolTip() or "")

        # Visible Ilha button → hide full, show island
        full_win.island_mode_button.click()
        _drain_qt_events(20)
        assert island.isVisible() is True
        assert full_win.isVisible() is False

        island.toggle_full_hud_requested.emit()
        _drain_qt_events(20)
        assert full_win.isVisible() is True

        # Window X shuts down instead of returning to the island
        full_win.close()
        _drain_qt_events(20)
        assert full_win.isVisible() is False
        assert any(isinstance(c, RequestShutdown) for c in dispatched)

        # Typed phrase also returns without Live SubmitUserText
        island.toggle_full_hud_requested.emit()
        _drain_qt_events(20)
        full_win.input_bar.line_edit.setText("volta ilha")
        full_win.input_bar.send_button.click()
        _drain_qt_events(20)
        assert island.isVisible() is True
        assert full_win.isVisible() is False
        assert not any(isinstance(c, SubmitUserText) for c in dispatched)
    finally:
        full_win.close_returns_to_island = False
        island.close()
        full_win.close()


def test_app_cli_hud_mode_flag_and_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    default_args = _parse_args([])
    assert default_args.hud_mode == "island"

    full_args = _parse_args(["--hud-mode", "full"])
    assert full_args.hud_mode == "full"

    captured: dict[str, Any] = {}

    class _FakeHudModule:
        @staticmethod
        def launch_hud(args: Any, *, title: str = "R2", mode: str = "island") -> int:
            captured["args_mode"] = args.hud_mode
            captured["kw_mode"] = mode
            captured["title"] = title
            return 0

    monkeypatch.setattr(
        "jarvis3.app.importlib.import_module",
        lambda name: _FakeHudModule if name == "jarvis3.hud.main_window" else None,
    )

    rc = app_main(["--hud-mode", "full", "--no-mic"])
    assert rc == 0
    assert captured == {"args_mode": "full", "kw_mode": "full", "title": "R2"}


def test_hud_and_dynamic_island_visible_titles_are_r2(qapp: QApplication) -> None:
    bridge = QtUiBridge()
    hud = HudMainWindow(bridge)
    island = DynamicIslandWindow(bridge)
    try:
        assert hud.windowTitle() == "R2"
        assert island.windowTitle() == "R2"
    finally:
        island.close()
        hud.close()
