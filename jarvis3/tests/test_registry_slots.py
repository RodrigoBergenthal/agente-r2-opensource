"""Tests for AdapterRegistry, CodeAgentAdapter failover, and reserved ColabSlotAdapter."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis3.adapters.code_agent import CodeAgentAdapter, StubCodeAgentBackend
from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.adapters.teams import SLOT_RESERVED_MESSAGE, ColabSlotAdapter
from jarvis3.events import EventBus
from jarvis3.jobs import (
    AdapterRegistry,
    AdapterUnavailableError,
    HealthStatus,
    JobRuntime,
    JobSpec,
    JobState,
    TeamNotFoundError,
)

TEAMS_YAML = Path(__file__).resolve().parents[1] / "config" / "teams.yaml"


@pytest.mark.asyncio
async def test_registry_loads_teams_yaml_and_lists_slots() -> None:
    registry = AdapterRegistry(TEAMS_YAML)
    slots = {slot["name"]: slot for slot in registry.list_slots()}

    assert "code_repo" in slots
    assert slots["code_repo"]["adapter"] == "code_agent"
    assert slots["code_repo"]["primary"] == "antigravity"
    assert slots["code_repo"]["fallback"] == "cursor"

    assert "remote_compute" in slots
    assert slots["remote_compute"]["enabled"] is False
    assert slots["remote_compute"]["primary"] == "colab"
    assert slots["remote_compute"]["job_type"] == "remote_notebook"

    assert "build_app" in slots
    assert slots["build_app"]["primary"] == "hermes_squad"
    assert slots["build_app"]["secondary"] == "openbot_builder"


@pytest.mark.asyncio
async def test_registry_lazy_instantiation_and_primary_to_secondary_failover() -> None:
    registry = AdapterRegistry(TEAMS_YAML)
    created: list[str] = []

    def make_hermes(_cfg: dict) -> MockAdapter:
        created.append("hermes_squad")
        return MockAdapter(
            name="hermes_squad",
            backend="hermes",
            health=HealthStatus(status="unavailable", reason="connection_refused"),
        )

    def make_openbot(_cfg: dict) -> MockAdapter:
        created.append("openbot_builder")
        return MockAdapter(
            name="openbot_builder",
            backend="openbot",
            health=HealthStatus(status="healthy", latency_ms=2.5, reason="ok"),
        )

    registry.register_factory("hermes_squad", make_hermes)
    registry.register_factory("openbot_builder", make_openbot)

    # Lazy: neither factory has been called yet
    assert created == []
    assert not registry.is_instantiated("hermes_squad")
    assert not registry.is_instantiated("openbot_builder")

    # Resolve triggers failover hermes_squad (unavailable) -> openbot_builder (healthy)
    resolved = await registry.resolve("build_app")
    assert resolved.name == "openbot_builder"
    assert created == ["hermes_squad", "openbot_builder"]

    # Second resolve reuses cached instances (factories not called again)
    resolved_again = await registry.resolve("build_app")
    assert resolved_again is resolved
    assert created == ["hermes_squad", "openbot_builder"]


@pytest.mark.asyncio
async def test_registry_errors_for_unknown_or_all_unavailable() -> None:
    registry = AdapterRegistry()
    with pytest.raises(TeamNotFoundError):
        await registry.resolve("nao_existe")

    registry.register_team("broken", primary="p1", secondary="p2")
    registry.register_instance(
        "p1",
        MockAdapter(name="p1", health=HealthStatus(status="unavailable", reason="down_1")),
    )
    registry.register_instance(
        "p2",
        MockAdapter(name="p2", health=HealthStatus(status="unavailable", reason="down_2")),
    )
    with pytest.raises(AdapterUnavailableError) as exc_info:
        await registry.resolve("broken")
    assert exc_info.value.reasons == {"p1": "down_1", "p2": "down_2"}


@pytest.mark.asyncio
async def test_code_agent_modes_and_antigravity_primary_to_cursor_failover() -> None:
    # Mode contract checks
    assert CodeAgentAdapter.mode_config("ask")["read_only"] is True
    assert CodeAgentAdapter.mode_config("plan")["read_only"] is True
    edit_cfg = CodeAgentAdapter.mode_config("edit")
    assert edit_cfg["read_only"] is False
    assert edit_cfg["workspace_lock"] == "exclusive"

    with pytest.raises(ValueError):
        CodeAgentAdapter.mode_config("invalid_mode")

    # Case 1: antigravity healthy -> preferred backend selected
    ag_ok = StubCodeAgentBackend("antigravity", healthy=True)
    cur_ok = StubCodeAgentBackend("cursor", healthy=True)
    adapter_primary = CodeAgentAdapter(
        backends={"antigravity": ag_ok, "cursor": cur_ok},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )
    h_primary = await adapter_primary.healthcheck()
    assert h_primary.status == "healthy"

    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_instance("code_agent", adapter_primary)
    runtime = JobRuntime(registry, event_bus=EventBus())

    handle = await runtime.start(
        JobSpec(team="code_repo", intent="plan", prompt="Planeja P0.1", workspace_id="jarvis-3.0")
    )
    res = await runtime.wait(handle.job_id, timeout=1.0)
    assert res.state == JobState.DONE
    assert res.metrics["backend_used"] == "antigravity"
    assert res.metrics["fallback_triggered"] is False
    assert res.metrics["read_only"] is True
    assert res.outcome.untrusted_payload.startswith("<<<UNTRUSTED")
    assert len(ag_ok.calls) == 1
    assert len(cur_ok.calls) == 0

    # Case 2: antigravity unavailable -> automatic failover to cursor
    ag_down = StubCodeAgentBackend(
        "antigravity",
        healthy=False,
        unhealthy_reason="sdk_not_installed",
    )
    cur_fb = StubCodeAgentBackend("cursor", healthy=True)
    adapter_failover = CodeAgentAdapter(
        backends={"antigravity": ag_down, "cursor": cur_fb},
        primary_backend="antigravity",
        fallback_backend="cursor",
    )
    h_failover = await adapter_failover.healthcheck()
    assert h_failover.status == "degraded"
    assert h_failover.is_available is True
    assert h_failover.details.get("active_backend") == "cursor"

    registry_fb = AdapterRegistry(TEAMS_YAML)
    registry_fb.register_instance("code_agent", adapter_failover)
    runtime_fb = JobRuntime(registry_fb, event_bus=EventBus())

    handle_fb = await runtime_fb.start(
        JobSpec(
            team="code_repo",
            intent="edit",
            prompt="Corrige bug no parser",
            workspace_id="jarvis-3.0",
        )
    )
    res_fb = await runtime_fb.wait(handle_fb.job_id, timeout=1.0)
    assert res_fb.state == JobState.DONE
    assert res_fb.metrics["backend_used"] == "cursor"
    assert res_fb.metrics["fallback_triggered"] is True
    assert res_fb.metrics["read_only"] is False
    assert res_fb.metrics["workspace_lock"] == "exclusive"
    assert len(ag_down.calls) == 0
    assert len(cur_fb.calls) == 1


@pytest.mark.asyncio
async def test_colab_slot_reserved_contract_direct_and_via_runtime() -> None:
    colab = ColabSlotAdapter()
    assert colab.job_type == "remote_notebook"

    health = await colab.healthcheck()
    assert health.status == "unavailable"
    assert health.reason == "slot_reserved_p0"
    assert health.is_available is False

    # Direct adapter call
    direct_events: list[tuple[str, dict]] = []
    handle = await colab.start(
        JobSpec(team="remote_compute", intent="run_notebook", prompt="Treina modelo"),
        lambda etype, payload: direct_events.append((etype, payload)),
    )
    assert handle.state == JobState.FAILED
    assert handle.outcome is not None
    assert handle.outcome.status == "failed"
    assert handle.outcome.error_code == "SLOT_RESERVED"
    assert handle.outcome.voice_summary == SLOT_RESERVED_MESSAGE

    # Via AdapterRegistry (real teams.yaml) + JobRuntime
    registry = AdapterRegistry(TEAMS_YAML)
    registry.register_factory("colab", ColabSlotAdapter)
    runtime = JobRuntime(registry, event_bus=EventBus())

    rt_handle = await runtime.start(
        JobSpec(team="remote_compute", intent="run_notebook", prompt="Roda no Colab")
    )
    rt_res = await runtime.wait(rt_handle.job_id, timeout=1.0)
    assert rt_res.state == JobState.FAILED
    assert rt_res.outcome.status == "failed"
    assert rt_res.outcome.error_code == "SLOT_RESERVED"
    assert rt_res.outcome.voice_summary == SLOT_RESERVED_MESSAGE
    assert rt_res.metrics.get("job_type") == "remote_notebook"
