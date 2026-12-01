"""Main window for the minimal Jarvis 3.0 HUD.

Composes the 6 wireframe blocks from docs/JARVIS_3.0_UI_E_UX.md:
1. VoiceBar (header row 1)
2. ProjectBadge + LiveHealthBadge (header row 2)
3. JobsPanel (left pane of horizontal QSplitter)
4. ContentPanel (right pane of horizontal QSplitter: markdown + instant log)
5. ConfirmBanner (hidden until ConfirmRequested)
6. InputBar (footer text input + static drag-and-drop)

Concurrency rules:
- All Runtime -> UI events arrive via QtUiBridge.event_received with QueuedConnection.
- All UI -> Runtime actions leave as immutable UiCommand via bridge.dispatch_command.
- No manual event-loop pumping, no worker-thread timers, and clean shutdown via RequestShutdown.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QMainWindow,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from jarvis3.hud.bridge import QtUiBridge
from jarvis3.hud.island_window import DynamicIslandWindow
from jarvis3.hud.events import (
    AudioLevelSample,
    ConfirmRequested,
    ConfirmResolved,
    ContentReady,
    InterruptSpeech,
    JobUpdated,
    LiveHealthUpdated,
    LogAppended,
    OpenJobArtifact,
    ProjectChanged,
    RequestShutdown,
    ToggleMute,
    TogglePTT,
    VoiceStateChanged,
)
from jarvis3.hud.theme import HUD_STYLESHEET
from jarvis3.hud.widgets import (
    ConfirmBanner,
    ContentPanel,
    InputBar,
    JobsPanel,
    LiveHealthBadge,
    ProjectBadge,
    VoiceBar,
)

logger = logging.getLogger(__name__)


class HudMainWindow(QMainWindow):
    """Single clean window for Jarvis 3.0 voice + background jobs HUD."""

    toggle_island_requested = pyqtSignal()
    quit_requested = pyqtSignal()
    restart_requested = pyqtSignal()

    def __init__(
        self,
        bridge: QtUiBridge,
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self._shutdown_dispatched = False
        # When True (create_hud_shell), window X returns to Dynamic Island
        # instead of RequestShutdown. Standalone / quit path sets False.
        self.close_returns_to_island = False

        self.setObjectName("HudMainWindow")
        self.setWindowTitle("R2")
        self.setMinimumSize(960, 620)
        self.resize(1160, 740)
        self.setStyleSheet(HUD_STYLESHEET)

        central = QWidget(self)
        central.setObjectName("HudCentralWidget")
        self.setCentralWidget(central)

        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(10, 8, 10, 8)
        root_layout.setSpacing(6)

        # Header row 1: VoiceBar
        header_bar = QFrame(central)
        header_bar.setObjectName("HeaderBar")
        header_layout = QHBoxLayout(header_bar)
        header_layout.setContentsMargins(6, 4, 6, 4)
        header_layout.setSpacing(8)
        self.voice_bar = VoiceBar(header_bar)
        header_layout.addWidget(self.voice_bar, 1)
        root_layout.addWidget(header_bar)

        # Header row 2: ProjectBadge + Ilha + LiveHealthBadge
        status_strip = QFrame(central)
        status_strip.setObjectName("StatusStrip")
        status_layout = QHBoxLayout(status_strip)
        status_layout.setContentsMargins(6, 4, 6, 4)
        status_layout.setSpacing(12)
        self.project_badge = ProjectBadge(status_strip)
        self.island_mode_button = QPushButton("Ilha", status_strip)
        self.island_mode_button.setObjectName("IslandModeButton")
        self.island_mode_button.setToolTip(
            "Voltar à Dynamic Island (Ctrl+Shift+H)"
        )
        self.island_mode_button.clicked.connect(self.toggle_island_requested.emit)
        self.restart_button = QPushButton("Reiniciar", status_strip)
        self.restart_button.setObjectName("IslandModeButton")
        self.restart_button.setToolTip(
            "Fecha, grava a memória da sessão e abre o R2 de novo"
        )
        self.quit_button = QPushButton("Sair", status_strip)
        self.quit_button.setObjectName("IslandModeButton")
        self.quit_button.setToolTip("Fecha o R2 e grava a memória da sessão")
        self.quit_button.clicked.connect(self._request_quit)
        self.restart_button.clicked.connect(self.restart_requested.emit)
        self.live_health_badge = LiveHealthBadge(status_strip)
        status_layout.addWidget(self.project_badge)
        status_layout.addStretch(1)
        status_layout.addWidget(self.island_mode_button)
        status_layout.addWidget(self.restart_button)
        status_layout.addWidget(self.quit_button)
        status_layout.addWidget(self.live_health_badge)
        root_layout.addWidget(status_strip)

        # Body: horizontal QSplitter with JobsPanel (left) + ContentPanel (right)
        self.body_splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self.body_splitter.setObjectName("BodySplitter")
        self.jobs_panel = JobsPanel(self.body_splitter)
        self.content_panel = ContentPanel(self.body_splitter)
        self.body_splitter.addWidget(self.jobs_panel)
        self.body_splitter.addWidget(self.content_panel)
        self.body_splitter.setStretchFactor(0, 2)
        self.body_splitter.setStretchFactor(1, 3)
        self.body_splitter.setSizes([380, 740])
        root_layout.addWidget(self.body_splitter, 1)

        # Footer: ConfirmBanner (hidden until ConfirmRequested) + InputBar
        self.confirm_banner = ConfirmBanner(central)
        self.input_bar = InputBar(central)
        root_layout.addWidget(self.confirm_banner)
        root_layout.addWidget(self.input_bar)

        # Runtime -> UI (strictly QueuedConnection for thread safety)
        self.bridge.event_received.connect(
            self._on_ui_event,
            Qt.ConnectionType.QueuedConnection,
        )

        # UI -> Runtime commands
        self.voice_bar.command_requested.connect(self.bridge.dispatch_command)
        self.voice_bar.ptt_toggled.connect(
            lambda active: self.bridge.dispatch_command(TogglePTT(active=active))
        )
        self.jobs_panel.command_requested.connect(self.bridge.dispatch_command)
        self.jobs_panel.open_artifact_requested.connect(
            lambda jid: self.bridge.dispatch_command(OpenJobArtifact(job_id=jid))
        )
        self.confirm_banner.command_requested.connect(self.bridge.dispatch_command)
        self.input_bar.command_requested.connect(self.bridge.dispatch_command)
        self.input_bar.toggle_island_requested.connect(self.toggle_island_requested.emit)

        # Keyboard shortcuts
        self.shortcut_mute = QShortcut(QKeySequence("F4"), self)
        self.shortcut_mute.activated.connect(self._on_shortcut_mute)

        self.shortcut_escape = QShortcut(QKeySequence("Escape"), self)
        self.shortcut_escape.activated.connect(self._on_shortcut_escape)

        self.shortcut_focus_input = QShortcut(QKeySequence("Ctrl+K"), self)
        self.shortcut_focus_input.activated.connect(self.input_bar.focus_input)

        self.shortcut_toggle_island = QShortcut(QKeySequence("Ctrl+Shift+H"), self)
        self.shortcut_toggle_island.activated.connect(self.toggle_island_requested.emit)

        # Signal readiness via threading.Event (never read widget state from worker threads)
        self.bridge.ready_event.set()

    def _on_shortcut_mute(self) -> None:
        self.bridge.dispatch_command(ToggleMute())

    def _on_shortcut_escape(self) -> None:
        if self.confirm_banner.is_active():
            self.confirm_banner.resolve(False)
        else:
            self.bridge.dispatch_command(InterruptSpeech())

    def _on_ui_event(self, event: object) -> None:
        if isinstance(event, VoiceStateChanged):
            self.voice_bar.update_state(event)
        elif isinstance(event, AudioLevelSample):
            self.voice_bar.update_level(event.rms_norm)
        elif isinstance(event, ProjectChanged):
            self.project_badge.update_project(event)
        elif isinstance(event, LiveHealthUpdated):
            self.live_health_badge.update_health(event)
        elif isinstance(event, JobUpdated):
            self.jobs_panel.update_job(event)
        elif isinstance(event, ContentReady):
            self.content_panel.show_content(event)
        elif isinstance(event, LogAppended):
            self.content_panel.append_log(event)
        elif isinstance(event, ConfirmRequested):
            self.confirm_banner.show_request(event)
        elif isinstance(event, ConfirmResolved):
            self.confirm_banner.clear_if_matches(event.request_id)

    def _request_quit(self) -> None:
        """X and Sair end the process. Ilha is the control that only hides this window."""
        self.close_returns_to_island = False
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        # Ilha / Ctrl+Shift+H return to the island. X and Sair shut the process down
        # so the session digest is flushed. close_returns_to_island stays for tests
        # that still want the old hide-on-X behavior.
        if self.close_returns_to_island:
            self.toggle_island_requested.emit()
            event.ignore()
            return
        if not self._shutdown_dispatched:
            self._shutdown_dispatched = True
            self.bridge.dispatch_command(RequestShutdown())
            self.quit_requested.emit()
        event.accept()


def create_hud_shell(
    bridge: QtUiBridge,
    *,
    title: str = "R2",
    mode: str = "island",
) -> tuple[DynamicIslandWindow, HudMainWindow, Callable[[], None]]:
    """Instantiate both DynamicIslandWindow and HudMainWindow sharing one QtUiBridge.

    Returns ``(island, full_window, toggle_view)`` with initial visibility set
    according to ``mode`` (``"island"`` or ``"full"``).
    """
    normalized_mode = (mode or "island").strip().lower()
    if normalized_mode not in ("island", "full"):
        raise ValueError(f"Unsupported HUD mode: {mode!r} (expected 'island' or 'full')")

    island = DynamicIslandWindow(bridge)
    full_window = HudMainWindow(bridge)
    full_window.setWindowTitle(title)
    full_window.close_returns_to_island = False

    def _toggle_view() -> None:
        if full_window.isVisible():
            full_window.hide()
            island.show()
            island.reposition_top_center()
        else:
            island.hide()
            full_window.show()
            full_window.raise_()
            full_window.activateWindow()

    island.toggle_full_hud_requested.connect(_toggle_view)
    full_window.toggle_island_requested.connect(_toggle_view)

    if normalized_mode == "full":
        island.hide()
        full_window.show()
    else:
        full_window.hide()
        island.show()
        island.reposition_top_center()

    return island, full_window, _toggle_view


def launch_hud(
    args: Any,
    *,
    title: str = "R2",
    mode: str | None = None,
) -> int:
    """Start Jarvis 3.0 with the graphical HUD (Qt main thread + asyncio worker).

    ``args`` is the argparse Namespace from ``jarvis3.app.main`` (``--data-dir``,
    ``--hotkeys``, ``--no-mic``, ``--hud-mode``, …). Returns a process exit code.
    """
    # Import lazily so headless imports never pull this path's side effects early.
    from jarvis3.app import JarvisApp

    effective_mode = mode if mode is not None else getattr(args, "hud_mode", "island")

    qt_app = QApplication.instance()
    if qt_app is None:
        qt_app = QApplication([])

    bridge = QtUiBridge()
    jarvis = JarvisApp(
        data_dir=getattr(args, "data_dir", None),
        bridge=bridge,
        enable_hotkeys=bool(getattr(args, "hotkeys", False)),
        enable_mic_loop=not bool(getattr(args, "no_mic", False)),
    )

    island, full_window, _toggle_view = create_hud_shell(
        bridge,
        title=title,
        mode=effective_mode,
    )
    bridge.ready_event.set()

    exit_state = {"started": False, "restart": False}

    def _exit_app(*, restart: bool) -> None:
        if exit_state["started"]:
            return
        exit_state["started"] = True
        exit_state["restart"] = restart
        full_window.close_returns_to_island = False
        bridge.dispatch_command(RequestShutdown())
        qt_app.quit()

    island.quit_requested.connect(lambda: _exit_app(restart=False))
    island.restart_requested.connect(lambda: _exit_app(restart=True))
    full_window.quit_requested.connect(lambda: _exit_app(restart=False))
    full_window.restart_requested.connect(lambda: _exit_app(restart=True))

    loop_holder: dict[str, Any] = {"loop": None, "error": None}

    def _runtime_thread() -> None:
        loop = asyncio.new_event_loop()
        loop_holder["loop"] = loop
        asyncio.set_event_loop(loop)

        async def _run() -> None:
            await jarvis.run_forever()

        try:
            loop.run_until_complete(_run())
        except Exception as exc:
            logger.exception("Jarvis runtime crashed")
            loop_holder["error"] = exc
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            # Ensure Qt quits if the runtime dies before the window closes.
            qt_app.quit()

    worker = threading.Thread(
        target=_runtime_thread,
        name="jarvis3-runtime",
        daemon=True,
    )
    worker.start()

    try:
        exit_code = int(qt_app.exec())
    finally:
        # Window close events during teardown must not spawn another exit.
        exit_state["started"] = True
        full_window.close_returns_to_island = False
        full_window._shutdown_dispatched = True
        island.suppress_quit_on_close = True
        island.close()
        full_window.close()
        jarvis.request_shutdown()
        worker.join(timeout=15.0)
    if exit_state["restart"] and loop_holder["error"] is None:
        _spawn_jarvis_restart()
        return 0
    if loop_holder["error"] is not None and exit_code == 0:
        return 1
    return exit_code


def _spawn_jarvis_restart() -> None:
    """Start a fresh Jarvis process with the same CLI args, then let this one exit."""
    command = [sys.executable, "-m", "jarvis3.app", *sys.argv[1:]]
    subprocess.Popen(command, cwd=os.getcwd())


__all__ = ["HudMainWindow", "create_hud_shell", "launch_hud"]
