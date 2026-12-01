"""Tests for P0.6 prompts (pt-BR) and local JSONL telemetry metrics."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import threading

import pytest

from jarvis3.config.prompts import (
    PROMPT_FILES,
    build_tool_declarations,
    load_system_prompt,
)
from jarvis3.events import BaseEvent, EventBus
from jarvis3.telemetry import LocalMetricsCollector

EXPECTED_TOOLS = {
    "code_agent",
    "project_context",
    "profile_memory",
    "web_research",
    "agent_desktop",
    "drive_sync",
    "calendar_sync",
    "browser_control",
    "dispatch_team",
    "job_status",
    "job_cancel",
}


class FakeClock:
    """Deterministic mutable clock for telemetry tests."""

    def __init__(self, start_ts: float) -> None:
        self.now = float(start_ts)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += float(seconds)
        return self.now


def test_load_system_prompt_contains_all_sections_ptbr_and_untrusted() -> None:
    prompt = load_system_prompt()

    assert "Jarvis 3.0" in prompt
    assert "pt-BR" in prompt
    assert "<<<UNTRUSTED>>>" in prompt
    assert "<<<END_UNTRUSTED>>>" in prompt
    assert "`done`" in prompt
    assert "jarvis3/app.py" in prompt
    assert "jarvis2.0/" in prompt

    # All three sections concatenated
    assert "Núcleo do Sistema" in prompt
    assert "Modo Companion" in prompt
    assert "Modo Foreman" in prompt

    # Foreman confirmation levels and single announcement
    assert "Nível 1" in prompt
    assert "Nível 2" in prompt

    # All core tools referenced (incl. P1.1 drive_sync)
    for tool_name in EXPECTED_TOOLS:
        assert tool_name in prompt


def test_load_system_prompt_custom_dir_and_missing_file(tmp_path: Path) -> None:
    for idx, fname in enumerate(PROMPT_FILES, start=1):
        (tmp_path / fname).write_text(f"Seção {idx} — ação pt-BR", encoding="utf-8")

    combined = load_system_prompt(tmp_path)
    assert "Seção 1 — ação pt-BR" in combined
    assert "Seção 2 — ação pt-BR" in combined
    assert "Seção 3 — ação pt-BR" in combined

    (tmp_path / "mode_foreman.md").unlink()
    with pytest.raises(FileNotFoundError):
        load_system_prompt(tmp_path)


def test_build_tool_declarations_has_all_valid_schemas() -> None:
    declarations = build_tool_declarations()
    names = {decl["name"] for decl in declarations}

    assert len(declarations) == len(EXPECTED_TOOLS)
    assert names == EXPECTED_TOOLS
    assert "drive_sync" in names

    for decl in declarations:
        assert isinstance(decl["name"], str) and decl["name"]
        assert isinstance(decl["description"], str) and decl["description"].strip()
        params = decl["parameters"]
        assert isinstance(params, dict)
        assert params["type"] == "OBJECT"
        props = params["properties"]
        assert isinstance(props, dict)
        required = params["required"]
        assert isinstance(required, list)
        for req_key in required:
            assert req_key in props
        for prop_schema in props.values():
            assert isinstance(prop_schema, dict)
            assert prop_schema.get("type") in {
                "STRING",
                "INTEGER",
                "NUMBER",
                "BOOLEAN",
                "ARRAY",
                "OBJECT",
            }
            assert isinstance(prop_schema.get("description"), str)

    desktop = next(d for d in declarations if d["name"] == "agent_desktop")
    assert desktop["parameters"]["required"] == ["command"]
    assert "snapshot" in desktop["parameters"]["properties"]["command"]["enum"]

    calendar = next(d for d in declarations if d["name"] == "calendar_sync")
    assert calendar["parameters"]["required"] == ["command"]
    assert calendar["parameters"]["properties"]["command"]["enum"] == [
        "status",
        "list_events",
        "create_event",
    ]
    for field in (
        "day",
        "time_min",
        "time_max",
        "max_results",
        "summary",
        "start",
        "end",
        "location",
        "description",
    ):
        assert field in calendar["parameters"]["properties"]

    browser = next(d for d in declarations if d["name"] == "browser_control")
    assert browser["parameters"]["required"] == ["command"]
    assert browser["parameters"]["properties"]["command"]["enum"] == [
        "open_url",
        "navigate",
        "fill",
        "click",
        "extract_text",
        "read",
        "screenshot",
    ]
    for field in ("url", "selector", "text", "instruction"):
        assert field in browser["parameters"]["properties"]

    dispatch = next(d for d in declarations if d["name"] == "dispatch_team")
    assert dispatch["parameters"]["required"] == ["team", "prompt"]
    assert dispatch["parameters"]["properties"]["team"]["enum"] == [
        "build_app",
        "read_docs",
        "hermes_squad",
        "openbot_builder",
        "docs_bot",
    ]
    for field in ("team", "intent", "prompt", "path", "workspace_id"):
        assert field in dispatch["parameters"]["properties"]

    # Fresh copy isolation
    declarations[0]["name"] = "mutated"
    assert {d["name"] for d in build_tool_declarations()} == EXPECTED_TOOLS


def test_local_metrics_event_bus_reload_and_exact_summary(tmp_path: Path) -> None:
    # 2026-11-21T12:00:00Z
    base_ts = datetime(2026, 11, 21, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    clock = FakeClock(base_ts)
    bus = EventBus()

    collector = LocalMetricsCollector(tmp_path, event_bus=bus, clock=clock)

    # Emit job_done, job_failed, job_cancelled via EventBus
    bus.publish(
        BaseEvent(
            event_type="job_done",
            payload={"job_id": "j-1", "duration_ms": 1000.0, "outcome_status": "done"},
        )
    )
    clock.advance(600)  # +10 min
    bus.publish(
        BaseEvent(
            event_type="job_failed",
            payload={"job_id": "j-2", "duration_ms": 2000.0, "outcome_status": "failed"},
        )
    )
    clock.advance(600)  # +20 min
    bus.publish(
        BaseEvent(
            event_type="job_cancelled",
            payload={"job_id": "j-3", "duration_ms": 3000.0},
        )
    )

    # Emit live_reconnected events spanning exactly 2 hours from base_ts
    bus.publish(
        BaseEvent(
            event_type="live_reconnected",
            payload={
                "reason": "live_stalled",
                "resumed_handle": True,
                "restored_from_ledger": False,
            },
        )
    )
    clock.advance(2400)  # +60 min total
    bus.publish(
        BaseEvent(
            event_type="live_reconnected",
            payload={
                "reason": "network",
                "resumed_handle": False,
                "restored_from_ledger": True,
            },
        )
    )
    clock.advance(3600)  # +120 min (2.0 hours total span from base_ts)
    bus.publish(
        BaseEvent(
            event_type="live_reconnected",
            payload={
                "reason": "server_close",
                "resumed_handle": True,
                "restored_from_ledger": False,
            },
        )
    )

    # Emit barge_in_triggered (both latency_ms and VoiceHost's drain_ms)
    bus.publish(
        BaseEvent(
            event_type="barge_in_triggered",
            payload={"latency_ms": 40.0, "reason": "hotkey"},
        )
    )
    bus.publish(
        BaseEvent(
            event_type="barge_in_triggered",
            payload={"drain_ms": 120.0, "reason": "voice_vad"},
        )
    )
    bus.publish(
        BaseEvent(
            event_type="barge_in_triggered",
            payload={"latency_ms": 80.0, "reason": "stop_command"},
        )
    )

    # Daily JSONL file created with expected YYYY-MM-DD name
    daily_file = tmp_path / "2026-11-21.jsonl"
    assert daily_file.is_file()

    # Close collector and verify further events are ignored
    collector.close()
    collector.close()  # idempotent
    bus.publish(
        BaseEvent(
            event_type="job_done",
            payload={"job_id": "j-ignored", "duration_ms": 99999.0},
        )
    )

    # Reload from disk using a fresh instance
    reloaded = LocalMetricsCollector(tmp_path, clock=clock)
    all_records = reloaded.read_all()
    assert len(all_records) == 9
    assert all(r.get("job_id") != "j-ignored" for r in all_records)

    summary = reloaded.summary()
    assert summary["job_count"] == 3
    assert summary["avg_job_duration_ms"] == pytest.approx(2000.0)
    assert summary["reconnect_count"] == 3
    # 3 reconnects over 2.0 hours = 1.5 reconnects/hour
    assert summary["reconnects_per_hour"] == pytest.approx(1.5)
    assert summary["barge_in_count"] == 3
    # median([40.0, 80.0, 120.0]) == 80.0
    assert summary["median_barge_in_latency_ms"] == pytest.approx(80.0)


def test_local_metrics_explicit_methods_short_window_and_thread_safety(tmp_path: Path) -> None:
    base_ts = datetime(2026, 11, 21, 15, 0, 0, tzinfo=timezone.utc).timestamp()
    clock = FakeClock(base_ts)
    collector = LocalMetricsCollector(tmp_path, clock=clock)

    # Empty summary
    assert collector.summary() == {
        "job_count": 0,
        "avg_job_duration_ms": 0.0,
        "reconnect_count": 0,
        "reconnects_per_hour": 0.0,
        "barge_in_count": 0,
        "median_barge_in_latency_ms": 0.0,
    }

    # Short window (< 1 hour) clamps denominator to 1.0 hour
    collector.record_reconnect("stall", True, False)
    clock.advance(30)
    collector.record_reconnect("network", False, True)

    # Even number of barge-in samples -> exact average of two middle values
    collector.record_barge_in(50.0, "hotkey")
    collector.record_barge_in(90.0, "vad")
    collector.record_barge_in(110.0, "vad")
    collector.record_barge_in(200.0, "stop")

    summary = collector.summary()
    assert summary["reconnect_count"] == 2
    assert summary["reconnects_per_hour"] == pytest.approx(2.0)
    assert summary["barge_in_count"] == 4
    assert summary["median_barge_in_latency_ms"] == pytest.approx(100.0)

    # Concurrent thread-safe writes
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            for n in range(5):
                collector.record_job_duration(f"t{idx}-{n}", 100.0 * (n + 1), "done")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    final_summary = collector.summary()
    assert final_summary["job_count"] == 20
    assert final_summary["avg_job_duration_ms"] == pytest.approx(300.0)
