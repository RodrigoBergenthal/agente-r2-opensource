"""Static dark theme for the Jarvis 3.0 HUD.

Single clean, high-contrast dark palette (no dynamic HueWheel or string-replace
retheming).
"""

from __future__ import annotations

PALETTE: dict[str, str] = {
    "bg_root": "#0F1419",
    "bg_surface": "#161D26",
    "bg_elevated": "#1E2733",
    "bg_hover": "#263242",
    "border": "#2B3646",
    "border_focus": "#3B82F6",
    "text_primary": "#E6EDF3",
    "text_secondary": "#9AA7B8",
    "text_muted": "#6E7B8B",
    "accent": "#3B82F6",
    "success": "#22C55E",
    "warning": "#F59E0B",
    "danger": "#EF4444",
}

HUD_STYLESHEET: str = """
QMainWindow, QWidget {
    background-color: #0F1419;
    color: #E6EDF3;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 13px;
}

QFrame#HeaderBar, QFrame#StatusStrip {
    background-color: #161D26;
    border-bottom: 1px solid #2B3646;
}

QSplitter::handle {
    background-color: #2B3646;
    width: 2px;
    height: 2px;
}

QSplitter::handle:hover {
    background-color: #3B82F6;
}

QLabel {
    background-color: transparent;
    color: #E6EDF3;
}

QPushButton {
    background-color: #1E2733;
    color: #E6EDF3;
    border: 1px solid #2B3646;
    border-radius: 5px;
    padding: 5px 10px;
}

QPushButton:hover {
    background-color: #263242;
    border-color: #3B4B61;
}

QPushButton:pressed {
    background-color: #161D26;
}

QPushButton:checked {
    background-color: #1D4ED8;
    border-color: #3B82F6;
    color: #FFFFFF;
}

QPushButton:disabled {
    background-color: #141A22;
    color: #6E7B8B;
    border-color: #222B37;
}

QComboBox {
    background-color: #1E2733;
    color: #E6EDF3;
    border: 1px solid #2B3646;
    border-radius: 5px;
    padding: 4px 8px;
    min-height: 22px;
}

QComboBox:hover {
    border-color: #3B82F6;
}

QComboBox QAbstractItemView {
    background-color: #161D26;
    color: #E6EDF3;
    border: 1px solid #2B3646;
    selection-background-color: #263242;
    selection-color: #E6EDF3;
}

QProgressBar {
    background-color: #1E2733;
    border: 1px solid #2B3646;
    border-radius: 4px;
    min-height: 8px;
    max-height: 10px;
}

QProgressBar::chunk {
    background-color: #22C55E;
    border-radius: 3px;
}

QLineEdit {
    background-color: #161D26;
    color: #E6EDF3;
    border: 1px solid #2B3646;
    border-radius: 5px;
    padding: 6px 10px;
    selection-background-color: #3B82F6;
}

QLineEdit:focus {
    border-color: #3B82F6;
}

QTextBrowser, QPlainTextEdit {
    background-color: #121820;
    color: #E6EDF3;
    border: 1px solid #2B3646;
    border-radius: 6px;
    padding: 6px;
    selection-background-color: #3B82F6;
}

QScrollArea {
    background-color: transparent;
    border: none;
}

QScrollBar:vertical {
    background-color: #0F1419;
    width: 8px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background-color: #2B3646;
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background-color: #3B4B61;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QScrollBar:horizontal {
    background-color: #0F1419;
    height: 8px;
    margin: 0px;
}

QScrollBar::handle:horizontal {
    background-color: #2B3646;
    border-radius: 4px;
    min-width: 24px;
}

QScrollBar::handle:horizontal:hover {
    background-color: #3B4B61;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: none;
    width: 0px;
}
"""

__all__ = ["PALETTE", "HUD_STYLESHEET"]
