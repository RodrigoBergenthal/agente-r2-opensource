"""3-layer Barge-in Engine for Jarvis 3.0 (voice, stop-commands, and hotkeys)."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import time
from typing import Callable, Literal

from jarvis3.voice.audio_io import CAPTURE_SAMPLE_RATE, PLAYBACK_SAMPLE_RATE
from jarvis3.voice.echo_guard import EchoGuard, is_valid_transcript

logger = logging.getLogger(__name__)

AudioProfile = Literal["notebook_headset", "speakers"]
VALID_PROFILES: tuple[AudioProfile, ...] = ("notebook_headset", "speakers")

STOP_COMMANDS: tuple[str, ...] = ("para", "chega", "silêncio", "silencio", "pare")
_STOP_COMMAND_SET = frozenset(STOP_COMMANDS)
_WAKE_TOKENS = frozenset({"jarvis", "r2"})
# Short adverbs/particles that may follow a stop verb ("para aí", "chega já").
_STOP_MODIFIERS = frozenset({"ai", "aí", "ja", "já", "agora", "la", "lá", "logo", "isso"})
_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass
class BargeInDecision:
    """Outcome of a barge-in evaluation."""

    should_interrupt: bool
    reason: str = ""
    latency_ms: float = 0.0


def is_stop_command(text: str) -> bool:
    """Detect short explicit stop commands without false positives in longer sentences.

    Matches e.g. 'para', 'Para!', 'chega.', 'silêncio', 'jarvis, para!', 'para aí'.
    Rejects longer phrases such as 'para fazer isso amanhã'.
    """
    if not text or not is_valid_transcript(text):
        return False
    tokens = [tok.lower() for tok in _TOKEN_RE.findall(text)]
    if not tokens:
        return False
    if len(tokens) == 1:
        return tokens[0] in _STOP_COMMAND_SET
    if len(tokens) == 2:
        a, b = tokens[0], tokens[1]
        if a in _WAKE_TOKENS and b in _STOP_COMMAND_SET:
            return True
        if a in _STOP_COMMAND_SET and b in _WAKE_TOKENS:
            return True
        if a in _STOP_COMMAND_SET and b in _STOP_MODIFIERS:
            return True
        return False
    if len(tokens) == 3:
        a, b, c = tokens[0], tokens[1], tokens[2]
        # "jarvis, para aí" / "para aí jarvis"
        if a in _WAKE_TOKENS and b in _STOP_COMMAND_SET and c in _STOP_MODIFIERS:
            return True
        if a in _STOP_COMMAND_SET and b in _STOP_MODIFIERS and c in _WAKE_TOKENS:
            return True
    return False


class BargeInEngine:
    """Coordinates audio-level, transcript stop-command, and hotkey barge-in."""

    def __init__(
        self,
        *,
        profile: AudioProfile = "notebook_headset",
        auto_switch: bool = False,
        echo_guard: EchoGuard | None = None,
        required_speech_blocks: int = 6,
        voice_enabled: bool = False,
        local_stop_enabled: bool = True,
        local_stop_blocks: int | None = None,
        local_transcript_fn: Callable[[bytes], str | None] | None = None,
    ) -> None:
        self._validate_profile(profile)
        self._profile: AudioProfile = profile
        self._auto_switch: bool = bool(auto_switch)
        self._echo_guard: EchoGuard = echo_guard if echo_guard is not None else EchoGuard()
        self._required_speech_blocks: int = max(1, int(required_speech_blocks))
        self._voice_enabled: bool = bool(voice_enabled)
        # Local stop: EchoGuard-gated interrupt while mic is blocked from Live.
        # Independent of voice_enabled so "Para" still works without streaming echo.
        self._local_stop_enabled: bool = bool(local_stop_enabled)
        default_local_blocks = self._required_speech_blocks + 2
        self._local_stop_blocks: int = max(
            1,
            int(local_stop_blocks) if local_stop_blocks is not None else default_local_blocks,
        )
        # Optional local STT/keyword hook: feed mic PCM, return transcript or None.
        self._local_transcript_fn = local_transcript_fn
        self._speech_streak: int = 0
        self._local_stop_streak: int = 0

    @property
    def voice_enabled(self) -> bool:
        """When False, energy barge-in is disabled (stop command + hotkey still work)."""
        return self._voice_enabled

    def set_voice_enabled(self, enabled: bool) -> None:
        self._voice_enabled = bool(enabled)
        self._speech_streak = 0

    @property
    def local_stop_enabled(self) -> bool:
        """When True, EchoGuard-gated local stop works while mic is muted to Live."""
        return self._local_stop_enabled

    def set_local_stop_enabled(self, enabled: bool) -> None:
        self._local_stop_enabled = bool(enabled)
        self._local_stop_streak = 0

    @staticmethod
    def _validate_profile(profile: str) -> None:
        if profile not in VALID_PROFILES:
            raise ValueError(
                f"Invalid audio profile {profile!r}; expected one of {VALID_PROFILES}"
            )

    @property
    def profile(self) -> AudioProfile:
        return self._profile

    @property
    def auto_switch(self) -> bool:
        return self._auto_switch

    @property
    def echo_guard(self) -> EchoGuard:
        return self._echo_guard

    def set_profile(
        self,
        profile: AudioProfile,
        *,
        manual: bool = True,
    ) -> AudioProfile:
        """Set active audio profile. Refuses non-manual changes when `auto_switch=False`."""
        self._validate_profile(profile)
        if not manual and not self._auto_switch:
            logger.info(
                "Ignored automatic audio profile switch to %r (auto_switch=False, keeping %r)",
                profile,
                self._profile,
            )
            return self._profile
        self._profile = profile
        self._speech_streak = 0
        self._local_stop_streak = 0
        return self._profile

    def request_profile_change(
        self,
        profile: AudioProfile,
        *,
        manual: bool = False,
    ) -> bool:
        """Attempt profile change and return True only if the change was applied."""
        self._validate_profile(profile)
        if not manual and not self._auto_switch:
            logger.info(
                "Blocked automatic audio profile change to %r (auto_switch=False)",
                profile,
            )
            return False
        self._profile = profile
        self._speech_streak = 0
        self._local_stop_streak = 0
        return True

    def on_device_hint(self, profile: AudioProfile) -> bool:
        """Handle OS/hardware device hint; returns False and keeps profile when auto_switch=False."""
        return self.request_profile_change(profile, manual=False)

    def reset(self) -> None:
        """Reset transient speech streak and EchoGuard playback history."""
        self._speech_streak = 0
        self._local_stop_streak = 0
        self._echo_guard.reset()

    def note_playback(self, pcm: bytes, sr: int = PLAYBACK_SAMPLE_RATE) -> None:
        """Feed playback PCM to EchoGuard so speakers profile can cancel echo."""
        self._echo_guard.note_output(pcm, sr=sr)

    def is_stop_command(self, text: str) -> bool:
        """Detect short stop commands ('para', 'chega', 'silêncio', 'pare')."""
        return is_stop_command(text)

    def evaluate_audio(
        self,
        pcm: bytes,
        *,
        jarvis_speaking: bool,
        in_tail: bool = False,
    ) -> BargeInDecision:
        """Evaluate a 20 ms microphone chunk for voice barge-in."""
        t0 = time.perf_counter()
        if not self._voice_enabled:
            self._speech_streak = 0
            return BargeInDecision(
                should_interrupt=False,
                reason="",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        if not jarvis_speaking and not in_tail:
            self._speech_streak = 0
            return BargeInDecision(
                should_interrupt=False,
                reason="",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        is_speech = self._echo_guard.is_user_speech(
            pcm,
            sr=CAPTURE_SAMPLE_RATE,
            profile=self._profile,
        )
        if is_speech:
            self._speech_streak += 1
        else:
            self._speech_streak = 0

        needed = (
            self._required_speech_blocks
            if self._profile == "notebook_headset"
            else self._required_speech_blocks + 2
        )

        if self._speech_streak >= needed:
            self._speech_streak = 0
            reason = (
                "voice_headset"
                if self._profile == "notebook_headset"
                else "voice_speakers"
            )
            return BargeInDecision(
                should_interrupt=True,
                reason=reason,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        return BargeInDecision(
            should_interrupt=False,
            reason="",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def trigger_hotkey(self) -> BargeInDecision:
        """Layer-1 immediate interrupt via hotkey (e.g. ESC)."""
        self._speech_streak = 0
        self._local_stop_streak = 0
        return BargeInDecision(
            should_interrupt=True,
            reason="hotkey",
            latency_ms=0.0,
        )

    def evaluate_transcript(
        self,
        text: str,
        *,
        jarvis_speaking: bool,
    ) -> BargeInDecision:
        """Layer-2 interrupt via explicit short stop command transcript."""
        t0 = time.perf_counter()
        if jarvis_speaking and self.is_stop_command(text):
            self._speech_streak = 0
            self._local_stop_streak = 0
            return BargeInDecision(
                should_interrupt=True,
                reason="stop_command",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )
        return BargeInDecision(
            should_interrupt=False,
            reason="",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def evaluate_local_stop(
        self,
        pcm: bytes,
        *,
        jarvis_speaking: bool,
    ) -> BargeInDecision:
        """Local stop while mic is blocked from Live (no echo streamed upstream).

        Order:
        1. Optional local transcript/keyword hook (phrase STT) → reason ``stop_command``.
        2. EchoGuard-gated sustained user speech → reason ``local_stop``.

        Independent of ``voice_enabled`` so Golden Path "Para" works without
        re-enabling aggressive energy barge-in or ``stream_mic_while_speaking``.
        """
        t0 = time.perf_counter()
        if not jarvis_speaking:
            self._local_stop_streak = 0
            return BargeInDecision(
                should_interrupt=False,
                reason="",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if self._local_transcript_fn is not None:
            try:
                heard = self._local_transcript_fn(pcm)
            except Exception:
                logger.exception("local_transcript_fn failed")
                heard = None
            if heard and self.is_stop_command(heard):
                self._speech_streak = 0
                self._local_stop_streak = 0
                return BargeInDecision(
                    should_interrupt=True,
                    reason="stop_command",
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                )

        if not self._local_stop_enabled:
            self._local_stop_streak = 0
            return BargeInDecision(
                should_interrupt=False,
                reason="",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        is_speech = self._echo_guard.is_user_speech(
            pcm,
            sr=CAPTURE_SAMPLE_RATE,
            profile=self._profile,
        )
        if is_speech:
            self._local_stop_streak += 1
        else:
            self._local_stop_streak = 0

        needed = (
            self._local_stop_blocks
            if self._profile == "notebook_headset"
            else self._local_stop_blocks + 2
        )
        if self._local_stop_streak >= needed:
            self._local_stop_streak = 0
            self._speech_streak = 0
            return BargeInDecision(
                should_interrupt=True,
                reason="local_stop",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        return BargeInDecision(
            should_interrupt=False,
            reason="",
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )
