"""Offline unit & loopback integration tests for Jarvis 3.0 P1.3 HTTP teams and DocsBot."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.http_team import (
    DocsBotAdapter,
    HttpTeamAdapter,
    HttpTeamClient,
)
from jarvis3.events import EventBus
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime


def _make_fake_team_transport(
    *,
    role: str = "hermes_squad",
    polls_before_done: int = 2,
    never_finish: bool = False,
    captured_calls: list[dict[str, Any]] | None = None,
):
    state_by_ref: dict[str, dict[str, Any]] = {}
    calls = captured_calls if captured_calls is not None else []

    def transport(
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        headers: dict[str, str],
        timeout_s: float,
    ) -> tuple[int, dict[str, Any]]:
        calls.append(
            {
                "method": method,
                "path": path,
                "payload": payload,
                "headers": dict(headers),
                "timeout_s": timeout_s,
            }
        )
        if method == "GET" and path == "/health":
            return 200, {"status": "healthy", "team": role, "active_jobs": len(state_by_ref)}

        if method == "POST" and path == "/v1/jobs":
            job_id = str((payload or {}).get("job_id") or "job_1")
            ref = f"ext_{role}_{job_id}"
            state_by_ref[ref] = {
                "polls": 0,
                "cancelled": False,
                "prompt": str((payload or {}).get("prompt") or ""),
            }
            return 202, {"external_ref": ref, "state": "running"}

        if method == "POST" and path.startswith("/v1/jobs/") and path.endswith("/cancel"):
            ref = path[len("/v1/jobs/") : -len("/cancel")]
            entry = state_by_ref.get(ref)
            if entry is not None:
                entry["cancelled"] = True
            return 200, {"external_ref": ref, "accepted": True, "message": "cancelado"}

        if method == "GET" and path.startswith("/v1/jobs/") and path.endswith("/result"):
            ref = path[len("/v1/jobs/") : -len("/result")]
            entry = state_by_ref.get(ref, {})
            if entry.get("cancelled"):
                return 200, {
                    "external_ref": ref,
                    "state": "cancelled",
                    "voice_summary": "Job cancelado.",
                    "payload": "",
                    "artifacts": [],
                    "error_code": "JOB_CANCELLED",
                }
            return 200, {
                "external_ref": ref,
                "state": "done",
                "voice_summary": f"Protótipo concluído por {role}.",
                "payload": f"Saída detalhada de {role}: {entry.get('prompt', '')}",
                "artifacts": [
                    {
                        "kind": "plan",
                        "label": f"Plano {role}",
                        "uri": f"team://{role}/{ref}/plan.md",
                        "metadata": {"role": role},
                    }
                ],
                "error_code": "",
            }

        if method == "GET" and path.startswith("/v1/jobs/"):
            ref = path[len("/v1/jobs/") :]
            entry = state_by_ref.get(ref, {"polls": 0, "cancelled": False})
            if entry.get("cancelled"):
                return 200, {
                    "external_ref": ref,
                    "state": "cancelled",
                    "phase": "cancelled",
                    "message": "Cancelado pelo usuário",
                    "progress_pct": 100.0,
                }
            entry["polls"] += 1
            if not never_finish and entry["polls"] >= polls_before_done:
                return 200, {
                    "external_ref": ref,
                    "state": "done",
                    "phase": "finalizing",
                    "message": "Finalizando artefatos",
                    "progress_pct": 95.0,
                }
            pct = min(80.0, 25.0 * entry["polls"])
            return 200, {
                "external_ref": ref,
                "state": "running",
                "phase": f"step_{entry['polls']}",
                "message": f"Executando etapa {entry['polls']}",
                "progress_pct": pct,
            }

        return 404, {"error": f"Unknown route {method} {path}"}

    return transport


@pytest.mark.asyncio
async def test_http_team_start_fast_progress_done_untrusted_and_bearer_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HERMES_API_TOKEN", "test-hermes-bearer-value")
    calls: list[dict[str, Any]] = []
    transport = _make_fake_team_transport(
        role="hermes_squad",
        polls_before_done=2,
        captured_calls=calls,
    )

    client = HttpTeamClient(
        "http://127.0.0.1:8780",
        auth_cfg={"type": "bearer", "token_env": "HERMES_API_TOKEN"},
        transport=transport,
    )
    adapter = HttpTeamAdapter(
        name="hermes_squad",
        client=client,
        poll_interval_s=0.02,
    )

    health = await adapter.healthcheck()
    assert health.is_healthy is True
    assert calls[-1]["headers"].get("Authorization") == "Bearer test-hermes-bearer-value"

    events: list[tuple[str, dict[str, Any]]] = []
    spec = JobSpec(
        team="build_app",
        intent="prototype",
        prompt="Criar protótipo de dashboard",
    )

    t0 = time.monotonic()
    handle = await adapter.start(spec, lambda ev, payload: events.append((ev, payload)))
    elapsed_ms = (time.monotonic() - t0) * 1000.0

    assert elapsed_ms < 200.0
    assert handle.adapter_name == "hermes_squad"
    assert handle.state == JobState.RUNNING

    result = await adapter.result(handle)
    assert result.state == JobState.DONE
    assert result.outcome.status == "done"
    assert "hermes_squad" in result.outcome.voice_summary
    assert "<<<UNTRUSTED source=hermes_squad>>>" in result.outcome.untrusted_payload
    assert "<<<END_UNTRUSTED>>>" in result.outcome.untrusted_payload
    assert len(result.artifacts) == 1
    assert result.artifacts[0].kind == "plan"

    progress_events = [payload for ev, payload in events if ev == "job_progress"]
    assert len(progress_events) >= 2

    start_calls = [c for c in calls if c["method"] == "POST" and c["path"] == "/v1/jobs"]
    assert len(start_calls) == 1
    assert start_calls[0]["headers"].get("Authorization") == "Bearer test-hermes-bearer-value"


@pytest.mark.asyncio
async def test_http_team_api_key_header_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENBOT_API_KEY", "test-openbot-key-value")
    calls: list[dict[str, Any]] = []
    transport = _make_fake_team_transport(role="openbot_builder", captured_calls=calls)

    client = HttpTeamClient(
        "http://127.0.0.1:8781",
        auth_cfg={
            "type": "api_key_header",
            "header_name": "X-OpenBot-Key",
            "token_env": "OPENBOT_API_KEY",
        },
        transport=transport,
    )
    resp = await client.health()
    assert resp["status"] == "healthy"
    assert calls[-1]["headers"].get("X-OpenBot-Key") == "test-openbot-key-value"


@pytest.mark.asyncio
async def test_http_team_cancel_mid_job_via_job_runtime() -> None:
    calls: list[dict[str, Any]] = []
    transport = _make_fake_team_transport(
        role="hermes_squad",
        never_finish=True,
        captured_calls=calls,
    )
    adapter = HttpTeamAdapter(
        name="hermes_squad",
        base_url="http://127.0.0.1:8780",
        poll_interval_s=0.02,
        transport=transport,
    )

    registry = AdapterRegistry()
    registry.register_instance("hermes_squad", adapter)
    registry.register_team("build_app", primary="hermes_squad")

    bus = EventBus()
    runtime = JobRuntime(registry, event_bus=bus)

    spec = JobSpec(team="build_app", intent="build", prompt="Construir app longo")
    handle = await runtime.start(spec)

    # Wait until remote job has started and polled at least once
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if any(c["method"] == "GET" and c["path"].startswith("/v1/jobs/") for c in calls):
            break
        await asyncio.sleep(0.01)

    acks = await runtime.cancel(handle.job_id, reason="user_voice")
    assert len(acks) == 1
    assert acks[0].accepted is True
    assert acks[0].reason == "user_voice"

    final = await runtime.wait(handle.job_id, timeout=2.0)
    assert final.state == JobState.CANCELLED
    assert any(c["method"] == "POST" and c["path"].endswith("/cancel") for c in calls)


@pytest.mark.asyncio
async def test_failover_hermes_unavailable_to_openbot_healthy() -> None:
    def offline_transport(
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        headers: dict[str, str],
        timeout_s: float,
    ) -> tuple[int, dict[str, Any]]:
        raise ConnectionRefusedError("hermes offline")

    hermes = HttpTeamAdapter(
        name="hermes_squad",
        base_url="http://127.0.0.1:8780",
        transport=offline_transport,
    )
    openbot = HttpTeamAdapter(
        name="openbot_builder",
        base_url="http://127.0.0.1:8781",
        poll_interval_s=0.02,
        transport=_make_fake_team_transport(role="openbot_builder", polls_before_done=1),
    )

    hermes_health = await hermes.healthcheck()
    assert hermes_health.status == "unavailable"
    assert hermes_health.reason == "endpoint_unreachable"
    assert hermes_health.is_available is False

    registry = AdapterRegistry()
    registry.register_instance("hermes_squad", hermes)
    registry.register_instance("openbot_builder", openbot)
    registry.register_team(
        "build_app",
        primary="hermes_squad",
        secondary="openbot_builder",
    )

    runtime = JobRuntime(registry)
    handle = await runtime.start(
        JobSpec(team="build_app", intent="build", prompt="Criar app com failover")
    )
    assert handle.adapter_name == "openbot_builder"

    result = await runtime.wait(handle.job_id, timeout=2.0)
    assert result.state == JobState.DONE
    assert "openbot_builder" in result.outcome.voice_summary
    assert "<<<UNTRUSTED source=openbot_builder>>>" in result.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_docs_bot_local_fallback_inline_text_and_md_file(tmp_path: Path) -> None:
    def offline_transport(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        raise ConnectionRefusedError("docs_bot http offline")

    client = HttpTeamClient("http://127.0.0.1:8782", transport=offline_transport)
    adapter = DocsBotAdapter.from_config(http_client=client)

    health = await adapter.healthcheck()
    assert health.status == "degraded"
    assert health.reason == "local_fallback_ready"
    assert health.is_available is True

    # 1. Inline text summarize
    events: list[tuple[str, dict[str, Any]]] = []
    spec_text = JobSpec(
        team="read_docs",
        intent="summarize",
        prompt="# Arquitetura\nO Jarvis 3.0 usa adapters assíncronos e contratos tipados.",
    )
    handle_text = await adapter.start(
        spec_text, lambda ev, payload: events.append((ev, payload))
    )
    res_text = await adapter.result(handle_text)

    assert res_text.state == JobState.DONE
    assert res_text.outcome.status == "done"
    assert "Arquitetura" in res_text.outcome.voice_summary
    assert "<<<UNTRUSTED source=docs_bot>>>" in res_text.outcome.untrusted_payload
    assert len(res_text.artifacts) == 1
    assert res_text.artifacts[0].kind == "doc_summary"

    # 2. Safe .md file in tmp_path
    md_file = tmp_path / "spec.md"
    md_file.write_text(
        "# Especificação P1.3\n\nEste documento descreve as equipes HTTP do Jarvis 3.0.\n",
        encoding="utf-8",
    )
    spec_file = JobSpec(
        team="read_docs",
        intent="read",
        prompt="Ler especificação",
        metadata={"path": str(md_file)},
    )
    handle_file = await adapter.start(spec_file, lambda ev, payload: None)
    res_file = await adapter.result(handle_file)

    assert res_file.state == JobState.DONE
    assert "Especificação P1.3" in res_file.outcome.voice_summary
    assert "equipes HTTP" in res_file.outcome.untrusted_payload
    assert res_file.artifacts[0].kind == "doc_summary"


@pytest.mark.asyncio
async def test_docs_bot_blocks_env_and_key_files(tmp_path: Path) -> None:
    def offline_transport(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        raise ConnectionRefusedError("offline")

    adapter = DocsBotAdapter.from_config(
        http_client=HttpTeamClient("http://127.0.0.1:8782", transport=offline_transport)
    )

    env_file = tmp_path / ".env"
    env_file.write_text("DUMMY_KEY=should_never_be_read\n", encoding="utf-8")

    spec_env = JobSpec(
        team="read_docs",
        intent="read",
        prompt="Ler env",
        metadata={"path": str(env_file)},
    )
    handle_env = await adapter.start(spec_env, lambda ev, payload: None)
    res_env = await adapter.result(handle_env)

    assert res_env.state == JobState.FAILED
    assert res_env.outcome.error_code == "FORBIDDEN_PATH"
    assert "should_never_be_read" not in res_env.outcome.voice_summary
    assert "should_never_be_read" not in res_env.outcome.untrusted_payload

    key_file = tmp_path / "service.key"
    key_file.write_text("PRIVATE-MATERIAL-DUMMY\n", encoding="utf-8")
    spec_key = JobSpec(
        team="read_docs",
        intent="read",
        prompt="Ler key",
        metadata={"path": str(key_file)},
    )
    handle_key = await adapter.start(spec_key, lambda ev, payload: None)
    res_key = await adapter.result(handle_key)

    assert res_key.state == JobState.FAILED
    assert res_key.outcome.error_code == "FORBIDDEN_PATH"


@pytest.mark.asyncio
async def test_docs_bot_delegates_to_http_when_healthy() -> None:
    calls: list[dict[str, Any]] = []
    client = HttpTeamClient(
        "http://127.0.0.1:8782",
        transport=_make_fake_team_transport(
            role="docs_bot",
            polls_before_done=1,
            captured_calls=calls,
        ),
    )
    adapter = DocsBotAdapter.from_config(http_client=client, poll_interval_s=0.02)

    health = await adapter.healthcheck()
    assert health.status == "healthy"
    assert health.reason == "http_ready"

    handle = await adapter.start(
        JobSpec(team="read_docs", intent="summarize", prompt="Resumir via HTTP"),
        lambda ev, payload: None,
    )
    result = await adapter.result(handle)
    assert result.state == JobState.DONE
    assert any(c["method"] == "POST" and c["path"] == "/v1/jobs" for c in calls)


@pytest.mark.asyncio
async def test_http_team_loopback_integration_with_team_mock_server() -> None:
    from jarvis3.containers.team_mock import TeamMockServer

    with TeamMockServer(
        role="hermes_squad",
        host="127.0.0.1",
        port=0,
        job_duration_s=0.08,
    ) as srv:
        adapter = HttpTeamAdapter(
            name="hermes_squad",
            base_url=srv.base_url,
            poll_interval_s=0.02,
        )
        health = await adapter.healthcheck()
        assert health.is_healthy is True

        registry = AdapterRegistry()
        registry.register_instance("hermes_squad", adapter)
        registry.register_team("build_app", primary="hermes_squad")
        runtime = JobRuntime(registry)

        t0 = time.monotonic()
        handle = await runtime.start(
            JobSpec(team="build_app", intent="prototype", prompt="Criar protótipo CLI")
        )
        assert (time.monotonic() - t0) * 1000.0 < 200.0

        res = await runtime.wait(handle.job_id, timeout=5.0)
        assert res.state == JobState.DONE
        assert res.outcome.status == "done"
        assert "<<<UNTRUSTED source=hermes_squad>>>" in res.outcome.untrusted_payload

    # Cancel mid-job against live loopback TeamMockServer
    with TeamMockServer(
        role="openbot_builder",
        host="127.0.0.1",
        port=0,
        job_duration_s=2.0,
    ) as slow_srv:
        slow_adapter = HttpTeamAdapter(
            name="openbot_builder",
            base_url=slow_srv.base_url,
            poll_interval_s=0.02,
        )
        registry = AdapterRegistry()
        registry.register_instance("openbot_builder", slow_adapter)
        registry.register_team("build_app", primary="openbot_builder")
        runtime = JobRuntime(registry)

        handle = await runtime.start(
            JobSpec(team="build_app", intent="build", prompt="Build longo cancelável")
        )
        await asyncio.sleep(0.08)
        acks = await runtime.cancel(handle.job_id, reason="user_voice")
        assert len(acks) == 1
        assert acks[0].accepted is True

        res = await runtime.wait(handle.job_id, timeout=3.0)
        assert res.state == JobState.CANCELLED


@pytest.mark.asyncio
async def test_docs_bot_local_cancellation() -> None:
    def offline_transport(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        raise ConnectionRefusedError("offline")

    adapter = DocsBotAdapter.from_config(
        http_client=HttpTeamClient("http://127.0.0.1:8782", transport=offline_transport)
    )
    handle = await adapter.start(
        JobSpec(team="read_docs", intent="summarize", prompt="Texto para cancelar"),
        lambda ev, payload: None,
    )
    ack = await adapter.cancel(handle, reason="user_voice")
    assert ack.accepted is True
    res = await adapter.result(handle)
    assert res.state == JobState.CANCELLED
