"""Audio I/O abstractions, PCM utilities, and offline MockAudioIO for Jarvis 3.0."""

from __future__ import annotations

from abc import ABC, abstractmethod
from array import array
from collections import deque
import logging
import math
import sys
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

CAPTURE_SAMPLE_RATE = 16000
PLAYBACK_SAMPLE_RATE = 24000
CAPTURE_CHUNK_MS = 20
PLAYBACK_SLICE_MS = 50

CAPTURE_CHUNK_SAMPLES = CAPTURE_SAMPLE_RATE * CAPTURE_CHUNK_MS // 1000  # 320
CAPTURE_CHUNK_BYTES = CAPTURE_CHUNK_SAMPLES * 2  # 640 bytes PCM16 mono
PLAYBACK_SLICE_SAMPLES = PLAYBACK_SAMPLE_RATE * PLAYBACK_SLICE_MS // 1000  # 1200
PLAYBACK_SLICE_BYTES = PLAYBACK_SLICE_SAMPLES * 2  # 2400 bytes PCM16 mono
# Blocking-write batch cap (Jarvis 2.0 parity): absorbs event-loop/GIL jitter while
# keeping post-interrupt residual audio bounded to roughly one batch.
PLAYBACK_WRITE_BATCH_MS = 200
PLAYBACK_WRITE_BATCH_BYTES = PLAYBACK_SAMPLE_RATE * PLAYBACK_WRITE_BATCH_MS // 1000 * 2  # 9600
_UNDERFLOW_LOG_INTERVAL_S = 5.0


