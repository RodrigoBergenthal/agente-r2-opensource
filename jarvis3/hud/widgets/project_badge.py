from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget

from jarvis3.hud.events import LiveHealthUpdated, ProjectChanged

_HEALTH_COLORS: dict[str, str] = {
    "ONLINE": "#22c55e",
    "RECONNECTING": "#f97316",
    "OFFLINE": "#ef4444",
}


class ProjectBadge(QWidget):
    """Displays active project name, workspace lock state and path tooltip."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ProjectBadge")

        self._name: str = "sem projeto"
        self._path: str = ""
        self._locked_by_job_id: str = ""

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        self.prefix_label = QLabel("Projeto:", self)
        self.prefix_label.setObjectName("ProjectPrefixLabel")

        self.project_label = QLabel("📁 sem projeto", self)
        self.project_label.setObjectName("ProjectNameLabel")

        self.lock_label = QLabel("(lock: livre)", self)
        self.lock_label.setObjectName("ProjectLockLabel")

        layout.addWidget(self.prefix_label)
        layout.addWidget(self.project_label)
        layout.addWidget(self.lock_label)
        layout.addStretch(1)

    def update_project(self, event: ProjectChanged) -> None:
        self._name = event.name or "sem projeto"
        self._path = event.path or ""
        self._locked_by_job_id = event.locked_by_job_id or ""

        self.project_label.setText(f"📁 {self._name}")
        if self._locked_by_job_id:
            self.lock_label.setText(f"(lock: em uso por {self._locked_by_job_id})")
            self.lock_label.setStyleSheet("color: #f59e0b;")
        else:
            self.lock_label.setText("(lock: livre)")
            self.lock_label.setStyleSheet("color: #22c55e;")

        self.setToolTip(self._path or self._name)

    def project_name(self) -> str:
        return self._name

    def lock_status(self) -> str:
        if self._locked_by_job_id:
            return f"em uso por {self._locked_by_job_id}"
        return "livre"


class LiveHealthBadge(QWidget):
    """Displays Live session health, reconnect count, ledger state and last error."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("LiveHealthBadge")

        self._status: str = "OFFLINE"
        self._reconnect_count: int = 0
        self._ledger_status: str = "ok"
        self._last_error: str = ""

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)

        self.prefix_label = QLabel("Live:", self)
        self.prefix_label.setObjectName("LivePrefixLabel")

        self.status_dot = QLabel("●", self)
        self.status_dot.setObjectName("LiveStatusDot")
        self.status_dot.setFixedWidth(12)
        self.status_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.status_label = QLabel("OFFLINE", self)
        self.status_label.setObjectName("LiveStatusLabel")

        self.meta_label = QLabel("| recon: 0 | ledger: ok | err: --", self)
        self.meta_label.setObjectName("LiveMetaLabel")

        layout.addWidget(self.prefix_label)
        layout.addWidget(self.status_dot)
        layout.addWidget(self.status_label)
        layout.addWidget(self.meta_label)

        self._apply_status_color("OFFLINE")

    def _apply_status_color(self, status: str) -> None:
        color = _HEALTH_COLORS.get(status, _HEALTH_COLORS["OFFLINE"])
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 13px;")

    def update_health(self, event: LiveHealthUpdated) -> None:
        status = (event.status or "OFFLINE").upper()
        self._status = status
        self._reconnect_count = int(event.reconnect_count)
        self._ledger_status = event.ledger_status or "ok"
        self._last_error = (event.last_error or "").strip()

        self._apply_status_color(status)
        self.status_label.setText(status)

        err_short = self._last_error or "--"
        if len(err_short) > 40:
            err_short = f"{err_short[:37]}..."

        self.meta_label.setText(
            f"| recon: {self._reconnect_count} | ledger: {self._ledger_status} | err: {err_short}"
        )
        if self._last_error:
            self.setToolTip(f"Última falha: {self._last_error}")
        else:
            self.setToolTip("")

    def health_status(self) -> str:
        return self._status

    def reconnect_count(self) -> int:
        return self._reconnect_count

    def ledger_status(self) -> str:
        return self._ledger_status
