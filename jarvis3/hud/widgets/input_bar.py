from __future__ import annotations

import re
import unicodedata

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLineEdit, QPushButton, QWidget

from jarvis3.hud.events import AttachPath, SubmitUserText

# pt-BR / simple EN phrases → return to Dynamic Island (no Live submit)
_ISLAND_RETURN_RE = re.compile(
    r"^(?:"
    r"volta(?:r)?(?:\s+(?:a|à|pra|para))?\s+ilha"
    r"|mostra(?:r)?(?:\s+(?:a|à))?\s+ilha"
    r"|modo\s+ilha"
    r"|voltar\s+island"
    r")$",
    re.IGNORECASE,
)


def _normalize_island_command(text: str) -> str:
    collapsed = " ".join(text.strip().split())
    # Fold accents so "à ilha" / "a ilha" both match
    folded = unicodedata.normalize("NFKD", collapsed)
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return folded.casefold()


def is_island_return_command(text: str) -> bool:
    """True when typed text is a return-to-island phrase (not a Live prompt)."""
    return bool(_ISLAND_RETURN_RE.match(_normalize_island_command(text)))


class InputBar(QFrame):
    """Text command input with static-border file/folder drag-and-drop."""

    command_requested = pyqtSignal(object)
    toggle_island_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("InputBar")
        self.setAcceptDrops(True)
        self.setProperty("dragActive", False)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)

        self.line_edit = QLineEdit(self)
        self.line_edit.setObjectName("InputLineEdit")
        # Child QLineEdit steals drops by default (treats URLs as text). Disable
        # so file/folder drops reach InputBar.dropEvent → AttachPath.
        self.line_edit.setAcceptDrops(False)
        self.line_edit.setPlaceholderText(
            "Solte arquivo/pasta aqui ou digite um comando..."
        )
        self.line_edit.returnPressed.connect(self._submit_text)

        self.send_button = QPushButton("Enviar", self)
        self.send_button.setObjectName("SendButton")
        self.send_button.clicked.connect(self._submit_text)

        layout.addWidget(self.line_edit, 1)
        layout.addWidget(self.send_button)

    def _set_drag_highlight(self, active: bool) -> None:
        self.setProperty("dragActive", active)
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)

    def _submit_text(self) -> None:
        text = self.line_edit.text().strip()
        if not text:
            return
        self.line_edit.clear()
        if is_island_return_command(text):
            self.toggle_island_requested.emit()
            return
        self.command_requested.emit(SubmitUserText(text=text))

    def focus_input(self) -> None:
        self.line_edit.setFocus()

    def dragEnterEvent(self, event: QDragEnterEvent | None) -> None:
        if event is None:
            return
        if self._has_local_paths(event.mimeData()):
            self._set_drag_highlight(True)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent | None) -> None:
        # Keep accepting while hovering so Windows Explorer drops .md reliably.
        if event is None:
            return
        if self._has_local_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent | None) -> None:
        self._set_drag_highlight(False)
        if event is not None:
            event.accept()

    @staticmethod
    def _has_local_paths(mime: object) -> bool:
        if mime is None or not hasattr(mime, "hasUrls"):
            return False
        if not mime.hasUrls():  # type: ignore[union-attr]
            return False
        return any(url.isLocalFile() for url in mime.urls())  # type: ignore[union-attr]

    def dropEvent(self, event: QDropEvent | None) -> None:
        self._set_drag_highlight(False)
        if event is None:
            return
        mime = event.mimeData()
        if mime is not None and mime.hasUrls():
            emitted = False
            for url in mime.urls():
                if not url.isLocalFile():
                    continue
                local_path = (url.toLocalFile() or "").strip()
                if not local_path:
                    continue
                # Accept any local file/folder (.md, .txt, dirs, etc.) — no MIME filter.
                self.command_requested.emit(AttachPath(path=local_path))
                emitted = True
            if emitted:
                event.acceptProposedAction()
                return
        event.ignore()
