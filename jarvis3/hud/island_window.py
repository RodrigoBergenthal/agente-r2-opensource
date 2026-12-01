"""Floating top-center Dynamic Island shell for Jarvis 3.0.

PyQt6 frameless, always-on-top, translucent pill that stays out of the taskbar
and avoids stealing focus on Windows while remaining 100% safe under
``QT_QPA_PLATFORM=offscreen``.

Positioning notes:
- Anchors to the top-center of ``QGuiApplication.primaryScreen().availableGeometry()``
  and tracks screen geometry changes automatically.
- Multi-monitor support is partial in MVP Slice 1 (always targets the primary
  screen; explicit monitor selection is deferred to a follow-up slice).

Concurrency & CPU rules:
- Receives immutable ``UiEvent`` objects thread-safely via
  ``QtUiBridge.event_received`` with ``Qt.ConnectionType.QueuedConnection``
  (also accepts ``NullUiBridge`` or direct ``handle_ui_event(event)`` calls).
- Zero continuous 60fps timers; only a single 1Hz ``QTimer`` runs while a
  ``ConfirmRequested`` prompt is pending, failing closed on timeout.
"""

from __future__ import annotations

import math
import sys
import time
from collections import deque
from typing import Callable

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QCloseEvent,
    QEnterEvent,
    QGuiApplication,
    QKeySequence,
    QMouseEvent,
    QScreen,
    QShortcut,
    QShowEvent,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis3.hud.bridge import NullUiBridge, UiBridgeProtocol
from jarvis3.hud.events import (
    AudioLevelSample,
    CancelJob,
    ConfirmRequested,
    ConfirmResolved,
    JobUpdated,
    LiveHealthUpdated,
    LogAppended,
    ResolveConfirm,
    VoiceStateChanged,
)
from jarvis3.hud.theme import ISLAND_STYLESHEET, PALETTE
from jarvis3.hud.widgets.mascot_widget import MascotWidget

ACTIVE_JOB_STATUSES = frozenset({"QUEUED", "RUNNING", "AWAITING_CONFIRM"})
MAX_RECENT_LOGS = 8
_COMPACT_WIDTH = 520
_EXPANDED_WIDTH = 430
_SW_SHOWNOACTIVATE = 4

_HEALTH_COLORS: dict[str, str] = {
    "ONLINE": PALETTE["success"],
    "RECONNECTING": PALETTE["warning"],
    "OFFLINE": PALETTE["danger"],
}


class _IslandJobRow(QFrame):
    """Compact single-line active job row with inline cancel button."""

    cancel_requested = pyqtSignal(str)

    def __init__(self, event: JobUpdated, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DynamicIslandJobRow")
        self.job_id = event.job_id

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 6, 4)
        layout.setSpacing(6)

        self.info_label = QLabel(self)
        self.info_label.setObjectName("DynamicIslandJobInfo")
        self.info_label.setWordWrap(False)

        self.cancel_button = QPushButton("Cancelar", self)
        self.cancel_button.setObjectName("DynamicIslandCancelJobButton")
        self.cancel_button.clicked.connect(lambda: self.cancel_requested.emit(self.job_id))

        layout.addWidget(self.info_label, 1)
        layout.addWidget(self.cancel_button)

        self.update_from_event(event)

    def update_from_event(self, event: JobUpdated) -> None:
        adapter_label = (
            f"{event.adapter}:{event.backend}" if event.backend else (event.adapter or "job")
        )
        stage_text = (event.stage or event.status or "RUNNING").strip()
        if len(stage_text) > 42:
            stage_text = stage_text[:39].rstrip() + "..."
        self.info_label.setText(f"{adapter_label} — {stage_text}")


