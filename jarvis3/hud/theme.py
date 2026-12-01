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

QPushButton#IslandModeButton {
    background-color: #1D4ED8;
    color: #FFFFFF;
    border: 1px solid #3B82F6;
    border-radius: 5px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
    min-height: 22px;
}

QPushButton#IslandModeButton:hover {
    background-color: #2563EB;
    border-color: #60A5FA;
}

QPushButton#IslandModeButton:pressed {
    background-color: #1E40AF;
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

ISLAND_STYLESHEET: str = """
QWidget#DynamicIslandWindow {
    background-color: transparent;
    color: #E6EDF3;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 12px;
}

QFrame#DynamicIslandCapsule {
    background-color: rgba(15, 20, 25, 242);
    border: 1px solid #2B3646;
    border-radius: 18px;
}

QFrame#DynamicIslandCapsule[expanded="true"] {
    border-radius: 16px;
    border-color: #364559;
}

QFrame#DynamicIslandCapsule[confirmPending="true"] {
    border-color: #F59E0B;
}

QLabel#DynamicIslandVoiceLabel {
    background-color: transparent;
    color: #E6EDF3;
    font-weight: 600;
    font-size: 12px;
}

QLabel#DynamicIslandJobsBadge {
    background-color: #1E2733;
    color: #93C5FD;
    border: 1px solid #2B3646;
    border-radius: 9px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}

QLabel#DynamicIslandHealthDot {
    background-color: transparent;
    font-size: 11px;
}

QLabel#DynamicIslandHealthTag {
    background-color: transparent;
    color: #9AA7B8;
    font-size: 10px;
    font-weight: 600;
}

QPushButton#DynamicIslandCompactHudButton {
    background-color: #1E2733;
    color: #9AA7B8;
    border: 1px solid #2B3646;
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 11px;
}

QPushButton#DynamicIslandCompactHudButton:hover {
    background-color: #263242;
    color: #E6EDF3;
    border-color: #3B82F6;
}

QFrame#DynamicIslandDivider {
    background-color: #232E3C;
    max-height: 1px;
    min-height: 1px;
}

QFrame#DynamicIslandConfirmCard {
    background-color: #261C12;
    border: 1px solid #B45309;
    border-radius: 10px;
}

QLabel#DynamicIslandConfirmTitle {
    background-color: transparent;
    color: #FBBF24;
    font-weight: 700;
    font-size: 11px;
}

QLabel#DynamicIslandConfirmSummary {
    background-color: transparent;
    color: #E6EDF3;
    font-size: 12px;
}

QLabel#DynamicIslandConfirmMeta {
    background-color: transparent;
    color: #D1D5DB;
    font-size: 11px;
}

QPushButton#DynamicIslandApproveButton {
    background-color: #15803D;
    color: #FFFFFF;
    border: 1px solid #22C55E;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 600;
    font-size: 11px;
}

QPushButton#DynamicIslandApproveButton:hover {
    background-color: #16A34A;
}

QPushButton#DynamicIslandDenyButton {
    background-color: #991B1B;
    color: #FFFFFF;
    border: 1px solid #EF4444;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 600;
    font-size: 11px;
}

QPushButton#DynamicIslandDenyButton:hover {
    background-color: #DC2626;
}

QFrame#DynamicIslandJobsStrip,
QFrame#DynamicIslandLogBox {
    background-color: #141B23;
    border: 1px solid #243040;
    border-radius: 10px;
}

QLabel#DynamicIslandSectionLabel {
    background-color: transparent;
    color: #6E7B8B;
    font-size: 10px;
    font-weight: 700;
}

QFrame#DynamicIslandJobRow {
    background-color: #1A232E;
    border: 1px solid #283445;
    border-radius: 7px;
}

QLabel#DynamicIslandJobInfo {
    background-color: transparent;
    color: #E6EDF3;
    font-size: 11px;
}

QPushButton#DynamicIslandCancelJobButton {
    background-color: #2A1D21;
    color: #FCA5A5;
    border: 1px solid #7F1D1D;
    border-radius: 5px;
    padding: 2px 8px;
    font-size: 11px;
}

QPushButton#DynamicIslandCancelJobButton:hover {
    background-color: #7F1D1D;
    color: #FFFFFF;
}

QLabel#DynamicIslandHealthLine {
    background-color: transparent;
    color: #9AA7B8;
    font-size: 11px;
}

QPlainTextEdit#DynamicIslandLogTail {
    background-color: transparent;
    color: #CBD5E1;
    border: none;
    font-size: 11px;
    padding: 0px;
}

QPushButton#DynamicIslandFullHudButton {
    background-color: #1E2733;
    color: #E6EDF3;
    border: 1px solid #2B3646;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
}

QPushButton#DynamicIslandFullHudButton:hover {
    background-color: #263242;
    border-color: #3B82F6;
}
"""

HUD_STYLESHEET = HUD_STYLESHEET + "\n" + ISLAND_STYLESHEET

__all__ = ["PALETTE", "HUD_STYLESHEET", "ISLAND_STYLESHEET"]
