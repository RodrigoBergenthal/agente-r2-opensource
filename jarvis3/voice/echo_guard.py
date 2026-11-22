"""EchoGuard and deterministic transcript filtering for Jarvis 3.0.

Uses a lightweight stdlib Goertzel multi-band spectral projection (sample-rate
agnostic across 16 kHz capture and 24 kHz playback) so it runs cleanly with
zero heavy dependencies.
"""

from __future__ import annotations

from array import array
import math
import sys
import time
import unicodedata

from jarvis3.voice.audio_io import pcm_rms

# Center frequencies spanning speech formants (sample-rate agnostic).
_BAND_FREQS_HZ: tuple[float, ...] = (
    250.0,
    450.0,
    750.0,
    1200.0,
    1800.0,
    2700.0,
    4000.0,
    5600.0,
)

_HISTORY_S = 1.5
_MAX_SAMPLES_FOR_BANDS = 320

# Raised after P0.6 field test: 0.025 cut mid-sentence on open mics / note speakers.
_MIN_SPEECH_RMS_HEADSET = 0.055
_MIN_SPEECH_RMS_SPEAKERS = 0.070
_SPEAKERS_RESIDUAL_THRESHOLD = 0.28
_SPEAKERS_ENERGY_OVERRIDE_RATIO = 1.80
_SPEAKERS_ENERGY_OVERRIDE_FLOOR = 0.12


