"""Local thread-safe JSONL telemetry metrics collector for Jarvis 3.0."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import statistics
import threading
import time
from typing import Any, Callable

from jarvis3.events import BaseEvent, EventBus

logger = logging.getLogger(__name__)


class LocalMetricsCollector:
    """Thread-safe local JSONL telemetry collector subscribed to EventBus.

    Persists daily ``YYYY-MM-DD.jsonl`` metric files under ``metrics_dir``
    with zero external network calls.
    """

    def __init__(
        self,
        metrics_dir: Path | str,
        *,
        event_bus: EventBus | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._metrics_dir = Path(metrics_dir)
        self._metrics_dir.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.Lock()
        self._closed = False
        self._unsubscribes: list[Callable[[], None]] = []

        if event_bus is not None:
            self._unsubscribes.extend(
                [
                    event_bus.subscribe("job_done", self._on_job_event),
                    event_bus.subscribe("job_failed", self._on_job_event),
                    event_bus.subscribe("job_cancelled", self._on_job_event),
                    event_bus.subscribe("live_reconnected", self._on_live_reconnected),
                    event_bus.subscribe("barge_in_triggered", self._on_barge_in_triggered),
                ]
            )

    @property
    def metrics_dir(self) -> Path:
        """Directory where daily JSONL metric files are stored."""
        return self._metrics_dir

    def _daily_file_for(self, ts: float) -> Path:
        day_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        return self._metrics_dir / f"{day_str}.jsonl"

    def _append_record(self, record: dict[str, Any]) -> dict[str, Any]:
        ts = float(record["ts"])
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self._metrics_dir.mkdir(parents=True, exist_ok=True)
            path = self._daily_file_for(ts)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
        return record

    def _on_job_event(self, event: BaseEvent) -> None:
        payload = event.payload or {}
        job_id = str(payload.get("job_id") or "")
        raw_duration = payload.get("duration_ms", 0.0)
        try:
            duration_ms = float(raw_duration)
        except (TypeError, ValueError):
            duration_ms = 0.0

        default_status = {
            "job_done": "done",
            "job_failed": "failed",
            "job_cancelled": "cancelled",
        }.get(event.event_type, event.event_type)

        if event.event_type == "job_cancelled":
            status = str(payload.get("status") or default_status)
        else:
            status = str(
                payload.get("outcome_status")
                or payload.get("status")
                or default_status
            )

        self.record_job_duration(job_id, duration_ms, status)

    def _on_live_reconnected(self, event: BaseEvent) -> None:
        payload = event.payload or {}
        reason = str(payload.get("reason") or "unknown")
        resumed_handle = bool(payload.get("resumed_handle", False))
        restored_from_ledger = bool(payload.get("restored_from_ledger", False))
        self.record_reconnect(reason, resumed_handle, restored_from_ledger)

    def _on_barge_in_triggered(self, event: BaseEvent) -> None:
        payload = event.payload or {}
        raw_latency = payload.get("latency_ms")
        if raw_latency is None:
            raw_latency = payload.get("drain_ms", 0.0)
        try:
            latency_ms = float(raw_latency)
        except (TypeError, ValueError):
            latency_ms = 0.0
        reason = str(payload.get("reason") or "unknown")
        self.record_barge_in(latency_ms, reason)

    def record_job_duration(
        self,
        job_id: str,
        duration_ms: float,
        status: str,
    ) -> dict[str, Any]:
        """Record a terminal job execution duration and status."""
        record: dict[str, Any] = {
            "type": "job",
            "ts": float(self._clock()),
            "job_id": str(job_id),
            "duration_ms": float(duration_ms),
            "status": str(status),
        }
        return self._append_record(record)

    def record_reconnect(
        self,
        reason: str,
        resumed_handle: bool,
        restored_from_ledger: bool,
    ) -> dict[str, Any]:
        """Record a Gemini Live reconnection event."""
        record: dict[str, Any] = {
            "type": "reconnect",
            "ts": float(self._clock()),
            "reason": str(reason),
            "resumed_handle": bool(resumed_handle),
            "restored_from_ledger": bool(restored_from_ledger),
        }
        return self._append_record(record)

    def record_barge_in(
        self,
        latency_ms: float,
        reason: str,
    ) -> dict[str, Any]:
        """Record a barge-in interruption latency measurement."""
        record: dict[str, Any] = {
            "type": "barge_in",
            "ts": float(self._clock()),
            "latency_ms": float(latency_ms),
            "reason": str(reason),
        }
        return self._append_record(record)

    def read_all(self) -> list[dict[str, Any]]:
        """Read all persisted JSONL metric records in chronological file order."""
        records: list[dict[str, Any]] = []
        with self._lock:
            if not self._metrics_dir.exists():
                return records
            files = sorted(self._metrics_dir.glob("*.jsonl"))
            for path in files:
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    logger.warning("Failed reading telemetry file %s", path)
                    continue
                for line in text.splitlines():
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        item = json.loads(stripped)
                    except json.JSONDecodeError:
                        logger.warning("Skipping malformed JSONL line in %s", path)
                        continue
                    if isinstance(item, dict):
                        records.append(item)
        return records

    def summary(self) -> dict[str, Any]:
        """Compute aggregate local metrics from all persisted records."""
        records = self.read_all()

        job_durations: list[float] = []
        reconnect_timestamps: list[float] = []
        barge_in_latencies: list[float] = []
        all_timestamps: list[float] = []

        for rec in records:
            ts = rec.get("ts")
            if isinstance(ts, (int, float)):
                all_timestamps.append(float(ts))

            rec_type = rec.get("type")
            if rec_type == "job":
                dur = rec.get("duration_ms")
                if isinstance(dur, (int, float)):
                    job_durations.append(float(dur))
            elif rec_type == "reconnect":
                if isinstance(ts, (int, float)):
                    reconnect_timestamps.append(float(ts))
                else:
                    reconnect_timestamps.append(0.0)
            elif rec_type == "barge_in":
                lat = rec.get("latency_ms")
                if isinstance(lat, (int, float)):
                    barge_in_latencies.append(float(lat))

        job_count = len(job_durations)
        avg_job_duration_ms = (
            sum(job_durations) / job_count if job_count > 0 else 0.0
        )

        reconnect_count = len(reconnect_timestamps)
        if reconnect_count == 0:
            reconnects_per_hour = 0.0
        else:
            ts_pool = all_timestamps or reconnect_timestamps
            span_s = max(ts_pool) - min(ts_pool) if len(ts_pool) >= 2 else 0.0
            span_hours = max(span_s / 3600.0, 1.0)
            reconnects_per_hour = reconnect_count / span_hours

        barge_in_count = len(barge_in_latencies)
        median_barge_in_latency_ms = (
            float(statistics.median(barge_in_latencies))
            if barge_in_count > 0
            else 0.0
        )

        return {
            "job_count": job_count,
            "avg_job_duration_ms": avg_job_duration_ms,
            "reconnect_count": reconnect_count,
            "reconnects_per_hour": reconnects_per_hour,
            "barge_in_count": barge_in_count,
            "median_barge_in_latency_ms": median_barge_in_latency_ms,
        }

    def close(self) -> None:
        """Unsubscribe from EventBus cleanly (idempotent)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            unsubs = list(self._unsubscribes)
            self._unsubscribes.clear()

        for unsub in unsubs:
            try:
                unsub()
            except Exception:
                logger.exception("Error unsubscribing LocalMetricsCollector handler")
