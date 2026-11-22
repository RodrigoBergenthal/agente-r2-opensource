from __future__ import annotations

import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from jarvis3.hud.events import ContentReady, LogAppended

MAX_LOG_LINES = 500


class SessionLogWidget(QWidget):
    """Append-only session log with instant insertion (no typewriter) and bounded buffer."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SessionLogWidget")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(4)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)

        self.header_label = QLabel("LOG DA SESSÃO", self)
        self.header_label.setObjectName("SessionLogHeaderLabel")

        self.clear_button = QPushButton("Limpar", self)
        self.clear_button.setObjectName("ClearLogButton")
        self.clear_button.clicked.connect(self.clear_log)

        header.addWidget(self.header_label)
        header.addStretch(1)
        header.addWidget(self.clear_button)

        self.log_view = QPlainTextEdit(self)
        self.log_view.setObjectName("SessionLogView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(MAX_LOG_LINES)

        layout.addLayout(header)
        layout.addWidget(self.log_view, 1)

    def append_log(self, event: LogAppended) -> None:
        ts_str = (
            time.strftime("%H:%M:%S", time.localtime(event.ts))
            if event.ts and event.ts > 0
            else "--:--:--"
        )
        speaker = event.speaker or "[sys]"
        level = (event.level or "info").lower()
        if level in {"warn", "warning", "error"}:
            line = f"{ts_str} {speaker} [{level}]: {event.text}"
        else:
            line = f"{ts_str} {speaker}: {event.text}"
        self.log_view.appendPlainText(line)

    def clear_log(self) -> None:
        self.log_view.clear()

    def log_text(self) -> str:
        return self.log_view.toPlainText()


class ContentPanel(QWidget):
    """Markdown content viewer on top + instant session log on bottom."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ContentPanel")

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        self.splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.splitter.setObjectName("ContentSplitter")

        top_widget = QWidget(self.splitter)
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 4)
        top_layout.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)

        self.title_label = QLabel("Painel de Conteúdo", top_widget)
        self.title_label.setObjectName("ContentTitleLabel")

        self.kind_label = QLabel("", top_widget)
        self.kind_label.setObjectName("ContentKindLabel")

        title_row.addWidget(self.title_label)
        title_row.addWidget(self.kind_label)
        title_row.addStretch(1)

        self.browser = QTextBrowser(top_widget)
        self.browser.setObjectName("ContentBrowser")
        self.browser.setReadOnly(True)
        self.browser.setOpenExternalLinks(True)

        top_layout.addLayout(title_row)
        top_layout.addWidget(self.browser, 1)

        self.session_log = SessionLogWidget(self.splitter)

        self.splitter.addWidget(top_widget)
        self.splitter.addWidget(self.session_log)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)

        root.addWidget(self.splitter, 1)

    def show_content(self, event: ContentReady) -> None:
        self.title_label.setText(event.title or "Painel de Conteúdo")
        self.kind_label.setText(f"[{event.kind}]" if event.kind else "")
        self.browser.setMarkdown(event.markdown_body or "")

    def append_log(self, event: LogAppended) -> None:
        self.session_log.append_log(event)

    def clear_log(self) -> None:
        self.session_log.clear_log()