def _pcm_to_floats(pcm: bytes, max_samples: int = _MAX_SAMPLES_FOR_BANDS) -> list[float]:
    if not pcm:
        return []
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return []
    samples = array("h")
    samples.frombytes(pcm[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return []
    if n > max_samples:
        # Take the most recent window for low-latency spectral comparison.
        samples = samples[n - max_samples :]
        n = max_samples
    mean = sum(samples) / n
    inv = 1.0 / 32768.0
    return [(s - mean) * inv for s in samples]


def _band_energies(pcm: bytes, sr: int) -> tuple[float, ...]:
    """Compute magnitude per speech frequency band via Goertzel algorithm."""
    if sr <= 0:
        return (0.0,) * len(_BAND_FREQS_HZ)
    xs = _pcm_to_floats(pcm)
    n = len(xs)
    if n < 16:
        return (0.0,) * len(_BAND_FREQS_HZ)

    # Apply Hann window to reduce spectral leakage.
    denom = float(n - 1)
    windowed = [
        xs[i] * (0.5 - 0.5 * math.cos(2.0 * math.pi * i / denom))
        for i in range(n)
    ]

    nyquist = sr * 0.5
    energies: list[float] = []
    for freq in _BAND_FREQS_HZ:
        if freq >= nyquist:
            energies.append(0.0)
            continue
        omega = 2.0 * math.pi * freq / sr
        coeff = 2.0 * math.cos(omega)
        s_prev = 0.0
        s_prev2 = 0.0
        for x in windowed:
            s = x + coeff * s_prev - s_prev2
            s_prev2 = s_prev
            s_prev = s
        power = s_prev2 * s_prev2 + s_prev * s_prev - coeff * s_prev * s_prev2
        energies.append(math.sqrt(max(0.0, power)) / n)
    return tuple(energies)


class EchoGuard:
    """Separates real user speech from recent playback echo."""

    def __init__(self, *, history_s: float = _HISTORY_S) -> None:
        self._history_s = max(0.2, float(history_s))
        self._hist: list[tuple[float, tuple[float, ...], float]] = []
        self._last_sim: float = 0.0
        self._last_residual: float = 1.0
        self._last_mic_rms: float = 0.0

    @property
    def last_similarity(self) -> float:
        return self._last_sim

    @property
    def last_residual(self) -> float:
        return self._last_residual

    @property
    def last_mic_rms(self) -> float:
        return self._last_mic_rms

    def reset(self) -> None:
        """Clear recent playback reference history."""
        self._hist.clear()
        self._last_sim = 0.0
        self._last_residual = 1.0

    def note_output(
        self,
        pcm: bytes,
        sr: int = 24000,
        *,
        when: float | None = None,
    ) -> None:
        """Record a recent playback PCM slice for echo comparison."""
        if not pcm:
            return
        t = time.monotonic() if when is None else float(when)
        rms = pcm_rms(pcm)
        bands = _band_energies(pcm, sr)
        self._hist.append((t, bands, rms))
        cutoff = t - self._history_s
        if len(self._hist) > 8:
            self._hist = [item for item in self._hist if item[0] >= cutoff]

    def is_user_speech(
        self,
        pcm: bytes,
        sr: int = 16000,
        *,
        profile: str = "notebook_headset",
        when: float | None = None,
    ) -> bool:
        """Return True if the microphone chunk is real user speech rather than echo."""
        mic_rms = pcm_rms(pcm)
        self._last_mic_rms = mic_rms

        if profile == "notebook_headset":
            # Headset isolates playback acoustically; simple low-latency energy gate suffices.
            is_speech = mic_rms >= _MIN_SPEECH_RMS_HEADSET
            self._last_residual = 1.0 if is_speech else 0.0
            self._last_sim = 0.0 if is_speech else 1.0
            return is_speech

        # Conservative path for "speakers" (and any non-headset profile).
        if mic_rms < _MIN_SPEECH_RMS_SPEAKERS:
            self._last_residual = 0.0
            self._last_sim = 1.0
            return False

        t = time.monotonic() if when is None else float(when)
        cutoff = t - self._history_s
        recent = [item for item in self._hist if cutoff <= item[0] <= t]
        if not recent:
            # No active playback reference: audible mic energy is user speech.
            self._last_residual = 1.0
            self._last_sim = 0.0
            return True

        mic_bands = _band_energies(pcm, sr)
        mic_total = sum(mic_bands)
        if mic_total <= 1e-9:
            self._last_residual = 0.0
            self._last_sim = 1.0
            return False

        best_res = 1.0
        max_ref_rms = 0.0
        for _, ref_bands, ref_rms in recent:
            if ref_rms > max_ref_rms:
                max_ref_rms = ref_rms
            denom = sum(r * r for r in ref_bands)
            if denom <= 1e-12:
                continue
            dot = sum(m * r for m, r in zip(mic_bands, ref_bands))
            alpha = max(0.0, dot / denom)
            residual_sum = sum(
                max(0.0, m - alpha * r) for m, r in zip(mic_bands, ref_bands)
            )
            ratio = residual_sum / mic_total
            if ratio < best_res:
                best_res = ratio

        self._last_residual = best_res
        self._last_sim = max(0.0, min(1.0, 1.0 - best_res))

        # Strong energy override: user speaking much louder than the speaker output.
        if (
            mic_rms >= _SPEAKERS_ENERGY_OVERRIDE_FLOOR
            and max_ref_rms > 0.0
            and mic_rms >= max_ref_rms * _SPEAKERS_ENERGY_OVERRIDE_RATIO
        ):
            return True

        # Spectral residual check: content not explained by recent speaker playback.
        if best_res >= _SPEAKERS_RESIDUAL_THRESHOLD and mic_rms >= max(
            _MIN_SPEECH_RMS_SPEAKERS, max_ref_rms * 0.35
        ):
            return True

        return False


def is_valid_transcript(text: str) -> bool:
    """Deterministic filter rejecting noise, punctuation-only, and non-Latin ghost transcripts.

    Keeps valid pt-BR (including Latin accents/cedilla) and English transcripts while
    discarding phantom transcripts in Hangul, CJK, Cyrillic, Arabic, etc.
    """
    if not text or not isinstance(text, str):
        return False
    stripped = text.strip()
    if not stripped:
        return False

    has_valid_token = False
    for ch in stripped:
        cat = unicodedata.category(ch)
        if cat.startswith("L"):
            name = unicodedata.name(ch, "")
            if "LATIN" not in name:
                return False
            has_valid_token = True
        elif cat.startswith("N"):
            has_valid_token = True

    return has_valid_token
