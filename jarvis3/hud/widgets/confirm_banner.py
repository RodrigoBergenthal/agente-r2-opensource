from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from jarvis3.hud.events import ConfirmRequested, ResolveConfirm


class ConfirmBanner(QFrame):
    """Human-in-the-loop confirmation barrier for destructive actions (hidden by default)."""

    command_requested = pyqtSignal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ConfirmBanner")
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self._request_id: str | None = None
        self._active: bool = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        self.summary_label = QLabel("", self)
        self.summary_label.setObjectName("ConfirmSummaryLabel")
        self.summary_label.setWordWrap(True)

        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(8)

        self.meta_label = QLabel("", self)
        self.meta_label.setObjectName("ConfirmMetaLabel")

        self.approve_button = QPushButton("Autorizar", self)
        self.approve_button.setObjectName("ConfirmApproveButton")
        self.approve_button.clicked.connect(lambda: self.resolve(True))

        self.deny_button = QPushButton("Negar (ESC)", self)
        self.deny_button.setObjectName("ConfirmDenyButton")
        self.deny_button.clicked.connect(lambda: self.resolve(False))

        bottom_row.addWidget(self.meta_label, 1)
        bottom_row.addWidget(self.approve_button)
        bottom_row.addWidget(self.deny_button)

        root.addWidget(self.summary_label)
        root.addLayout(bottom_row)

        self.setVisible(False)

    def show_request(self, event: ConfirmRequested) -> None:
        self._request_id = event.request_id
        self._active = True

        timeout_int = max(0, int(round(float(event.timeout_s))))
        self.summary_label.setText(f"[!] CONFIRMAÇÃO HUMANA NECESSÁRIA: {event.summary}")
        self.meta_label.setText(f"Origem: {event.source}  |  Timeout: {timeout_int}s")
        self.setVisible(True)

    def resolve(self, approved: bool) -> None:
        if not self._active or self._request_id is None:
            return
        req_id = self._request_id
        self._request_id = None
        self._active = False
        self.setVisible(False)
        self.command_requested.emit(
            ResolveConfirm(request_id=req_id, approved=bool(approved))
        )

    def clear_if_matches(self, request_id: str) -> None:
        if self._active and self._request_id == request_id:
            self._request_id = None
            self._active = False
            self.setVisible(False)

    def is_active(self) -> bool:
        return self._active

    def active_request_id(self) -> str | None:
        return self._request_id
