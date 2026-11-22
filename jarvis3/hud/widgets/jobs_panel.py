from __future__ import annotations

import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from jarvis3.hud.events import CancelJob, JobUpdated

MAX_VISIBLE_JOBS = 10
ACTIVE_JOB_STATUSES = frozenset({"QUEUED", "RUNNING", "AWAITING_CONFIRM"})
TERMINAL_JOB_STATUSES = frozenset({"DONE", "FAILED", "CANCELLED"})

_STATUS_COLORS: dict[str, str] = {
    "QUEUED": "#9ca3af",
    "RUNNING": "#3b82f6",
    "AWAITING_CONFIRM": "#f59e0b",
    "DONE": "#22c55e",
    "FAILED": "#ef4444",
    "CANCELLED": "#6b7280",
}


class _JobCard(QFrame):
    """Single compact job card inside JobsPanel."""

    cancel_clicked = pyqtSignal(str)
    open_clicked = pyqtSignal(str)

    def __init__(self, event: JobUpdated, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("JobCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self.job_id: str = event.job_id
        self.status: str = (event.status or "RUNNING").upper()
        self.started_at: float = float(event.started_at or 0.0)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("JobTitleLabel")

        self.status_label = QLabel(self)
        self.status_label.setObjectName("JobStatusLabel")

        top_row.addWidget(self.title_label, 1)
        top_row.addWidget(self.status_label)

        self.stage_label = QLabel(self)
        self.stage_label.setObjectName("JobStageLabel")
        self.stage_label.setWordWrap(True)

        actions_row = QHBoxLayout()
        actions_row.setContentsMargins(0, 0, 0, 0)
        actions_row.setSpacing(6)

        self.cancel_button = QPushButton("Cancelar", self)
        self.cancel_button.setObjectName("CancelJobButton")
        self.cancel_button.clicked.connect(lambda: self.cancel_clicked.emit(self.job_id))

        self.open_button = QPushButton("Abrir no Painel", self)
        self.open_button.setObjectName("OpenArtifactButton")
        self.open_button.clicked.connect(lambda: self.open_clicked.emit(self.job_id))

        actions_row.addWidget(self.cancel_button)
        actions_row.addWidget(self.open_button)
        actions_row.addStretch(1)

        root.addLayout(top_row)
        root.addWidget(self.stage_label)
        root.addLayout(actions_row)

        self.apply_event(event)

    def apply_event(self, event: JobUpdated) -> None:
        self.status = (event.status or "RUNNING").upper()
        if event.started_at:
            self.started_at = float(event.started_at)

        adapter_text = f"{event.adapter}:{event.backend}" if event.backend else event.adapter
        self.title_label.setText(f"#{event.job_id}  {adapter_text}")
        self.stage_label.setText(event.stage or "")
        self.stage_label.setVisible(bool(event.stage))

        is_active = self.status in ACTIVE_JOB_STATUSES
        self.cancel_button.setVisible(is_active)
        self.cancel_button.setEnabled(is_active)

        self.open_button.setVisible(bool(event.has_artifact))
        self.refresh_elapsed()

    def refresh_elapsed(self) -> None:
        color = _STATUS_COLORS.get(self.status, "#9ca3af")
        if self.status in ACTIVE_JOB_STATUSES and self.started_at > 0:
            elapsed = max(0, int(time.time() - self.started_at))
            text = f"[{self.status} {elapsed}s]"
        else:
            text = f"[{self.status}]"
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color}; font-weight: bold;")


class JobsPanel(QWidget):
    """Scrollable list of active/recent jobs (max 10 visible cards)."""

    command_requested = pyqtSignal(object)
    open_artifact_requested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("JobsPanel")

        self._cards: dict[str, _JobCard] = {}
        self._order: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        self.header_label = QLabel("JOBS ATIVOS (0)", self)
        self.header_label.setObjectName("JobsHeaderLabel")
        root.addWidget(self.header_label)

        self.scroll_area = QScrollArea(self)
        self.scroll_area.setObjectName("JobsScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._container = QWidget(self.scroll_area)
        self._cards_layout = QVBoxLayout(self._container)
        self._cards_layout.setContentsMargins(2, 2, 2, 2)
        self._cards_layout.setSpacing(6)
        self._cards_layout.addStretch(1)

        self.scroll_area.setWidget(self._container)
        root.addWidget(self.scroll_area, 1)

        # Single 1 Hz timer active ONLY while >= 1 job is in an active state.
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._on_elapsed_tick)

    def _on_cancel_clicked(self, job_id: str) -> None:
        self.command_requested.emit(CancelJob(job_id=job_id))

    def _on_elapsed_tick(self) -> None:
        for card in self._cards.values():
            if card.status in ACTIVE_JOB_STATUSES:
                card.refresh_elapsed()

    def _evict_if_needed(self) -> None:
        while len(self._order) > MAX_VISIBLE_JOBS:
            evict_id: str | None = None
            for jid in self._order:
                card = self._cards.get(jid)
                if card is not None and card.status in TERMINAL_JOB_STATUSES:
                    evict_id = jid
                    break
            if evict_id is None:
                evict_id = self._order[0]
            self._order.remove(evict_id)
            card = self._cards.pop(evict_id, None)
            if card is not None:
                self._cards_layout.removeWidget(card)
                card.deleteLater()

    def _sync_header_and_timer(self) -> None:
        active_count = sum(
            1 for card in self._cards.values() if card.status in ACTIVE_JOB_STATUSES
        )
        self.header_label.setText(f"JOBS ATIVOS ({active_count})")
        if active_count > 0:
            if not self._elapsed_timer.isActive():
                self._elapsed_timer.start()
        elif self._elapsed_timer.isActive():
            self._elapsed_timer.stop()

    def update_job(self, event: JobUpdated) -> None:
        card = self._cards.get(event.job_id)
        if card is None:
            card = _JobCard(event, parent=self._container)
            card.cancel_clicked.connect(self._on_cancel_clicked)
            card.open_clicked.connect(self.open_artifact_requested.emit)
            self._cards[event.job_id] = card
            self._order.append(event.job_id)
            # Insert at top (most recent first), before the trailing stretch.
            self._cards_layout.insertWidget(0, card)
            self._evict_if_needed()
        else:
            card.apply_event(event)
        self._sync_header_and_timer()

    def job_count(self) -> int:
        return len(self._cards)

    def get_job_status(self, job_id: str) -> str | None:
        card = self._cards.get(job_id)
        return card.status if card is not None else None

    def get_job_card(self, job_id: str) -> _JobCard | None:
        return self._cards.get(job_id)
