"""Offline headless bootstrap and lifecycle tests for jarvis3.app (P0.6)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from typing import Any

import pytest

from jarvis3.adapters.mock_adapter import MockAdapter
from jarvis3.app import JarvisApp, load_dotenv_file, main
from jarvis3.hud.bridge import NullUiBridge
from jarvis3.hud.events import ProjectChanged, RequestShutdown
from jarvis3.voice import (
    FakeLiveSession,
    LiveFrame,
    MockAudioIO,
    ToolCallRequest,
)


# ---------------------------------------------------------------------------
# 1. load_dotenv_file tests
# ---------------------------------------------------------------------------


def test_load_dotenv_file_parses_quotes_comments_and_respects_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# Top-level comment",
                "",
                "J3_PLAIN=hello_world",
                "J3_DOUBLE=\"quoted value # not a comment\"",
                "J3_SINGLE='single_quoted'",
                "export J3_EXPORTED=from_export # trailing inline comment",
                "J3_EXISTING=from_file",
                "MALFORMED_LINE_WITHOUT_EQUALS",
            ]
        ),
        encoding="utf-8",
    )

    monkeypatch.delenv("J3_PLAIN", raising=False)
    monkeypatch.delenv("J3_DOUBLE", raising=False)
    monkeypatch.delenv("J3_SINGLE", raising=False)
    monkeypatch.delenv("J3_EXPORTED", raising=False)
    monkeypatch.setenv("J3_EXISTING", "keep_me")

    loaded = load_dotenv_file(env_file, override=False)

    assert loaded["J3_PLAIN"] == "hello_world"
    assert loaded["J3_DOUBLE"] == "quoted value # not a comment"
    assert loaded["J3_SINGLE"] == "single_quoted"
    assert loaded["J3_EXPORTED"] == "from_export"
    assert "J3_EXISTING" not in loaded
    assert Path(env_file).is_file()

    # Verify os.environ state
    import os

    assert os.environ["J3_PLAIN"] == "hello_world"
    assert os.environ["J3_DOUBLE"] == "quoted value # not a comment"
    assert os.environ["J3_SINGLE"] == "single_quoted"
    assert os.environ["J3_EXPORTED"] == "from_export"
    assert os.environ["J3_EXISTING"] == "keep_me"

    # With override=True, existing var IS updated
    loaded_override = load_dotenv_file(env_file, override=True)
    assert loaded_override["J3_EXISTING"] == "from_file"
    assert os.environ["J3_EXISTING"] == "from_file"


def test_load_dotenv_file_never_reads_env_example(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    example = tmp_path / ".env.example"
    example.write_text("J3_SHOULD_NEVER_LOAD=forbidden\n", encoding="utf-8")
    monkeypatch.delenv("J3_SHOULD_NEVER_LOAD", raising=False)

    with pytest.raises(ValueError, match="\\.env\\.example"):
        load_dotenv_file(example)

    # Missing .env in the same directory returns empty dict without falling back
    missing_env = tmp_path / ".env"
    assert load_dotenv_file(missing_env) == {}

    import os

    assert "J3_SHOULD_NEVER_LOAD" not in os.environ


# ---------------------------------------------------------------------------
# 2. JarvisApp headless bootstrap, registry, tool_calls, and clean shutdown
# ---------------------------------------------------------------------------


def _make_fake_session_factory(session: FakeLiveSession):
    async def _factory(resumption_handle: str | None = None) -> FakeLiveSession:
        return session

    return _factory


def test_jarvis_app_reseeds_nested_jarvis3_package_as_workspace_root(
    tmp_path: Path,
) -> None:
    """Stale projects.json pointing at jarvis3/ package must be corrected on boot."""
    import json

    root = tmp_path / "Jarvis 3.0"
    nested = root / "jarvis3"
    nested.mkdir(parents=True)
    (nested / "config").mkdir()
    # Minimal config so AppConfig still loads from package defaults when missing.
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    store = data_dir / "projects.json"
    store.write_text(
        json.dumps({"active": str(nested.resolve()), "aliases": {}}),
        encoding="utf-8",
    )

    bridge = NullUiBridge()
    app = JarvisApp(
        root_dir=root,
        data_dir=data_dir,
        bridge=bridge,
        audio_io=MockAudioIO(),
        session_factory=_make_fake_session_factory(FakeLiveSession()),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
    )
    active = app.project_manager.get_active()
    assert active is not None
    assert active.resolve() == root.resolve()
    assert any(
        isinstance(ev, ProjectChanged)
        and Path(ev.path).resolve() == root.resolve()
        and ev.name == root.name
        for ev in bridge.events
    )


@pytest.mark.asyncio
async def test_jarvis_app_bootstrap_registers_all_p0_adapters_and_attaches_loop(
    tmp_path: Path,
) -> None:
    session = FakeLiveSession()
    audio = MockAudioIO()
    bridge = NullUiBridge()

    app = JarvisApp(
        data_dir=tmp_path / "data",
        bridge=bridge,
        audio_io=audio,
        session_factory=_make_fake_session_factory(session),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
    )

    slots = app.registry.list_slots()
    by_name = {slot["name"]: slot for slot in slots}

    # Verify required real adapter factories are registered
    assert "code_repo" in by_name
    assert by_name["code_repo"]["registered"] is True
    assert "code_agent" in by_name["code_repo"]["candidates"]

    assert "web_research" in by_name
    assert by_name["web_research"]["registered"] is True

    assert "agent_desktop" in by_name
    assert by_name["agent_desktop"]["registered"] is True

    assert "drive_sync" in by_name
    assert by_name["drive_sync"]["registered"] is True

    assert "calendar_sync" in by_name
    assert by_name["calendar_sync"]["registered"] is True
    assert app.registry.is_instantiated("calendar_sync") is False

    assert "browser_control" in by_name
    assert by_name["browser_control"]["registered"] is True
    assert "playwright" not in sys.modules

    assert "build_app" in by_name
    assert by_name["build_app"]["registered"] is True
    assert "hermes_squad" in by_name["build_app"]["candidates"]
    assert "openbot_builder" in by_name["build_app"]["candidates"]
    assert app.registry.is_instantiated("hermes_squad") is False
    assert app.registry.is_instantiated("openbot_builder") is False

    assert "read_docs" in by_name
    assert by_name["read_docs"]["registered"] is True
    assert "docs_bot" in by_name["read_docs"]["candidates"]
    assert app.registry.is_instantiated("docs_bot") is False

    assert "remote_compute" in by_name
    assert by_name["remote_compute"]["registered"] is True
    assert "colab" in by_name["remote_compute"]["candidates"]

    # Prompts and tool declarations are loaded
    assert app.system_prompt
    assert len(app.tool_declarations) >= 6

    # First boot seeds an active project so code_agent does not fail with
    # "no active project" before the user sets one manually.
    assert app.project_manager.get_active() is not None
    # HUD badge is synced even though seed ran before wiring subscribed.
    assert any(isinstance(ev, ProjectChanged) for ev in bridge.events)
    # agent-desktop state root is process-owned under data_dir.
    assert app.agent_desktop_home.is_dir()
    assert app.agent_desktop_home == (tmp_path / "data" / "agent_desktop_home").resolve()
    desktop_adapter = app.registry._get_or_create("agent_desktop", {})
    assert desktop_adapter is not None
    assert desktop_adapter.state_home == app.agent_desktop_home

    desktop_tool = next(d for d in app.tool_declarations if d["name"] == "agent_desktop")
    assert "command" in desktop_tool["parameters"]["properties"]
    assert "command" in desktop_tool["parameters"]["required"]

    await app.start()
    try:
        running_loop = asyncio.get_running_loop()
        assert app.event_bus._loop is running_loop
        assert app.hotkey_manager._loop is running_loop
        assert app.wiring._loop is running_loop
        assert app.live_client.connected is True
    finally:
        await app.shutdown()

    # Idempotent shutdown & loop detached
    await app.shutdown()
    assert app.event_bus._loop is None


@pytest.mark.asyncio
async def test_jarvis_app_clean_boot_without_oauth_client_json_calendar_degraded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boot without oauth_client.json/token.json must succeed cleanly with calendar_sync degraded."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty_localappdata"))

    session = FakeLiveSession()
    audio = MockAudioIO()
    bridge = NullUiBridge()

    app = JarvisApp(
        data_dir=tmp_path / "data",
        bridge=bridge,
        audio_io=audio,
        session_factory=_make_fake_session_factory(session),
        enable_hotkeys=False,
        enable_mic_loop=False,
        env={"GEMINI_API_KEY": ""},
    )

    slots = {slot["name"]: slot for slot in app.registry.list_slots()}
    assert "calendar_sync" in slots
    assert slots["calendar_sync"]["registered"] is True
    assert not app.google_oauth.client_secrets_path.exists()

    cal_adapter = app.registry._get_or_create("calendar_sync", {})
    assert cal_adapter is not None
    health = await cal_adapter.healthcheck()
    assert health.status == "degraded"

    await app.start()
    try:
        assert app.live_client.connected is True
    finally:
        await app.shutdown()


@pytest.mark.asyncio
async def test_jarvis_app_headless_tool_calls_job_and_request_shutdown(
    tmp_path: Path,
) -> None:
    # Create a workspace folder inside tmp_path for project_context
    project_dir = tmp_path / "demo_repo"
    project_dir.mkdir()

    session = FakeLiveSession()
    audio = MockAudioIO()
    bridge = NullUiBridge()

    app = JarvisApp(
        root_dir=tmp_path,
        data_dir=tmp_path / "data",
        bridge=bridge,
        audio_io=audio,
        session_factory=_make_fake_session_factory(session),
        enable_hotkeys=False,
        enable_mic_loop=True,
        env={"GEMINI_API_KEY": ""},
    )

    # Register a fast deterministic offline adapter for the job dispatch check
    mock_adapter = MockAdapter(
        name="mock_worker",
        duration_s=0.05,
        voice_summary="Tarefa offline concluída.",
    )
    app.registry.register_instance("mock_worker", mock_adapter)
    app.registry.register_team("mock", primary="mock_worker")

    await app.start()
    try:
        # 1. Push a project_context tool_call via FakeLiveSession
        session.push_frame(
            LiveFrame(
                tool_calls=[
                    ToolCallRequest(
                        call_id="tc-proj-1",
                        name="project_context",
                        args={"action": "set", "name": str(project_dir)},
                    )
                ]
            )
        )

        # Wait for project_context tool response
        for _ in range(100):
            if any(r["call_id"] == "tc-proj-1" for r in session.sent_tool_responses):
                break
            await asyncio.sleep(0.01)

        proj_responses = [
            r for r in session.sent_tool_responses if r["call_id"] == "tc-proj-1"
        ]
        assert len(proj_responses) == 1
        assert proj_responses[0]["response"]["status"] == "done"
        assert any(isinstance(ev, ProjectChanged) for ev in bridge.events)

        # 2. Push a background job tool_call via FakeLiveSession
        session.push_frame(
            LiveFrame(
                tool_calls=[
                    ToolCallRequest(
                        call_id="tc-job-1",
                        name="mock",
                        args={"intent": "ask", "prompt": "verificar status"},
                    )
                ]
            )
        )

        # Wait for non-blocking tool_response ("started")
        for _ in range(100):
            if any(r["call_id"] == "tc-job-1" for r in session.sent_tool_responses):
                break
            await asyncio.sleep(0.01)

        job_responses = [
            r for r in session.sent_tool_responses if r["call_id"] == "tc-job-1"
        ]
        assert len(job_responses) == 1
        assert job_responses[0]["response"]["status"] == "started"

        # Wait for job completion and telemetry recording
        for _ in range(100):
            if app.metrics.summary()["job_count"] >= 1:
                break
            await asyncio.sleep(0.02)

        assert app.metrics.summary()["job_count"] >= 1

        # 3. Trigger RequestShutdown via NullUiBridge
        bridge.dispatch_command(RequestShutdown())
        await asyncio.wait_for(app.wait_for_shutdown(), timeout=2.0)
        assert app.shutdown_requested is True
    finally:
        await app.shutdown()

    # Verify zero orphaned jarvis3 background tasks remain on the current loop
    current_task = asyncio.current_task()
    leftover = [
        t
        for t in asyncio.all_tasks()
        if t is not current_task
        and not t.done()
        and (t.get_name() or "").startswith("jarvis3:")
    ]
    assert leftover == []


def test_main_headless_cli_dispatches_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: dict[str, Any] = {}

    async def _fake_run_headless(args: Any) -> int:
        called["headless"] = args.headless
        called["no_mic"] = args.no_mic
        return 0

    monkeypatch.setattr("jarvis3.app._run_headless", _fake_run_headless)

    rc = main(["--headless", "--no-mic"])
    assert rc == 0
    assert called == {"headless": True, "no_mic": True}
