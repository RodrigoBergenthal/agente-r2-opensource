"""Tests for P0.5a core hardening fixes: EventBus, AdapterRegistry, JobRuntime, PtBrTextInjector."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.adapters.teams import SLOT_RESERVED_MESSAGE, ColabSlotAdapter
from jarvis3.events import BaseEvent, EventBus
from jarvis3.jobs import (
    AdapterRegistry,
    AdapterUnavailableError,
    Artifact,
    HealthStatus,
    JobRuntime,
    JobSpec,
    JobState,
)
from jarvis3.ptbr import (
    InMemoryClipboard,
    MockPasteDriver,
    PtBrTextInjector,
    WindowsClipboard,
)

TEAMS_YAML = Path(__file__).resolve().parents[1] / "config" / "teams.yaml"


# ---------------------------------------------------------------------------
# 1. EventBus cross-thread async dispatch via attach_loop / loop
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_event_bus_attach_loop_dispatches_async_handler_from_worker_thread() -> None:
    loop = asyncio.get_running_loop()
    bus = EventBus()
    bus.attach_loop(loop)

    received: list[tuple[str, dict[str, Any]]] = []
    done = asyncio.Event()

    async def on_event(ev: BaseEvent) -> None:
        received.append((ev.event_type, dict(ev.payload)))
        done.set()

    bus.subscribe("cross_thread_ping", on_event)

    def worker() -> None:
        bus.publish(BaseEvent(event_type="cross_thread_ping", payload={"origin": "thread"}))

    t = threading.Thread(target=worker, name="test-eventbus-worker")
    t.start()
    t.join(timeout=2.0)
    assert not t.is_alive()

    await asyncio.wait_for(done.wait(), timeout=2.0)
    assert received == [("cross_thread_ping", {"origin": "thread"})]


@pytest.mark.asyncio
async def test_event_bus_init_loop_dispatches_awaitable_from_worker_thread() -> None:
    loop = asyncio.get_running_loop()
    bus = EventBus(loop=loop)

    received: list[str] = []
    done = asyncio.Event()

    async def _finish(val: str) -> None:
        received.append(val)
        done.set()

    def sync_returning_coro(ev: BaseEvent):
        return _finish(str(ev.payload.get("msg", "")))

    bus.subscribe("awaitable_evt", sync_returning_coro)

    t = threading.Thread(
        target=lambda: bus.publish(BaseEvent("awaitable_evt", payload={"msg": "ok-from-thread"}))
    )
    t.start()
    t.join(timeout=2.0)

    await asyncio.wait_for(done.wait(), timeout=2.0)
    assert received == ["ok-from-thread"]


# ---------------------------------------------------------------------------
# 2. AdapterRegistry.resolve() respects enabled: false while keeping colab slot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_blocks_disabled_team_even_with_healthy_adapter() -> None:
    registry = AdapterRegistry(TEAMS_YAML)
    healthy_home_bot = MockAdapter(
        name="home_bot",
        health=HealthStatus(status="healthy", latency_ms=1.0, reason="ok"),
    )
    registry.register_instance("home_bot", healthy_home_bot)

    with pytest.raises(AdapterUnavailableError) as exc_info:
        await registry.resolve("home_automation")

    assert exc_info.value.team_name == "home_automation"
    assert exc_info.value.reasons == {"home_automation": "disabled"}

    # Even with require_healthy=False, disabled teams must not resolve
    with pytest.raises(AdapterUnavailableError) as exc_info_no_hc:
        await registry.resolve("home_automation", require_healthy=False)
    assert exc_info_no_hc.value.reasons == {"home_automation": "disabled"}


@pytest.mark.asyncio
async def test_registry_preserves_colab_slot_reserved_contract() -> None:
    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_factory("colab", ColabSlotAdapter)

    with pytest.raises(AdapterUnavailableError) as exc_info:
        await registry.resolve("remote_compute")
    assert exc_info.value.primary_adapter is not None
    assert exc_info.value.reasons == {"colab": "slot_reserved_p0"}

    runtime = JobRuntime(registry, event_bus=EventBus())
    handle = await runtime.start(
        JobSpec(team="remote_compute", intent="run_notebook", prompt="Roda notebook")
    )
    res = await runtime.wait(handle.job_id, timeout=1.0)
    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "SLOT_RESERVED"
    assert res.outcome.voice_summary == SLOT_RESERVED_MESSAGE


# ---------------------------------------------------------------------------
# 3. JobRuntime: cancel_reason, backend/has_artifact/content_ready, peek, threads
# ---------------------------------------------------------------------------


def _make_runtime(
    adapter: MockAdapter,
    *,
    team: str = "mock_team",
    event_bus: EventBus | None = None,
    default_cancel_grace_s: float = 0.5,
) -> JobRuntime:
    registry = AdapterRegistry()
    registry.register_instance(adapter.name, adapter)
    registry.register_team(team, primary=adapter.name)
    return JobRuntime(
        registry,
        event_bus=event_bus,
        default_cancel_grace_s=default_cancel_grace_s,
    )


@pytest.mark.asyncio
async def test_job_runtime_cancel_preserves_hud_button_reason() -> None:
    bus = EventBus()
    events: list[BaseEvent] = []
    bus.subscribe("job_cancelled", events.append)

    adapter = MockAdapter(duration_s=1.0, cooperative_cancel=True)
    runtime = _make_runtime(adapter, event_bus=bus, default_cancel_grace_s=0.5)

    handle = await runtime.start(
        JobSpec(team="mock_team", intent="edit", prompt="Tarefa cancelada pela UI")
    )
    await asyncio.sleep(0.03)

    acks = await runtime.cancel(handle.job_id, reason="hud_button")
    assert len(acks) == 1
    assert acks[0].accepted is True
    assert acks[0].forced is False
    assert acks[0].reason == "hud_button"

    res = await runtime.wait(handle.job_id, timeout=1.0)
    assert res.state == JobState.CANCELLED
    assert res.metrics.get("reason") == "hud_button"
    assert len(events) == 1
    assert events[0].payload["by"] == "hud_button"
    assert events[0].payload["forced"] is False


@pytest.mark.asyncio
async def test_job_runtime_publishes_backend_has_artifact_and_content_ready() -> None:
    bus = EventBus()
    events: list[BaseEvent] = []
    bus.subscribe(None, events.append)

    adapter = MockAdapter(
        name="code_mock",
        backend="antigravity",
        duration_s=0.02,
        voice_summary="Patch gerado com sucesso.",
        untrusted_payload="## Diff\n+ linha nova",
        artifacts=[
            Artifact(
                kind="diff",
                label="Relatório do Patch",
                uri="file:///tmp/patch.diff",
            )
        ],
    )
    runtime = _make_runtime(adapter, event_bus=bus)

    handle = await runtime.start(
        JobSpec(team="mock_team", intent="edit", prompt="Aplica patch")
    )
    res = await runtime.wait(handle.job_id, timeout=1.0)
    assert res.state == JobState.DONE

    progress_with_backend = [
        ev for ev in events if ev.event_type == "job_progress" and ev.payload.get("backend") == "antigravity"
    ]
    assert progress_with_backend, "Expected job_progress event with backend='antigravity'"

    done_events = [ev for ev in events if ev.event_type == "job_done"]
    assert len(done_events) == 1
    assert done_events[0].payload["backend"] == "antigravity"
    assert done_events[0].payload["has_artifact"] is True

    content_events = [ev for ev in events if ev.event_type == "content_ready"]
    assert len(content_events) == 1
    assert content_events[0].payload["title"] == "Relatório do Patch"
    assert content_events[0].payload["kind"] == "diff"
    assert content_events[0].payload["markdown_body"] == "## Diff\n+ linha nova"


@pytest.mark.asyncio
async def test_job_runtime_peek_pending_nudges_does_not_mark_announced() -> None:
    adapter = MockAdapter(duration_s=0.01, voice_summary="Concluído.")
    runtime = _make_runtime(adapter)

    handle = await runtime.start(JobSpec(team="mock_team", intent="ask", prompt="Ping"))
    await runtime.wait(handle.job_id, timeout=1.0)

    peek1 = runtime.peek_pending_nudges()
    peek2 = runtime.peek_pending_nudges()
    assert [r.job_id for r in peek1] == [handle.job_id]
    assert [r.job_id for r in peek2] == [handle.job_id]
    assert peek1[0].announced is False
    assert runtime.status(handle.job_id)[0].announced is False

    # After mark_announced, peek becomes empty
    assert runtime.mark_announced(handle.job_id) is True
    assert runtime.peek_pending_nudges() == []
    assert runtime.consume_pending_nudges() == []


@pytest.mark.asyncio
async def test_job_runtime_concurrent_status_reads_from_threads() -> None:
    adapter = MockAdapter(duration_s=0.02)
    runtime = _make_runtime(adapter)

    errors: list[BaseException] = []
    stop_flag = threading.Event()

    def reader_thread() -> None:
        try:
            while not stop_flag.is_set():
                snaps = runtime.status("all")
                for s in snaps:
                    _ = (s.job_id, s.state, s.elapsed_s)
        except BaseException as exc:  # pragma: no cover - regression guard
            errors.append(exc)

    threads = [threading.Thread(target=reader_thread) for _ in range(4)]
    for t in threads:
        t.start()

    try:
        handles = [
            await runtime.start(
                JobSpec(team="mock_team", intent="ask", prompt=f"Job {i}", read_only=True)
            )
            for i in range(25)
        ]
        await asyncio.gather(*(runtime.wait(h.job_id, timeout=2.0) for h in handles))
    finally:
        stop_flag.set()
        for t in threads:
            t.join(timeout=2.0)

    assert errors == []
    assert len(runtime.status("all")) == 25


# ---------------------------------------------------------------------------
# 4. PtBrTextInjector default restore_delay_s and clear() on previous is None
# ---------------------------------------------------------------------------


def test_ptbr_injector_default_restore_delay_by_clipboard_type() -> None:
    mem_clip = InMemoryClipboard("abc")
    mem_driver = MockPasteDriver(mem_clip)
    mem_inj = PtBrTextInjector(mem_clip, mem_driver)
    assert mem_inj.restore_delay_s == 0.0

    win_clip = WindowsClipboard()
    win_driver = MockPasteDriver(mem_clip)
    win_inj = PtBrTextInjector(win_clip, win_driver)
    assert win_inj.restore_delay_s == pytest.approx(0.10)

    # Explicit override still respected
    custom_inj = PtBrTextInjector(win_clip, win_driver, restore_delay_s=0.25)
    assert custom_inj.restore_delay_s == pytest.approx(0.25)


def test_ptbr_injector_clears_clipboard_when_previous_is_none() -> None:
    clip = InMemoryClipboard(None)
    driver = MockPasteDriver(clip)
    inj = PtBrTextInjector(clip, driver)

    outcome = inj.inject("coração", read_back=driver.read_back)
    assert outcome.status == "done"
    assert clip.get_text() is None

    # Backend without clear() must still work safely
    class MinimalClipboard:
        def __init__(self) -> None:
            self._val: str | None = None

        def get_text(self) -> str | None:
            return self._val

        def set_text(self, text: str) -> None:
            self._val = text

    min_clip = MinimalClipboard()
    min_driver = MockPasteDriver(min_clip)
    min_inj = PtBrTextInjector(min_clip, min_driver)
    outcome2 = min_inj.inject("ação", read_back=min_driver.read_back)
    assert outcome2.status == "done"
