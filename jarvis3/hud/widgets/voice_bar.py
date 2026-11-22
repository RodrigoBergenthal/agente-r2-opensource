from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QWidget,
)

from jarvis3.hud.events import (
    InterruptSpeech,
    SetAudioProfile,
    ToggleMute,
    VoiceStateChanged,
)

_STATE_COLORS: dict[str, str] = {
    "IDLE": "#6b7280",
    "LISTENING": "#22c55e",
    "SPEAKING": "#3b82f6",
    "THINKING": "#f59e0b",
    "SLEEPING": "#9ca3af",
    "MUTED": "#ef4444",
    "RECONNECTING": "#f97316",
}

_AUDIO_PROFILES: tuple[tuple[str, str], ...] = (
    ("Notebook / Headset", "notebook_headset"),
    ("Caixa de Som", "speakers"),
)


class VoiceBar(QWidget):
    """Lightweight top voice status and manual audio control bar."""

    command_requested = pyqtSignal(object)
    ptt_toggled = pyqtSignal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("VoiceBar")

        self._state: str = "IDLE"
        self._muted: bool = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(10)

        self.status_dot = QLabel("●", self)
        self.status_dot.setObjectName("VoiceStatusDot")
        self.status_dot.setFixedWidth(14)
        self.status_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.state_label = QLabel("IDLE", self)
        self.state_label.setObjectName("VoiceStateLabel")
        self.state_label.setMinimumWidth(100)

        self.level_bar = QProgressBar(self)
        self.level_bar.setObjectName("VoiceLevelBar")
        self.level_bar.setRange(0, 100)
        self.level_bar.setValue(0)
        self.level_bar.setTextVisible(False)
        self.level_bar.setFixedHeight(10)
        self.level_bar.setMinimumWidth(90)
        self.level_bar.setMaximumWidth(150)

        self.profile_combo = QComboBox(self)
        self.profile_combo.setObjectName("AudioProfileCombo")
        for label, value in _AUDIO_PROFILES:
            self.profile_combo.addItem(label, value)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)

        self.mute_button = QPushButton("Mute [F4]", self)
        self.mute_button.setObjectName("MuteButton")
        self.mute_button.setCheckable(True)
        self.mute_button.clicked.connect(self._on_mute_clicked)

        self.interrupt_button = QPushButton("Interrupt [ESC]", self)
        self.interrupt_button.setObjectName("InterruptButton")
        self.interrupt_button.clicked.connect(self._on_interrupt_clicked)

        self.ptt_button = QPushButton("PTT", self)
        self.ptt_button.setObjectName("PttButton")
        self.ptt_button.setCheckable(True)
        self.ptt_button.toggled.connect(self.ptt_toggled.emit)

        layout.addWidget(self.status_dot)
        layout.addWidget(self.state_label)
        layout.addWidget(self.level_bar)
        layout.addWidget(self.profile_combo)
        layout.addStretch(1)
        layout.addWidget(self.mute_button)
        layout.addWidget(self.interrupt_button)
        layout.addWidget(self.ptt_button)

        self._apply_state_visual("IDLE")

    def _apply_state_visual(self, state: str) -> None:
        normalized = (state or "IDLE").upper()
        self._state = normalized
        color = _STATE_COLORS.get(normalized, _STATE_COLORS["IDLE"])
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 14px;")
        self.state_label.setText(normalized)

    def _on_profile_changed(self, index: int) -> None:
        profile = self.profile_combo.itemData(index)
        if isinstance(profile, str) and profile:
            self.command_requested.emit(SetAudioProfile(profile=profile))

    def _on_mute_clicked(self) -> None:
        self.command_requested.emit(ToggleMute())

    def _on_interrupt_clicked(self) -> None:
        self.command_requested.emit(InterruptSpeech())

    def update_state(self, event: VoiceStateChanged) -> None:
        """Update voice state, mute toggle and audio profile without emitting loops."""
        self._muted = bool(event.muted)
        display_state = "MUTED" if self._muted else (event.state or "IDLE").upper()
        self._apply_state_visual(display_state)

        self.mute_button.blockSignals(True)
        self.mute_button.setChecked(self._muted)
        self.mute_button.blockSignals(False)

        if event.profile:
            idx = self.profile_combo.findData(event.profile)
            if idx >= 0 and idx != self.profile_combo.currentIndex():
                self.profile_combo.blockSignals(True)
                self.profile_combo.setCurrentIndex(idx)
                self.profile_combo.blockSignals(False)

    def update_level(self, rms_norm: float) -> None:
        """Update microphone RMS level bar (0.0 .. 1.0)."""
        clamped = max(0.0, min(1.0, float(rms_norm)))
        self.level_bar.setValue(int(round(clamped * 100)))

    def current_state(self) -> str:
        return self._state

    def current_profile(self) -> str:
        data = self.profile_combo.currentData()
        return str(data) if data else "notebook_headset"

    def is_muted(self) -> bool:
        return self._muted
