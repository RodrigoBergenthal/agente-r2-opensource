"""Minimal vector squircle mascot for the Jarvis 3.0 Dynamic Island.

100% event-driven QPainter widget (zero QTimer, zero 3D, zero external assets).
Repaints only when voice state, mute flag, or perceptible audio RMS changes.
"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPaintEvent, QPen
from PyQt6.QtWidgets import QSizePolicy, QWidget

from jarvis3.hud.theme import PALETTE

_AUDIO_EPSILON: float = 0.03

_STATE_STYLES: dict[str, tuple[str, str, str]] = {
    # state: (body_tint, border_color, eye_color)
    "IDLE": ("#1B2430", "#3B4B61", PALETTE["text_secondary"]),
    "LISTENING": ("#132924", "#22C55E", "#2DD4BF"),
    "THINKING": ("#292014", "#F59E0B", "#FBBF24"),
    "SPEAKING": ("#1A1F38", "#6366F1", "#8B5CF6"),
    "MUTED": ("#161B22", "#334155", PALETTE["text_muted"]),
}


class MascotWidget(QWidget):
    """Original Jarvis soft-squircle mascot with minimalist reactive eyes."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        size: int = 30,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("DynamicIslandMascot")
        self._size = max(20, int(size))
        self._voice_state: str = "IDLE"
        self._muted: bool = False
        self._audio_level: float = 0.0

        self.setFixedSize(self._size, self._size)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    @property
    def voice_state(self) -> str:
        """Current normalized voice state reflected by the mascot."""
        return self._voice_state

    @property
    def muted(self) -> bool:
        """Whether the mascot is currently showing the muted expression."""
        return self._muted

    @property
    def audio_level(self) -> float:
        """Last normalized RMS audio level in [0.0, 1.0]."""
        return self._audio_level

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def set_voice_state(self, state: str, *, muted: bool = False) -> None:
        """Update expression for the given voice state; repaints only on change."""
        normalized = (state or "IDLE").strip().upper()
        is_muted = bool(muted) or normalized == "MUTED"
        effective = "MUTED" if is_muted else normalized

        if effective == self._voice_state and is_muted == self._muted:
            return

        self._voice_state = effective
        self._muted = is_muted
        if effective not in ("LISTENING", "SPEAKING"):
            self._audio_level = 0.0
        self.update()

    def set_audio_level(self, rms_norm: float) -> None:
        """Update normalized audio RMS [0.0, 1.0]; repaints only on perceptible delta."""
        clamped = max(0.0, min(1.0, float(rms_norm)))
        delta = abs(clamped - self._audio_level)
        if delta < _AUDIO_EPSILON and not (clamped == 0.0 and self._audio_level > 0.0):
            return

        self._audio_level = clamped
        if self._voice_state in ("LISTENING", "SPEAKING") and not self._muted:
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            w = float(self.width())
            h = float(self.height())
            side = min(w, h)
            pad = 2.0
            body_rect = QRectF(
                (w - side) / 2.0 + pad,
                (h - side) / 2.0 + pad,
                side - 2.0 * pad,
                side - 2.0 * pad,
            )
            radius = body_rect.width() * 0.34

            visual_state = "MUTED" if self._muted else self._voice_state
            body_hex, border_hex, eye_hex = _STATE_STYLES.get(
                visual_state, _STATE_STYLES["IDLE"]
            )

            # Soft outer glow ring when listening/speaking
            if visual_state in ("LISTENING", "SPEAKING"):
                glow_alpha = int(45 + 95 * self._audio_level)
                glow_color = QColor(border_hex)
                glow_color.setAlpha(glow_alpha)
                glow_pen = QPen(glow_color, 2.2)
                painter.setPen(glow_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                glow_path = QPainterPath()
                glow_path.addRoundedRect(body_rect.adjusted(-0.8, -0.8, 0.8, 0.8), radius + 0.8, radius + 0.8)
                painter.drawPath(glow_path)

            # Soft squircle body
            grad = QLinearGradient(body_rect.topLeft(), body_rect.bottomRight())
            grad.setColorAt(0.0, QColor(body_hex).lighter(115))
            grad.setColorAt(1.0, QColor(body_hex))

            body_path = QPainterPath()
            body_path.addRoundedRect(body_rect, radius, radius)
            painter.setBrush(grad)
            painter.setPen(QPen(QColor(border_hex), 1.3))
            painter.drawPath(body_path)

            # Minimalist expressive eyes
            cx = body_rect.center().x()
            cy = body_rect.center().y() + body_rect.height() * 0.02
            eye_offset_x = body_rect.width() * 0.19
            eye_color = QColor(eye_hex)

            if visual_state == "MUTED":
                # Closed eyes: two calm horizontal strokes
                stroke_w = body_rect.width() * 0.17
                pen = QPen(eye_color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for sign in (-1.0, 1.0):
                    ex = cx + sign * eye_offset_x
                    painter.drawLine(
                        int(round(ex - stroke_w / 2.0)),
                        int(round(cy)),
                        int(round(ex + stroke_w / 2.0)),
                        int(round(cy)),
                    )
            else:
                base_w = body_rect.width() * 0.13
                if visual_state == "THINKING":
                    eye_w = base_w * 1.25
                    eye_h = body_rect.height() * 0.10
                elif visual_state == "LISTENING":
                    boost = 1.0 + 0.28 * self._audio_level
                    eye_w = base_w * 1.05
                    eye_h = body_rect.height() * 0.24 * boost
                elif visual_state == "SPEAKING":
                    pulse = 1.0 + 0.45 * self._audio_level
                    eye_w = base_w * 1.08
                    eye_h = body_rect.height() * 0.20 * pulse
                else:  # IDLE or unknown fallback
                    eye_w = base_w
                    eye_h = body_rect.height() * 0.19

                # Clamp eye height so it never crowds the squircle border
                max_eye_h = body_rect.height() * 0.40
                eye_h = min(eye_h, max_eye_h)
                eye_radius = min(eye_w, eye_h) * 0.5

                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(eye_color)
                for sign in (-1.0, 1.0):
                    ex = cx + sign * eye_offset_x
                    eye_rect = QRectF(
                        ex - eye_w / 2.0,
                        cy - eye_h / 2.0,
                        eye_w,
                        eye_h,
                    )
                    painter.drawRoundedRect(eye_rect, eye_radius, eye_radius)
        finally:
            painter.end()


__all__ = ["MascotWidget"]