def pcm_rms(pcm: bytes) -> float:
    """Compute lightweight normalized RMS in [0.0, 1.0] for little-endian PCM16 mono."""
    if not pcm:
        return 0.0
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return 0.0
    samples = array("h")
    samples.frombytes(pcm[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return 0.0
    sum_sq = 0.0
    for s in samples:
        sum_sq += s * s
    rms = math.sqrt(sum_sq / n) / 32768.0
    return min(1.0, max(0.0, rms))


class AudioIO(ABC):
    """Abstract full-duplex PCM16 mono audio I/O interface."""

    # True when a background hardware writer drains playback buffers asynchronously
    # (so `is_playing()` reflects real speaker activity even after `turn_complete`).
    drains_playback_async: bool = False

    @abstractmethod
    async def read_chunk(self) -> bytes | None:
        """Read next microphone capture chunk (PCM16 mono @ 16 kHz) or None if closed/empty."""

    @abstractmethod
    async def write_playback(self, pcm: bytes) -> None:
        """Enqueue playback audio (PCM16 mono @ 24 kHz), sliced to <= 50 ms frames."""

    @abstractmethod
    def drain_playback(self) -> int:
        """Immediately discard pending playback slices (<= 50 ms) and return discarded count."""

    @abstractmethod
    def is_playing(self) -> bool:
        """Return True when playback audio is queued or actively outputting."""

    @abstractmethod
    def close(self) -> None:
        """Release audio resources and clear pending buffers."""


class MockAudioIO(AudioIO):
    """In-memory AudioIO with automatic 50 ms playback slicing and drain latency metrics."""

    def __init__(self, *, slice_bytes: int = PLAYBACK_SLICE_BYTES) -> None:
        self._slice_bytes = max(2, int(slice_bytes))
        self._lock = threading.Lock()
        self._capture_queue: deque[bytes] = deque()
        self._playback_queue: deque[bytes] = deque()
        self._closed = False
        self.last_drain_ms: float = 0.0
        self.drain_count: int = 0
        self.total_playback_bytes_written: int = 0

    def feed_capture(self, pcm: bytes) -> None:
        """Push a capture chunk for subsequent `read_chunk()` calls."""
        if not pcm:
            return
        with self._lock:
            if not self._closed:
                self._capture_queue.append(bytes(pcm))

    def pop_playback_slice(self) -> bytes | None:
        """Pop one 50 ms playback slice (helper for tests/simulators)."""
        with self._lock:
            if not self._playback_queue:
                return None
            return self._playback_queue.popleft()

    @property
    def pending_playback_slices(self) -> int:
        with self._lock:
            return len(self._playback_queue)

    async def read_chunk(self) -> bytes | None:
        with self._lock:
            if self._closed or not self._capture_queue:
                return None
            return self._capture_queue.popleft()

    async def write_playback(self, pcm: bytes) -> None:
        if not pcm:
            return
        data = bytes(pcm)
        slices = [
            data[i : i + self._slice_bytes]
            for i in range(0, len(data), self._slice_bytes)
        ]
        with self._lock:
            if self._closed:
                return
            self._playback_queue.extend(slices)
            self.total_playback_bytes_written += len(data)

    def drain_playback(self) -> int:
        t0 = time.perf_counter()
        with self._lock:
            discarded = len(self._playback_queue)
            self._playback_queue.clear()
            self.drain_count += 1
        self.last_drain_ms = (time.perf_counter() - t0) * 1000.0
        return discarded

    def is_playing(self) -> bool:
        with self._lock:
            return (not self._closed) and bool(self._playback_queue)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._capture_queue.clear()
            self._playback_queue.clear()


class SoundDeviceAudioIO(AudioIO):
    """Optional real audio backend with lazy `sounddevice` import (never imported at top-level).

    Playback uses a blocking ``RawOutputStream`` (no callback) fed by a dedicated
    writer thread in <= 200 ms batches, like Jarvis 2.0. A Python output callback
    must win the GIL every 50 ms or PortAudio plays silence, which made TTS choppy
    as event-loop load grew; ``stream.write`` blocks in C with the GIL released.
    """

    drains_playback_async: bool = True

    def __init__(
        self,
        *,
        input_device: int | str | None = None,
        output_device: int | str | None = None,
        output_latency: float | str | None = None,
    ) -> None:
        self._input_device = input_device
        self._output_device = output_device
        self._output_latency = output_latency
        self._lock = threading.Lock()
        self._play_cv = threading.Condition(self._lock)
        self._capture_queue: deque[bytes] = deque(maxlen=250)
        self._playback_buf = bytearray()
        self._writing = False
        self._in_stream: Any = None
        self._out_stream: Any = None
        self._writer_thread: threading.Thread | None = None
        self._closed = False
        self.last_drain_ms: float = 0.0
        self.underflow_count: int = 0
        self.backlog_underflow_count: int = 0
        self._last_underflow_log: float = 0.0

    def start(self) -> None:
        """Open sounddevice streams lazily and spawn the playback writer thread."""
        if self._in_stream is not None or self._out_stream is not None:
            return
        import sounddevice as sd  # Lazy import by design

        with self._lock:
            self._closed = False
            self._capture_queue.clear()
            self._playback_buf.clear()
            self._writing = False

        def _in_callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            if self._closed:
                return
            with self._lock:
                self._capture_queue.append(bytes(indata))

        self._in_stream = sd.RawInputStream(
            samplerate=CAPTURE_SAMPLE_RATE,
            blocksize=CAPTURE_CHUNK_SAMPLES,
            channels=1,
            dtype="int16",
            device=self._input_device,
            callback=_in_callback,
        )
        out_kwargs: dict[str, Any] = {
            "samplerate": PLAYBACK_SAMPLE_RATE,
            "blocksize": PLAYBACK_SLICE_SAMPLES,
            "channels": 1,
            "dtype": "int16",
            "device": self._output_device,
        }
        if self._output_latency is not None:
            out_kwargs["latency"] = self._output_latency
        self._out_stream = sd.RawOutputStream(**out_kwargs)
        self._in_stream.start()
        self._out_stream.start()
        try:
            lat = float(getattr(self._out_stream, "latency", 0.0) or 0.0)
            logger.info("Playback stream open (blocking writes), output latency %.0f ms", lat * 1000.0)
        except Exception:
            pass

        self._writer_thread = threading.Thread(
            target=self._playback_writer,
            args=(self._out_stream,),
            name="jarvis3:playback_writer",
            daemon=True,
        )
        self._writer_thread.start()

    def _playback_writer(self, stream: Any) -> None:
        contiguous = False
        while True:
            with self._play_cv:
                while not self._closed and not self._playback_buf:
                    self._play_cv.wait()
                if self._closed:
                    return
                n = min(len(self._playback_buf), PLAYBACK_WRITE_BATCH_BYTES)
                batch = bytes(self._playback_buf[:n])
                del self._playback_buf[:n]
                self._writing = True
                was_contiguous = contiguous
                contiguous = bool(self._playback_buf)
            try:
                underflowed = bool(stream.write(batch))
            except Exception:
                with self._play_cv:
                    self._writing = False
                    self._play_cv.notify_all()
                    if self._closed:
                        return
                logger.warning("Playback stream write failed", exc_info=True)
                contiguous = False
                time.sleep(0.05)
                continue
            with self._play_cv:
                self._writing = False
                self._play_cv.notify_all()
            if underflowed:
                # First write after idle always reports underflow; only a
                # contiguous (backlogged) batch means the host starved mid-speech.
                self.underflow_count += 1
                if was_contiguous:
                    self.backlog_underflow_count += 1
                    now = time.monotonic()
                    if now - self._last_underflow_log >= _UNDERFLOW_LOG_INTERVAL_S:
                        self._last_underflow_log = now
                        logger.warning(
                            "Playback underflow with backlog (total=%d)",
                            self.backlog_underflow_count,
                        )

    async def read_chunk(self) -> bytes | None:
        with self._lock:
            if self._closed or not self._capture_queue:
                return None
            return self._capture_queue.popleft()

    async def write_playback(self, pcm: bytes) -> None:
        if not pcm:
            return
        usable = len(pcm) - (len(pcm) % 2)
        if usable <= 0:
            return
        with self._play_cv:
            if self._closed:
                return
            self._playback_buf.extend(memoryview(pcm)[:usable])
            self._play_cv.notify_all()

    def drain_playback(self) -> int:
        """Discard pending audio; the in-flight batch (<= 200 ms) still finishes."""
        t0 = time.perf_counter()
        with self._play_cv:
            pending = len(self._playback_buf)
            self._playback_buf.clear()
        self.last_drain_ms = (time.perf_counter() - t0) * 1000.0
        return -(-pending // PLAYBACK_SLICE_BYTES)

    def is_playing(self) -> bool:
        with self._lock:
            return (not self._closed) and (bool(self._playback_buf) or self._writing)

    def close(self) -> None:
        with self._play_cv:
            self._closed = True
            self._capture_queue.clear()
            self._playback_buf.clear()
            self._play_cv.notify_all()
        writer = self._writer_thread
        self._writer_thread = None
        if writer is not None and writer is not threading.current_thread():
            writer.join(timeout=1.0)
        for stream in (self._in_stream, self._out_stream):
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    logger.debug("Error closing sounddevice stream", exc_info=True)
        self._in_stream = None
        self._out_stream = None