class DynamicIslandWindow(QWidget):
    """Compact top-center Dynamic Island shell with inline confirm & live job strip."""

    toggle_full_hud_requested = pyqtSignal()
    quit_requested = pyqtSignal()
    restart_requested = pyqtSignal()

    def __init__(
        self,
        bridge: UiBridgeProtocol | None = None,
        *,
        parent: QWidget | None = None,
        top_margin: int = 8,
        clock: Callable[[], float] | None = None,
    ) -> None:
        super().__init__(parent)
        self.bridge: UiBridgeProtocol = bridge if bridge is not None else NullUiBridge()
        self._top_margin = max(0, int(top_margin))
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic

        self._expanded: bool = False
        self._pinned_by_click: bool = False

        # Pending confirmation state (fail-closed)
        self._pending_confirm_id: str | None = None
        self._pending_confirm_source: str = "voice"
        self._confirm_deadline: float = 0.0
        self._confirm_remaining_s: int = 0

        # Active jobs & coalesced log tail
        self._active_jobs: dict[str, JobUpdated] = {}
        self._job_rows: dict[str, _IslandJobRow] = {}
        self._recent_logs: deque[str] = deque(maxlen=MAX_RECENT_LOGS)

        # Live health state
        self._live_status: str = "ONLINE"
        self._reconnect_count: int = 0
        self._ledger_status: str = "ok"

        # Screen signal tracking
        self._connected_screen: QScreen | None = None
        self.suppress_quit_on_close = False

        # Window flags & attributes (non-activating, translucent, taskbar-free)
        self.setObjectName("DynamicIslandWindow")
        self.setWindowTitle("R2")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setStyleSheet(ISLAND_STYLESHEET)

        # Single 1Hz timer — active ONLY while a confirmation is pending
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._confirm_timer.setInterval(1000)
        self._confirm_timer.timeout.connect(self._on_confirm_tick)

        self._build_ui()
        self._connect_bridge()
        self._connect_screen_signals()
        self._sync_geometry()
        self.reposition_top_center()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 6)
        outer.setSpacing(0)

        self.capsule = QFrame(self)
        self.capsule.setObjectName("DynamicIslandCapsule")
        self.capsule.setProperty("expanded", False)
        self.capsule.setProperty("confirmPending", False)
        outer.addWidget(self.capsule)

        capsule_layout = QVBoxLayout(self.capsule)
        capsule_layout.setContentsMargins(10, 6, 10, 6)
        capsule_layout.setSpacing(6)

        # --- Compact pill row (always visible) ---
        compact_row = QHBoxLayout()
        compact_row.setContentsMargins(0, 0, 0, 0)
        compact_row.setSpacing(8)

        self.mascot = MascotWidget(self.capsule, size=30)

        self.voice_label = QLabel("IDLE", self.capsule)
        self.voice_label.setObjectName("DynamicIslandVoiceLabel")
        self.voice_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.jobs_badge = QLabel("", self.capsule)
        self.jobs_badge.setObjectName("DynamicIslandJobsBadge")
        self.jobs_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.jobs_badge.setVisible(False)

        self.health_dot = QLabel("●", self.capsule)
        self.health_dot.setObjectName("DynamicIslandHealthDot")
        self.health_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.health_tag = QLabel("ONLINE", self.capsule)
        self.health_tag.setObjectName("DynamicIslandHealthTag")
        self.health_tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.compact_hud_button = QPushButton("HUD", self.capsule)
        self.compact_hud_button.setObjectName("DynamicIslandCompactHudButton")
        self.compact_hud_button.setToolTip(
            "Abrir HUD completo (Ctrl+Shift+H)"
        )
        self.compact_hud_button.clicked.connect(self.toggle_full_hud_requested.emit)

        self.restart_button = QPushButton("Reiniciar", self.capsule)
        self.restart_button.setObjectName("DynamicIslandCompactHudButton")
        self.restart_button.setToolTip("Fecha, grava a memória da sessão e abre o R2 de novo")
        self.restart_button.clicked.connect(self.restart_requested.emit)

        self.quit_button = QPushButton("Sair", self.capsule)
        self.quit_button.setObjectName("DynamicIslandCompactHudButton")
        self.quit_button.setToolTip("Fecha o R2 e grava a memória da sessão")
        self.quit_button.clicked.connect(self.quit_requested.emit)

        compact_row.addWidget(self.mascot)
        compact_row.addWidget(self.voice_label)
        compact_row.addWidget(self.jobs_badge)
        compact_row.addStretch(1)
        compact_row.addWidget(self.health_dot)
        compact_row.addWidget(self.health_tag)
        compact_row.addWidget(self.compact_hud_button)
        compact_row.addWidget(self.restart_button)
        compact_row.addWidget(self.quit_button)

        capsule_layout.addLayout(compact_row)

        # --- Expanded drawer (hidden in compact pill mode) ---
        self.expanded_container = QWidget(self.capsule)
        self.expanded_container.setObjectName("DynamicIslandExpanded")
        expanded_layout = QVBoxLayout(self.expanded_container)
        expanded_layout.setContentsMargins(0, 2, 0, 2)
        expanded_layout.setSpacing(8)

        divider = QFrame(self.expanded_container)
        divider.setObjectName("DynamicIslandDivider")
        expanded_layout.addWidget(divider)

        # 1) Inline confirm card (hidden until ConfirmRequested)
        self.confirm_card = QFrame(self.expanded_container)
        self.confirm_card.setObjectName("DynamicIslandConfirmCard")
        confirm_layout = QVBoxLayout(self.confirm_card)
        confirm_layout.setContentsMargins(10, 8, 10, 8)
        confirm_layout.setSpacing(5)

        self.confirm_title_label = QLabel("CONFIRMAÇÃO HUMANA NECESSÁRIA", self.confirm_card)
        self.confirm_title_label.setObjectName("DynamicIslandConfirmTitle")

        self.confirm_summary_label = QLabel("", self.confirm_card)
        self.confirm_summary_label.setObjectName("DynamicIslandConfirmSummary")
        self.confirm_summary_label.setWordWrap(True)

        confirm_actions = QHBoxLayout()
        confirm_actions.setContentsMargins(0, 2, 0, 0)
        confirm_actions.setSpacing(6)

        self.confirm_meta_label = QLabel("", self.confirm_card)
        self.confirm_meta_label.setObjectName("DynamicIslandConfirmMeta")

        self.approve_button = QPushButton("Autorizar", self.confirm_card)
        self.approve_button.setObjectName("DynamicIslandApproveButton")
        self.approve_button.clicked.connect(lambda: self._resolve_confirm(True))

        self.deny_button = QPushButton("Negar", self.confirm_card)
        self.deny_button.setObjectName("DynamicIslandDenyButton")
        self.deny_button.clicked.connect(lambda: self._resolve_confirm(False))

        confirm_actions.addWidget(self.confirm_meta_label, 1)
        confirm_actions.addWidget(self.approve_button)
        confirm_actions.addWidget(self.deny_button)

        confirm_layout.addWidget(self.confirm_title_label)
        confirm_layout.addWidget(self.confirm_summary_label)
        confirm_layout.addLayout(confirm_actions)
        self.confirm_card.setVisible(False)
        expanded_layout.addWidget(self.confirm_card)

        # 2) Live job strip (hidden when 0 active jobs)
        self.jobs_strip = QFrame(self.expanded_container)
        self.jobs_strip.setObjectName("DynamicIslandJobsStrip")
        jobs_strip_layout = QVBoxLayout(self.jobs_strip)
        jobs_strip_layout.setContentsMargins(8, 6, 8, 6)
        jobs_strip_layout.setSpacing(4)

        jobs_header = QLabel("JOBS ATIVOS", self.jobs_strip)
        jobs_header.setObjectName("DynamicIslandSectionLabel")
        jobs_strip_layout.addWidget(jobs_header)

        self._jobs_list_layout = QVBoxLayout()
        self._jobs_list_layout.setContentsMargins(0, 0, 0, 0)
        self._jobs_list_layout.setSpacing(4)
        jobs_strip_layout.addLayout(self._jobs_list_layout)
        self.jobs_strip.setVisible(False)
        expanded_layout.addWidget(self.jobs_strip)

        # 3) Compact Live health line
        self.health_line_label = QLabel("", self.expanded_container)
        self.health_line_label.setObjectName("DynamicIslandHealthLine")
        expanded_layout.addWidget(self.health_line_label)

        # 4) Coalesced log tail (last ~8 entries, instant, zero typewriter)
        self.log_box = QFrame(self.expanded_container)
        self.log_box.setObjectName("DynamicIslandLogBox")
        log_layout = QVBoxLayout(self.log_box)
        log_layout.setContentsMargins(8, 6, 8, 6)
        log_layout.setSpacing(4)

        log_header = QLabel("ATIVIDADE RECENTE", self.log_box)
        log_header.setObjectName("DynamicIslandSectionLabel")
        log_layout.addWidget(log_header)

        self.log_tail = QPlainTextEdit(self.log_box)
        self.log_tail.setObjectName("DynamicIslandLogTail")
        self.log_tail.setReadOnly(True)
        self.log_tail.setPlaceholderText("Sem eventos recentes.")
        self.log_tail.setMaximumHeight(96)
        log_layout.addWidget(self.log_tail)
        expanded_layout.addWidget(self.log_box)

        # 5) Footer with "HUD Completo" fallback button
        footer_row = QHBoxLayout()
        footer_row.setContentsMargins(0, 0, 0, 0)
        footer_row.setSpacing(6)
        footer_row.addStretch(1)

        self.full_hud_button = QPushButton("HUD Completo", self.expanded_container)
        self.full_hud_button.setObjectName("DynamicIslandFullHudButton")
        self.full_hud_button.setToolTip(
            "Abrir HUD completo (Ctrl+Shift+H)"
        )
        self.full_hud_button.clicked.connect(self.toggle_full_hud_requested.emit)
        footer_row.addWidget(self.full_hud_button)

        expanded_layout.addLayout(footer_row)

        self.expanded_container.setVisible(False)
        capsule_layout.addWidget(self.expanded_container)

        # Shortcuts
        self.shortcut_toggle_hud = QShortcut(QKeySequence("Ctrl+Shift+H"), self)
        self.shortcut_toggle_hud.activated.connect(self.toggle_full_hud_requested.emit)

        self.shortcut_escape = QShortcut(QKeySequence("Escape"), self)
        self.shortcut_escape.activated.connect(self._on_escape_shortcut)

        self._refresh_health_views()

    def _connect_bridge(self) -> None:
        event_signal = getattr(self.bridge, "event_received", None)
        if event_signal is not None and hasattr(event_signal, "connect"):
            event_signal.connect(
                self._on_ui_event,
                Qt.ConnectionType.QueuedConnection,
            )
        ready_event = getattr(self.bridge, "ready_event", None)
        if ready_event is not None and hasattr(ready_event, "set"):
            ready_event.set()

    def _connect_screen_signals(self) -> None:
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.primaryScreenChanged.connect(self._on_primary_screen_changed)
        self._bind_screen(QGuiApplication.primaryScreen())

    def _bind_screen(self, screen: QScreen | None) -> None:
        if self._connected_screen is not None:
            try:
                self._connected_screen.geometryChanged.disconnect(self._on_screen_geometry_changed)
            except (TypeError, RuntimeError):
                pass
            try:
                self._connected_screen.availableGeometryChanged.disconnect(
                    self._on_screen_geometry_changed
                )
            except (TypeError, RuntimeError):
                pass
            self._connected_screen = None

        if screen is not None:
            screen.geometryChanged.connect(self._on_screen_geometry_changed)
            screen.availableGeometryChanged.connect(self._on_screen_geometry_changed)
            self._connected_screen = screen

    def _on_primary_screen_changed(self, screen: QScreen | None) -> None:
        self._bind_screen(screen)
        self.reposition_top_center()

    def _on_screen_geometry_changed(self, _geometry: object) -> None:
        self.reposition_top_center()

    # ------------------------------------------------------------------
    # Public Properties & Testable API
    # ------------------------------------------------------------------

    @property
    def is_expanded(self) -> bool:
        """Whether the Dynamic Island drawer is currently expanded."""
        return self._expanded

    @property
    def has_pending_confirm(self) -> bool:
        """Whether a fail-closed confirmation prompt is currently active."""
        return self._pending_confirm_id is not None

    @property
    def active_job_count(self) -> int:
        """Number of currently active background jobs."""
        return len(self._active_jobs)

    @property
    def recent_logs(self) -> list[str]:
        """Coalesced tail of recent log entries (up to MAX_RECENT_LOGS)."""
        return list(self._recent_logs)

    def set_expanded(self, expanded: bool) -> None:
        """Expand or collapse the island drawer.

        Refuses to collapse while a confirmation request is pending.
        """
        target = bool(expanded)
        if not target and self.has_pending_confirm:
            return
        if not target:
            self._pinned_by_click = False

        if target == self._expanded and self.expanded_container.isVisible() == target:
            return

        self._expanded = target
        self.expanded_container.setVisible(target)
        self.capsule.setProperty("expanded", target)
        self._repolish(self.capsule)
        self._sync_geometry()
        self.reposition_top_center()

    def reposition_top_center(self) -> None:
        """Anchor the pill at top-center of the primary screen's available geometry."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        width = max(self.width(), self.sizeHint().width())
        x = geo.x() + max(0, (geo.width() - width) // 2)
        y = geo.y() + self._top_margin
        self.move(x, y)

    def handle_ui_event(self, event: object) -> None:
        """Apply an immutable UiEvent directly (safe for tests and bridge slots)."""
        if isinstance(event, VoiceStateChanged):
            self._apply_voice_state(event)
        elif isinstance(event, AudioLevelSample):
            self.mascot.set_audio_level(event.rms_norm)
        elif isinstance(event, JobUpdated):
            self._apply_job_updated(event)
        elif isinstance(event, LiveHealthUpdated):
            self._apply_live_health(event)
        elif isinstance(event, LogAppended):
            self._apply_log_appended(event)
        elif isinstance(event, ConfirmRequested):
            self._apply_confirm_requested(event)
        elif isinstance(event, ConfirmResolved):
            self._apply_confirm_resolved(event)

    # ------------------------------------------------------------------
    # Event Handlers (Internal)
    # ------------------------------------------------------------------

    def _on_ui_event(self, event: object) -> None:
        self.handle_ui_event(event)

    def _apply_voice_state(self, event: VoiceStateChanged) -> None:
        self.mascot.set_voice_state(event.state, muted=event.muted)
        self.voice_label.setText(self.mascot.voice_state)

    def _apply_job_updated(self, event: JobUpdated) -> None:
        status = (event.status or "RUNNING").strip().upper()
        if status in ACTIVE_JOB_STATUSES:
            self._active_jobs[event.job_id] = event
            row = self._job_rows.get(event.job_id)
            if row is None:
                row = _IslandJobRow(event, parent=self.jobs_strip)
                row.cancel_requested.connect(self._on_cancel_job_clicked)
                self._job_rows[event.job_id] = row
                self._jobs_list_layout.addWidget(row)
            else:
                row.update_from_event(event)
        else:
            self._active_jobs.pop(event.job_id, None)
            row = self._job_rows.pop(event.job_id, None)
            if row is not None:
                self._jobs_list_layout.removeWidget(row)
                row.deleteLater()

        count = len(self._active_jobs)
        if count > 0:
            label = "1 job" if count == 1 else f"{count} jobs"
            self.jobs_badge.setText(label)
            self.jobs_badge.setVisible(True)
            self.jobs_strip.setVisible(True)
        else:
            self.jobs_badge.setText("")
            self.jobs_badge.setVisible(False)
            self.jobs_strip.setVisible(False)

        self._sync_geometry()
        self.reposition_top_center()

    def _on_cancel_job_clicked(self, job_id: str) -> None:
        self.bridge.dispatch_command(CancelJob(job_id=job_id))

    def _apply_live_health(self, event: LiveHealthUpdated) -> None:
        self._live_status = (event.status or "ONLINE").strip().upper()
        self._reconnect_count = max(0, int(event.reconnect_count))
        self._ledger_status = (event.ledger_status or "ok").strip()
        self._refresh_health_views()

    def _refresh_health_views(self) -> None:
        color = _HEALTH_COLORS.get(self._live_status, PALETTE["text_secondary"])
        self.health_dot.setStyleSheet(f"color: {color};")
        self.health_tag.setText(self._live_status)
        self.health_line_label.setText(
            f"Live: {self._live_status} | recon:{self._reconnect_count} | ledger:{self._ledger_status}"
        )

    def _apply_log_appended(self, event: LogAppended) -> None:
        text = (event.text or "").strip()
        if not text:
            return
        speaker = (event.speaker or "sys").strip()
        line = f"{speaker}: {text}"
        self._recent_logs.append(line)
        self.log_tail.setPlainText("\n".join(self._recent_logs))

    def _apply_confirm_requested(self, event: ConfirmRequested) -> None:
        timeout_s = float(event.timeout_s)
        if timeout_s <= 0.0:
            # Fail-closed immediately on non-positive timeout
            self._clear_confirm_state()
            self.bridge.dispatch_command(
                ResolveConfirm(request_id=event.request_id, approved=False)
            )
            return

        self._pending_confirm_id = event.request_id
        self._pending_confirm_source = (event.source or "voice").strip()
        self._confirm_deadline = self._clock() + timeout_s
        self._confirm_remaining_s = max(1, int(math.ceil(timeout_s)))

        self.confirm_summary_label.setText(event.summary or "Confirmar ação destrutiva?")
        self._update_confirm_meta_label()
        self.confirm_card.setVisible(True)
        self.capsule.setProperty("confirmPending", True)
        self._repolish(self.capsule)

        self._confirm_timer.start()

        self.set_expanded(True)
        self._sync_geometry()
        self.reposition_top_center()

    def _apply_confirm_resolved(self, event: ConfirmResolved) -> None:
        if self._pending_confirm_id == event.request_id:
            self._clear_confirm_state()

    def _on_confirm_tick(self) -> None:
        if self._pending_confirm_id is None:
            self._confirm_timer.stop()
            return
        delta = self._confirm_deadline - self._clock()
        if delta <= 0.05:
            # Fail-closed on timeout expiration (absorbs sub-50ms timer jitter)
            self._resolve_confirm(False)
            return
        self._confirm_remaining_s = max(1, int(math.ceil(delta)))
        self._update_confirm_meta_label()

    def _update_confirm_meta_label(self) -> None:
        self.confirm_meta_label.setText(
            f"Origem: {self._pending_confirm_source}  |  {self._confirm_remaining_s}s"
        )

    def _resolve_confirm(self, approved: bool) -> None:
        if self._pending_confirm_id is None:
            return
        request_id = self._pending_confirm_id
        self._clear_confirm_state()
        self.bridge.dispatch_command(
            ResolveConfirm(request_id=request_id, approved=bool(approved))
        )

    def _clear_confirm_state(self) -> None:
        self._pending_confirm_id = None
        self._confirm_deadline = 0.0
        self._confirm_remaining_s = 0
        if self._confirm_timer.isActive():
            self._confirm_timer.stop()
        self.confirm_card.setVisible(False)
        self.capsule.setProperty("confirmPending", False)
        self._repolish(self.capsule)
        self._sync_geometry()
        self.reposition_top_center()

    def _on_escape_shortcut(self) -> None:
        if self.has_pending_confirm:
            self._resolve_confirm(False)

    # ------------------------------------------------------------------
    # Qt Interaction & Lifecycle Overrides
    # ------------------------------------------------------------------

    def enterEvent(self, event: QEnterEvent) -> None:
        super().enterEvent(event)
        self.set_expanded(True)

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
        if not self.has_pending_confirm and not self._pinned_by_click:
            self.set_expanded(False)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, QPushButton):
                if self._expanded:
                    if not self.has_pending_confirm:
                        self._pinned_by_click = False
                        self.set_expanded(False)
                else:
                    self._pinned_by_click = True
                    self.set_expanded(True)
                event.accept()
                return
        super().mousePressEvent(event)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._apply_win32_no_activate()
        self.reposition_top_center()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._confirm_timer.isActive():
            self._confirm_timer.stop()
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            try:
                app.primaryScreenChanged.disconnect(self._on_primary_screen_changed)
            except (TypeError, RuntimeError):
                pass
        self._bind_screen(None)
        if not self.suppress_quit_on_close:
            self.quit_requested.emit()
        event.accept()

    def _sync_geometry(self) -> None:
        target_w = _EXPANDED_WIDTH if self._expanded else _COMPACT_WIDTH
        self.setFixedWidth(target_w)
        self.adjustSize()

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        style = widget.style()
        if style is not None:
            style.unpolish(widget)
            style.polish(widget)

    def _apply_win32_no_activate(self) -> None:
        """Reinforce non-activating show on native Windows (no-op on offscreen/other OS)."""
        if sys.platform != "win32":
            return
        if QGuiApplication.platformName().lower() != "windows":
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
        except Exception:
            pass


__all__ = ["DynamicIslandWindow"]
