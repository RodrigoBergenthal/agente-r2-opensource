"""Offline tests for SoundDeviceAudioIO blocking batched playback (choppy-TTS hotfix)."""

from __future__ import annotations

import sys
import threading
import time
import types
from typing import Any

import pytest

from jarvis3.voice.audio_io import (
    PLAYBACK_SAMPLE_RATE,
    PLAYBACK_SLICE_BYTES,
    PLAYBACK_WRITE_BATCH_BYTES,
    SoundDeviceAudioIO,
)


class _FakeInputStream:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.started = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.started = False

    def close(self) -> None:
        self.closed = True


class _FakeOutputStream(_FakeInputStream):
    latency = 0.09

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.writes: list[bytes] = []
        self.gate = threading.Event()
        self.gate.set()
        self.underflow_results: list[bool] = []

    def write(self, data: bytes) -> bool:
        self.gate.wait(timeout=5.0)
        self.writes.append(bytes(data))
        return self.underflow_results.pop(0) if self.underflow_results else False


@pytest.fixture
def fake_sd(monkeypatch: pytest.MonkeyPatch) -> types.SimpleNamespace:
    created: dict[str, Any] = {}

    def _raw_in(**kwargs: Any) -> _FakeInputStream:
        created["in"] = _FakeInputStream(**kwargs)
        return created["in"]

    def _raw_out(**kwargs: Any) -> _FakeOutputStream:
        created["out"] = _FakeOutputStream(**kwargs)
        return created["out"]

    module = types.ModuleType("sounddevice")
    module.RawInputStream = _raw_in  # type: ignore[attr-defined]
    module.RawOutputStream = _raw_out  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    return types.SimpleNamespace(created=created)


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


def test_output_stream_is_blocking_with_v2_format(fake_sd) -> None:
    io = SoundDeviceAudioIO()
    io.start()
    try:
        out_kwargs = fake_sd.created["out"].kwargs
        assert "callback" not in out_kwargs
        assert out_kwargs["samplerate"] == PLAYBACK_SAMPLE_RATE == 24000
        assert out_kwargs["channels"] == 1
        assert out_kwargs["dtype"] == "int16"
        assert "latency" not in out_kwargs
        assert "callback" in fake_sd.created["in"].kwargs  # duplex mic stays callback-driven
        assert fake_sd.created["in"].started and fake_sd.created["out"].started
    finally:
        io.close()


def test_output_latency_override_passed_through(fake_sd) -> None:
    io = SoundDeviceAudioIO(output_latency="high")
    io.start()
    try:
        assert fake_sd.created["out"].kwargs["latency"] == "high"
    finally:
        io.close()


@pytest.mark.asyncio
async def test_playback_written_in_ordered_batches_capped_at_200ms(fake_sd) -> None:
    io = SoundDeviceAudioIO()
    io.start()
    out = fake_sd.created["out"]
    out.gate.clear()  # hold the writer so all audio queues up first
    try:
        chunks = [bytes([i % 251, (i * 7) % 251]) * 1500 for i in range(10)]  # 10 x 3000 B
        await io.write_playback(chunks[0])
        assert _wait_until(lambda: io.is_playing())
        for c in chunks[1:]:
            await io.write_playback(c)
        out.gate.set()
        assert _wait_until(lambda: not io.is_playing())
        joined = b"".join(out.writes)
        assert joined == b"".join(chunks)
        assert all(len(w) <= PLAYBACK_WRITE_BATCH_BYTES for w in out.writes)
        # Backlog gets coalesced into full ~200 ms writes (not 50 ms slices).
        assert any(len(w) == PLAYBACK_WRITE_BATCH_BYTES for w in out.writes)
        assert len(out.writes) < len(chunks)
    finally:
        io.close()


@pytest.mark.asyncio
async def test_drain_discards_pending_and_reports_slices(fake_sd) -> None:
    io = SoundDeviceAudioIO()
    io.start()
    out = fake_sd.created["out"]
    out.gate.clear()
    try:
        first = b"\x01\x00" * (PLAYBACK_WRITE_BATCH_BYTES // 2)
        await io.write_playback(first)
        assert _wait_until(lambda: io._writing)
        pending = b"\x02\x00" * (PLAYBACK_SLICE_BYTES * 2)  # 4 slices worth of bytes
        await io.write_playback(pending)
        assert io.drain_playback() == 4
        assert io.last_drain_ms <= 50.0
        out.gate.set()
        assert _wait_until(lambda: not io.is_playing())
        assert out.writes == [first]
        assert io.drain_playback() == 0
    finally:
        io.close()


@pytest.mark.asyncio
async def test_odd_length_and_empty_writes_ignored_safely(fake_sd) -> None:
    io = SoundDeviceAudioIO()
    io.start()
    out = fake_sd.created["out"]
    try:
        await io.write_playback(b"")
        await io.write_playback(b"\x01")
        await io.write_playback(b"\x01\x02\x03")
        assert _wait_until(lambda: not io.is_playing() and bool(out.writes))
        assert b"".join(out.writes) == b"\x01\x02"
    finally:
        io.close()


@pytest.mark.asyncio
async def test_underflow_counted_only_as_backlog_when_contiguous(fake_sd) -> None:
    io = SoundDeviceAudioIO()
    io.start()
    out = fake_sd.created["out"]
    try:
        # Idle-start underflow: expected, not a backlog underflow.
        out.underflow_results = [True]
        await io.write_playback(b"\x00\x01" * 100)
        assert _wait_until(lambda: len(out.writes) == 1 and not io.is_playing())
        assert io.underflow_count == 1
        assert io.backlog_underflow_count == 0

        # Two contiguous batches; second reports underflow -> host starved mid-speech.
        out.gate.clear()
        out.underflow_results = [False, True]
        await io.write_playback(b"\x00\x02" * PLAYBACK_WRITE_BATCH_BYTES)
        out.gate.set()
        assert _wait_until(lambda: len(out.writes) == 3 and not io.is_playing())
        assert io.underflow_count == 2
        assert io.backlog_underflow_count == 1
    finally:
        io.close()


@pytest.mark.asyncio
async def test_close_stops_writer_and_restart_works(fake_sd) -> None:
    io = SoundDeviceAudioIO()
    io.start()
    first_out = fake_sd.created["out"]
    writer = io._writer_thread
    assert writer is not None and writer.is_alive()
    io.close()
    assert not writer.is_alive()
    assert first_out.closed
    assert not io.is_playing()
    await io.write_playback(b"\x01\x02")  # ignored after close
    assert first_out.writes == []

    io.start()
    second_out = fake_sd.created["out"]
    assert second_out is not first_out
    try:
        await io.write_playback(b"\x03\x04" * 10)
        assert _wait_until(lambda: bool(second_out.writes))
        assert b"".join(second_out.writes) == b"\x03\x04" * 10
    finally:
        io.close()
