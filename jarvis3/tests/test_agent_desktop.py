"""Offline test suite for AgentDesktopAdapter (P0.5.3)."""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.agent_desktop import (
    AGENT_DESKTOP_COMMANDS,
    AgentDesktopAdapter,
    ensure_agent_desktop_home,
    infer_desktop_command,
    is_destructive_action,
    resolve_agent_desktop_home,
    resolve_open_app_target,
    wants_selected_text,
)
from jarvis3.adapters.agent_desktop.adapter import (
    _COMBO_RE,
    _extract_type_text,
    _pick_editable_ref,
)
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime
from jarvis3.orchestrator.confirm_policy import ConfirmPolicy
from jarvis3.ptbr.injector import InMemoryClipboard, MockPasteDriver, PtBrTextInjector

PTBR_SENTENCE = "Atenção, a revisão técnica concluída está ótima, ação imediata!"
CONFIG_TEAMS_YAML = Path(__file__).resolve().parents[1] / "config" / "teams.yaml"


async def _run_adapter(
    adapter: AgentDesktopAdapter,
    command: str,
    metadata: dict[str, Any] | None = None,
    *,
    prompt: str = "",
    risk_level: int = 0,
):
    events: list[tuple[str, dict[str, Any]]] = []
    meta = {"command": command, **(metadata or {})}
    spec = JobSpec(
        team="agent_desktop",
        intent=command,
        prompt=prompt,
        risk_level=risk_level,
        metadata=meta,
    )
    handle = await adapter.start(spec, lambda et, pl: events.append((et, pl)))
    result = await adapter.result(handle)
    return spec, handle, result, events


@pytest.mark.asyncio
async def test_healthcheck_injected_vs_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    injected = AgentDesktopAdapter(cli_runner=lambda args, timeout, headed: {"ok": True})
    h_ok = await injected.healthcheck()
    assert h_ok.status == "healthy"
    assert h_ok.is_healthy is True

    monkeypatch.setenv("APPDATA", "")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    missing = AgentDesktopAdapter(binary_path=Path("Z:/nonexistent/agent-desktop.exe"))
    h_bad = await missing.healthcheck()
    assert h_bad.status == "unavailable"
    assert h_bad.reason == "agent_desktop_not_installed"


@pytest.mark.asyncio
async def test_list_windows_includes_jarvis_annotates_cursor_and_wraps_untrusted() -> None:
    calls: list[tuple[list[str], float, bool]] = []

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append((args, timeout, headed))
        return {
            "ok": True,
            "data": [
                {"id": "w-100", "app_name": "python.exe", "title": "JARVIS HUD", "is_focused": False},
                {"id": "w-200", "app_name": "notepad.exe", "title": "Sem título - Bloco de Notas", "is_focused": True},
                {"id": "w-300", "app_name": "Cursor.exe", "title": "Jarvis 3.0 - Cursor", "is_focused": False},
                {"id": "w-400", "app_name": "electron.exe", "title": "Cursor Agents", "minimized": True},
            ],
        }

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    spec, _handle, res, _events = await _run_adapter(adapter, "list_windows")

    assert "desktop_ui" in spec.resource_locks
    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert calls[0][0] == ["list-windows"]
    payload = res.outcome.untrusted_payload
    assert payload.startswith("<<<UNTRUSTED source=desktop>>>")
    assert payload.endswith("<<<END_UNTRUSTED>>>")
    assert "w-100 python.exe open JARVIS HUD [own window — read-only]" in payload
    assert "w-200 notepad.exe focused Sem título - Bloco de Notas" in payload
    assert (
        "w-300 Cursor.exe open Jarvis 3.0 - Cursor [prefer code_agent for edits]"
        in payload
    )
    assert (
        "w-400 electron.exe minimized Cursor Agents [prefer code_agent for edits]"
        in payload
    )


@pytest.mark.asyncio
async def test_snapshot_wraps_untrusted_and_remembers_last_target() -> None:
    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        assert args[0] == "snapshot"
        return {
            "ok": True,
            "data": {
                "app": "notepad.exe",
                "snapshot_id": "snap_1",
                "ref_count": 2,
                "window": {"id": "w-200", "title": "Bloco de Notas"},
                "tree": {
                    "ref_id": "@s1:e1",
                    "role": "Edit",
                    "name": "Editor de Texto",
                    "available_actions": ["SetValue", "Click"],
                    "children": [
                        {
                            "ref_id": "@s1:e2",
                            "role": "Button",
                            "name": "Salvar",
                            "available_actions": ["Invoke"],
                        }
                    ],
                },
            },
        }

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    _, _, res, _ = await _run_adapter(adapter, "snapshot", {"window_id": "w-200"})

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.outcome.untrusted_payload.startswith("<<<UNTRUSTED source=desktop>>>")
    assert "app=notepad.exe" in res.outcome.untrusted_payload
    assert "title=Bloco de Notas" in res.outcome.untrusted_payload
    assert "@s1:e1 Edit Editor de Texto [SetValue,Click]" in res.outcome.untrusted_payload
    assert "@s1:e2 Button Salvar [Invoke]" in res.outcome.untrusted_payload
    assert adapter.get_last_target() == {"window_id": "w-200", "app": "notepad.exe"}
    assert res.artifacts and res.artifacts[0].kind == "desktop_snapshot"
    assert res.artifacts[0].label == "Snapshot desktop"


@pytest.mark.asyncio
async def test_find_one_match_done_and_two_matches_ask() -> None:
    mode = {"count": 1}

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        assert args[0] == "find"
        if mode["count"] == 1:
            return {
                "ok": True,
                "data": [{"ref_id": "@s1:e2", "role": "Button", "name": "Salvar"}],
            }
        return {
            "ok": True,
            "data": [
                {"ref_id": "@s1:e2", "role": "Button", "name": "Salvar"},
                {"ref_id": "@s1:e9", "role": "MenuItem", "name": "Salvar como"},
            ],
        }

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)

    _, _, res1, _ = await _run_adapter(
        adapter, "find", {"window_id": "w-200", "text": "Salvar"}
    )
    assert res1.state == JobState.DONE
    assert res1.outcome.status == "done"
    assert "@s1:e2 Button Salvar" in res1.outcome.meta["match"]

    mode["count"] = 2
    _, _, res2, _ = await _run_adapter(
        adapter, "find", {"window_id": "w-200", "text": "Salvar"}
    )
    assert res2.state == JobState.DONE
    assert res2.outcome.status == "ask"
    assert res2.outcome.untrusted_payload.startswith("<<<UNTRUSTED source=desktop>>>")
    assert "@s1:e2 Button Salvar" in res2.outcome.untrusted_payload
    assert "@s1:e9 MenuItem Salvar como" in res2.outcome.untrusted_payload


@pytest.mark.asyncio
async def test_snapshot_allows_cursor_and_own_window_but_blocks_mutating() -> None:
    cli_called: list[list[str]] = []

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        cli_called.append(args)
        if args[0] == "snapshot" and "--window-id" in args and "w-999" in args:
            return {
                "ok": True,
                "data": {
                    "app": "python.exe",
                    "snapshot_id": "snap_own",
                    "ref_count": 1,
                    "window": {"id": "w-999", "title": "JARVIS 3.0 HUD"},
                    "tree": {
                        "ref_id": "@own:e1",
                        "role": "Pane",
                        "name": "HUD",
                        "available_actions": [],
                        "children": [],
                    },
                },
            }
        if args[0] == "snapshot" and "--window-id" in args and "w-888" in args:
            return {
                "ok": True,
                "data": {
                    "app": "electron.exe",
                    "snapshot_id": "snap_cur",
                    "ref_count": 1,
                    "window": {"id": "w-888", "title": "Cursor Agents"},
                    "tree": {
                        "ref_id": "@cur:e1",
                        "role": "Pane",
                        "name": "Editor",
                        "available_actions": [],
                        "children": [],
                    },
                },
            }
        if args[0] == "snapshot" and "--app" in args and "Cursor.exe" in args:
            return {
                "ok": True,
                "data": {
                    "app": "Cursor.exe",
                    "snapshot_id": "snap_app",
                    "ref_count": 0,
                    "window": {"id": "w-777", "title": "Jarvis 3.0 - Cursor"},
                    "tree": {},
                },
            }
        return {"ok": True, "data": {}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)

    # Own window snapshot is read-only ALLOWED
    _, _, r_own_snap, _ = await _run_adapter(adapter, "snapshot", {"window_id": "w-999"})
    assert r_own_snap.state == JobState.DONE
    assert r_own_snap.outcome.status == "done"
    assert "leitura ok" in r_own_snap.outcome.voice_summary.casefold()
    assert adapter.get_last_target()["window_id"] == "w-999"

    # Own window via click & set_value (blocked before CLI)
    cli_called.clear()
    _, _, r_own_click, _ = await _run_adapter(
        adapter, "click", {"app": "JARVIS", "ref": "@s1:e1"}
    )
    _, _, r_own_set, _ = await _run_adapter(
        adapter, "set_value", {"title": "JARVIS HUD", "ref": "@s1:e1", "text": "oi"}
    )
    assert r_own_click.outcome.error_code == "OWN_WINDOW_BLOCKED"
    assert r_own_set.outcome.error_code == "OWN_WINDOW_BLOCKED"
    assert cli_called == []

    # Cursor snapshot payload is ALLOWED (read screen)
    _, _, r_cur_snap, _ = await _run_adapter(adapter, "snapshot", {"window_id": "w-888"})
    assert r_cur_snap.state == JobState.DONE
    assert r_cur_snap.outcome.status == "done"
    assert r_cur_snap.outcome.meta.get("prefer_code_agent_for_edits") is True
    assert "code_agent" in r_cur_snap.outcome.voice_summary
    assert "@cur:e1" in (r_cur_snap.outcome.untrusted_payload or "")

    # Cursor via app=Cursor.exe: snapshot allowed; click/set_value blocked before CLI
    cli_called.clear()
    _, _, r_cur_app_snap, _ = await _run_adapter(
        adapter, "snapshot", {"app": "Cursor.exe"}
    )
    assert r_cur_app_snap.state == JobState.DONE
    assert r_cur_app_snap.outcome.status == "done"
    assert any(c[0] == "snapshot" for c in cli_called)

    cli_called.clear()
    for cmd, extra in [
        ("click", {"app": "Cursor.exe", "ref": "@s1:e1"}),
        ("set_value", {"app": "C:/Users/dev/Cursor.exe", "ref": "@s1:e1", "text": "abc"}),
    ]:
        _, _, res, _ = await _run_adapter(adapter, cmd, extra)
        assert res.state == JobState.FAILED
        assert res.outcome.error_code == "CURSOR_USE_CLI"
        assert "code_agent" in res.outcome.voice_summary
    assert cli_called == []


@pytest.mark.asyncio
async def test_snapshot_no_focused_window_falls_back_to_visible_window() -> None:
    calls: list[list[str]] = []

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append(list(args))
        if args[0] == "snapshot" and "--window-id" not in args and "--app" not in args:
            return {
                "ok": False,
                "error": {
                    "code": "NO_FOCUSED_WINDOW",
                    "message": "No focused window found",
                },
            }
        if args[0] == "list-windows":
            return {
                "ok": True,
                "data": [
                    {
                        "id": "w-50",
                        "app_name": "Cursor.exe",
                        "title": "Jarvis 3.0 - Cursor",
                        "is_focused": False,
                        "minimized": True,
                    },
                    {
                        "id": "w-51",
                        "app_name": "notepad.exe",
                        "title": "notas.txt",
                        "is_focused": False,
                        "minimized": False,
                    },
                ],
            }
        if args[0] == "snapshot" and "w-51" in args:
            return {
                "ok": True,
                "data": {
                    "app": "notepad.exe",
                    "snapshot_id": "snap_fb",
                    "ref_count": 1,
                    "window": {"id": "w-51", "title": "notas.txt"},
                    "tree": {
                        "ref_id": "@fb:e1",
                        "role": "Edit",
                        "name": "Editor",
                        "available_actions": ["SetValue"],
                        "children": [],
                    },
                },
            }
        return {"ok": False, "error": {"code": "UNEXPECTED", "message": str(args)}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    _, _, res, _ = await _run_adapter(adapter, "snapshot", {})

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.outcome.meta.get("fallback_target") is True
    assert res.outcome.meta.get("window_id") == "w-51"
    assert "@fb:e1" in (res.outcome.untrusted_payload or "")
    assert calls[0][0] == "snapshot"
    assert any(c[0] == "list-windows" for c in calls)
    assert any(c[0] == "snapshot" and "w-51" in c for c in calls)


@pytest.mark.asyncio
async def test_snapshot_no_focused_and_no_windows_returns_recoverable_error() -> None:
    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        if args[0] == "snapshot":
            return {
                "ok": False,
                "error": {
                    "code": "NO_FOCUSED_WINDOW",
                    "message": "No focused window found",
                },
            }
        if args[0] == "list-windows":
            return {"ok": True, "data": []}
        return {"ok": True, "data": {}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    _, _, res, _ = await _run_adapter(adapter, "snapshot", {})
    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "NO_FOCUSED_WINDOW"
    assert res.outcome.recoverable is True
    assert "list_windows" in res.outcome.voice_summary.lower()


def test_pick_editable_ref_prefers_document() -> None:
    tree = {
        "ref_id": "@s1:e0",
        "role": "Window",
        "children": [
            {
                "ref_id": "@s1:e1",
                "role": "Tab",
                "name": ".env.example.txt",
                "states": ["offscreen"],
            },
            {
                "ref_id": "@s1:e5",
                "role": "Document",
                "name": "Text Editor",
                "available_actions": ["SetFocus", "SetValue"],
                "states": ["focusable"],
            },
        ],
    }
    assert _pick_editable_ref(tree) == "@s1:e5"
    assert _extract_type_text(
        "Digita na janela ativa: Atenção, ação imediata!"
    ) == "Atenção, ação imediata!"


@pytest.mark.asyncio
async def test_set_value_without_ref_auto_picks_document() -> None:
    calls: list[list[str]] = []
    clipboard = InMemoryClipboard(initial="ORIGINAL_CLIP")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append(list(args))
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "notepad.exe",
                    "window": {"id": "w-200", "title": "Sem título - Bloco de Notas"},
                    "tree": {
                        "ref_id": "@s9:e0",
                        "role": "Window",
                        "children": [
                            {
                                "ref_id": "@s9:e8",
                                "role": "Document",
                                "name": "Editor",
                                "available_actions": ["SetFocus", "SetValue"],
                                "value": driver.buffer,
                            }
                        ],
                    },
                },
            }
        if args[0] == "set-value":
            return {
                "ok": False,
                "error": {"code": "SET_VALUE_UNSUPPORTED", "message": "RichEdit"},
            }
        if args[0] == "click":
            return {"ok": True, "data": {"disposition": {"delivery": "delivered_verified"}}}
        return {"ok": True, "data": {}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli, text_injector=injector)
    adapter.remember_target("", "notepad.exe")
    _, _, res, _ = await _run_adapter(
        adapter,
        "set_value",
        {"text": PTBR_SENTENCE},  # no ref on purpose
    )
    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert any(c[0] == "snapshot" for c in calls)
    assert any(c[0] == "set-value" and c[1] == "@s9:e8" for c in calls)
    assert driver.buffer == PTBR_SENTENCE
    assert clipboard.get_text() == "ORIGINAL_CLIP"


@pytest.mark.asyncio
async def test_set_value_direct_uia_delivered_verified() -> None:
    calls: list[list[str]] = []
    clipboard = InMemoryClipboard(initial="ORIGINAL_CLIP")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append(args)
        if args[0] == "set-value":
            return {
                "ok": True,
                "data": {"disposition": {"delivery": "delivered_verified"}},
            }
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "calc.exe",
                    "window": {"id": "w-10", "title": "Calculadora"},
                    "tree": {"ref_id": "@s1:e1", "role": "Edit", "name": "Visor"},
                },
            }
        return {"ok": True, "data": {}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli, text_injector=injector)
    _, _, res, _ = await _run_adapter(
        adapter,
        "set_value",
        {"window_id": "w-10", "ref": "@s1:e1", "text": "12345"},
    )

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.outcome.meta["delivery"] == "delivered_verified"
    assert driver.paste_count == 0
    assert clipboard.get_text() == "ORIGINAL_CLIP"
    assert calls[0][0] == "set-value"


@pytest.mark.asyncio
async def test_set_value_rich_field_fallback_uses_ptbr_injector_and_preserves_clipboard() -> None:
    calls: list[tuple[list[str], bool]] = []
    clipboard = InMemoryClipboard(initial="ORIGINAL_CLIP")
    driver = MockPasteDriver(clipboard)
    injector = PtBrTextInjector(clipboard, driver)

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append((args, headed))
        if args[0] == "set-value":
            # Notepad rich field refuses UIA SetValue
            return {
                "ok": False,
                "error": {"code": "SET_VALUE_UNSUPPORTED", "message": "RichEdit rejected SetValue"},
            }
        if args[0] == "click":
            return {"ok": True, "data": {"disposition": {"delivery": "delivered_verified"}}}
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "notepad.exe",
                    "window": {"id": "w-200", "title": "Bloco de Notas"},
                    "tree": {
                        "ref_id": "@s1:e5",
                        "role": "Document",
                        "name": "Editor",
                        "value": driver.buffer,
                    },
                },
            }
        return {"ok": True, "data": {}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli, text_injector=injector)
    _, _, res, _ = await _run_adapter(
        adapter,
        "set_value",
        {"window_id": "w-200", "ref": "@s1:e5", "text": PTBR_SENTENCE},
    )

    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert res.outcome.meta["fallback"] == "ptbr_text_injector"
    assert res.outcome.meta["verified"] is True
    assert res.outcome.meta["has_diacritics"] is True

    # Never called legacy `--headed type`
    assert all(cmd_args[0] != "type" for cmd_args, _ in calls)
    # Focused control via click before pasting
    assert any(cmd_args[0] == "click" and cmd_args[1] == "@s1:e5" for cmd_args, _ in calls)
    # Target buffer has exact pt-BR sentence with all accents and ç intact
    assert driver.buffer == PTBR_SENTENCE
    assert "ç" in driver.buffer
    assert "ã" in driver.buffer
    assert "í" in driver.buffer
    assert "ó" in driver.buffer
    # Prior clipboard restored
    assert clipboard.get_text() == "ORIGINAL_CLIP"


@pytest.mark.asyncio
async def test_set_value_rich_field_ascii_loss_fails_and_restores_clipboard() -> None:
    clipboard = InMemoryClipboard(initial="ORIGINAL_CLIP")
    driver = MockPasteDriver(clipboard, simulate_ascii_loss=True)
    injector = PtBrTextInjector(clipboard, driver)

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        if args[0] == "set-value":
            return {"ok": True, "data": {"disposition": {"delivery": "unverified"}, "post_state": {"value": ""}}}
        if args[0] == "click":
            return {"ok": True, "data": {}}
        return {"ok": True, "data": {"app": "notepad.exe", "window": {"id": "w-200"}, "tree": {}}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli, text_injector=injector)
    _, _, res, _ = await _run_adapter(
        adapter,
        "set_value",
        {"window_id": "w-200", "ref": "@s1:e5", "text": PTBR_SENTENCE},
    )

    assert res.state == JobState.FAILED
    assert res.outcome.error_code == "VERIFICATION_MISMATCH"
    assert res.outcome.meta["ascii_loss"] is True
    assert clipboard.get_text() == "ORIGINAL_CLIP"


@pytest.mark.asyncio
async def test_combo_regex_accepts_valid_and_rejects_injection() -> None:
    valid_combos = ["return", "ctrl+a", "page_up", "volume-up", "alt+f4"]
    invalid_combos = ["; rm -rf", "ctrl+a; whoami", "alt + f4", "", "return\nexit"]

    for combo in valid_combos:
        assert _COMBO_RE.match(combo), f"Expected valid combo: {combo!r}"
    for combo in invalid_combos:
        assert not _COMBO_RE.match(combo), f"Expected invalid combo: {combo!r}"

    adapter = AgentDesktopAdapter(
        cli_runner=lambda args, timeout, headed: {
            "ok": True,
            "data": {"disposition": {"delivery": "delivered_verified"}},
        }
    )

    for combo in ["return", "ctrl+a", "page_up", "volume-up"]:
        _, _, res, _ = await _run_adapter(
            adapter, "press", {"window_id": "w-200", "key": combo}
        )
        assert res.state == JobState.DONE
        assert res.outcome.status == "done"

    _, _, bad_res, _ = await _run_adapter(
        adapter, "press", {"window_id": "w-200", "key": "; rm -rf"}
    )
    assert bad_res.state == JobState.FAILED
    assert bad_res.outcome.error_code == "INVALID_COMBO"


@pytest.mark.asyncio
async def test_confirm_policy_selective_only_destructive_actions() -> None:
    cli_calls: list[list[str]] = []

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        cli_calls.append(args)
        if args[0] == "snapshot":
            return {"ok": True, "data": {"app": "notepad.exe", "window": {"id": "w-200"}, "tree": {}}}
        return {"ok": True, "data": {"disposition": {"delivery": "delivered_verified"}}}

    policy = ConfirmPolicy()
    adapter = AgentDesktopAdapter(cli_runner=fake_cli, confirm_policy=policy)

    # Pure helper assertions
    assert is_destructive_action("list_windows", {}) is False
    assert is_destructive_action("snapshot", {}) is False
    assert is_destructive_action("find", {"text": "Excluir"}) is False
    assert is_destructive_action("set_value", {"text": "olá"}) is False
    assert is_destructive_action("click", {"label": "Abrir arquivo"}) is False
    assert is_destructive_action("press", {"key": "return"}) is False
    assert is_destructive_action("press", {"key": "alt+f4"}) is True
    assert is_destructive_action("click", {"label": "Excluir arquivo"}) is True
    assert is_destructive_action("click", {"label": "Abrir"}, risk_level=1) is True

    # Non-destructive actions execute directly WITHOUT asking confirmation
    for cmd, extra in [
        ("click", {"window_id": "w-200", "ref": "@s1:e1", "label": "Abrir arquivo"}),
        ("set_value", {"window_id": "w-200", "ref": "@s1:e2", "text": "texto normal"}),
        ("press", {"window_id": "w-200", "key": "return"}),
    ]:
        _, _, res, _ = await _run_adapter(adapter, cmd, extra)
        assert res.outcome.status == "done"

    # Destructive press alt+f4 -> Outcome.ask, CLI NOT executed
    cli_calls.clear()
    _, _, ask_press, _ = await _run_adapter(
        adapter, "press", {"window_id": "w-200", "key": "alt+f4"}
    )
    assert ask_press.outcome.status == "ask"
    assert "request_id" in ask_press.outcome.meta
    assert cli_calls == []

    # After confirmed=True -> executes normally
    _, _, done_press, _ = await _run_adapter(
        adapter, "press", {"window_id": "w-200", "key": "alt+f4", "confirmed": True}
    )
    assert done_press.outcome.status == "done"
    assert any(c[0] == "press" and c[1] == "alt+f4" for c in cli_calls)

    # Destructive click "Excluir arquivo" -> Outcome.ask, CLI NOT executed
    cli_calls.clear()
    _, _, ask_click, _ = await _run_adapter(
        adapter,
        "click",
        {"window_id": "w-200", "ref": "@s1:e9", "label": "Excluir arquivo"},
    )
    assert ask_click.outcome.status == "ask"
    assert "request_id" in ask_click.outcome.meta
    assert cli_calls == []

    # After confirmed=True -> executes normally
    _, _, done_click, _ = await _run_adapter(
        adapter,
        "click",
        {
            "window_id": "w-200",
            "ref": "@s1:e9",
            "label": "Excluir arquivo",
            "confirmed": True,
        },
    )
    assert done_click.outcome.status == "done"
    assert any(c[0] == "click" and c[1] == "@s1:e9" for c in cli_calls)


@pytest.mark.asyncio
async def test_error_mapping_ambiguous_stale_and_policy_denied_retry() -> None:
    calls: list[tuple[list[str], bool]] = []

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append((args, headed))
        ref = args[1] if len(args) > 1 else ""
        if ref == "@s1:e1":
            return {"ok": False, "error": {"code": "AMBIGUOUS_TARGET", "message": "2 targets"}}
        if ref == "@s1:e2":
            return {"ok": False, "error": {"code": "STALE_REF", "message": "stale"}}
        if ref == "@s1:e3":
            return {"ok": False, "error": {"code": "SNAPSHOT_NOT_FOUND", "message": "gone"}}
        if ref == "@s1:e4" and not headed:
            return {"ok": False, "error": {"code": "POLICY_DENIED", "message": "need pointer"}}
        if args[0] == "snapshot":
            return {"ok": True, "data": {"app": "app.exe", "window": {"id": "w-1"}, "tree": {}}}
        return {"ok": True, "data": {"disposition": {"delivery": "delivered_verified"}}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)

    _, _, r_amb, _ = await _run_adapter(adapter, "click", {"window_id": "w-1", "ref": "@s1:e1"})
    assert r_amb.outcome.status == "ask"

    _, _, r_stale, _ = await _run_adapter(adapter, "click", {"window_id": "w-1", "ref": "@s1:e2"})
    assert r_stale.state == JobState.FAILED
    assert r_stale.outcome.error_code == "STALE_REF"

    _, _, r_gone, _ = await _run_adapter(adapter, "click", {"window_id": "w-1", "ref": "@s1:e3"})
    assert r_gone.state == JobState.FAILED
    assert r_gone.outcome.error_code == "SNAPSHOT_NOT_FOUND"

    calls.clear()
    _, _, r_retry, _ = await _run_adapter(adapter, "click", {"window_id": "w-1", "ref": "@s1:e4"})
    assert r_retry.outcome.status == "done"
    click_calls = [(a, h) for a, h in calls if a[0] == "click"]
    assert click_calls == [
        (["click", "@s1:e4", "--timeout-ms", "8000"], False),
        (["click", "@s1:e4", "--timeout-ms", "8000"], True),
    ]


@pytest.mark.asyncio
async def test_job_runtime_serializes_concurrent_agent_desktop_jobs_with_desktop_ui_lock() -> None:
    active = 0
    max_concurrent = 0

    async def slow_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        nonlocal active, max_concurrent
        active += 1
        max_concurrent = max(max_concurrent, active)
        try:
            await asyncio.sleep(0.06)
            return {
                "ok": True,
                "data": [
                    {"id": "w-10", "app_name": "notepad.exe", "title": "Notas", "is_focused": True}
                ],
            }
        finally:
            active -= 1

    adapter = AgentDesktopAdapter(cli_runner=slow_cli)
    registry = AdapterRegistry(CONFIG_TEAMS_YAML)
    registry.register_instance("agent_desktop", adapter)
    runtime = JobRuntime(registry)

    spec1 = JobSpec(
        team="agent_desktop",
        intent="list_windows",
        prompt="",
        metadata={"command": "list_windows"},
    )
    spec2 = JobSpec(
        team="agent_desktop",
        intent="list_windows",
        prompt="",
        metadata={"command": "list_windows"},
    )

    h1 = await runtime.start(spec1)
    await asyncio.sleep(0)
    h2 = await runtime.start(spec2)

    assert "desktop_ui" in spec1.resource_locks
    assert "desktop_ui" in spec2.resource_locks
    assert h2.state == JobState.QUEUED

    r1, r2 = await asyncio.gather(runtime.wait(h1.job_id), runtime.wait(h2.job_id))
    assert r1.state == JobState.DONE
    assert r2.state == JobState.DONE
    assert max_concurrent == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("snapshot", "snapshot"),
        ("consegue ver minha tela?", "snapshot"),
        ("tira um print da tela", "snapshot"),
        ("list_windows", "list_windows"),
        ("lista as janelas abertas", "list_windows"),
        ("digita Atenção na janela", "set_value"),
        ("Abre um bloco de notas para mim e cola esses testes", "open_app"),
        ("abrir notepad", "open_app"),
        ("clica no botão OK", "click"),
        ("o que eu selecionei", "read_selection"),
        ("ler a seleção", "read_selection"),
        ("ler clipboard", "clipboard_get"),
        ("algo aleatório sem verbo", ""),
    ],
)
def test_infer_desktop_command_from_natural_language(text: str, expected: str) -> None:
    assert infer_desktop_command(text) == expected


def test_wants_selected_text_detects_selection_asks() -> None:
    assert wants_selected_text("me fala a palavra que eu selecionei") is True
    assert wants_selected_text("tira um snapshot da tela") is False


def test_resolve_open_app_target_aliases() -> None:
    assert resolve_open_app_target("Bloco de Notas") == "notepad.exe"
    assert resolve_open_app_target("notepad") == "notepad.exe"
    assert resolve_open_app_target("abre a calculadora") == "calc.exe"
    # Injection-style string must not resolve as a bare alias.
    assert resolve_open_app_target("notepad.exe & whoami") == "notepad.exe"


@pytest.mark.asyncio
async def test_open_app_launches_notepad_without_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    launches: list[list[str]] = []

    monkeypatch.setattr(
        "jarvis3.adapters.agent_desktop.adapter.shutil.which",
        lambda name: r"C:\Windows\System32\notepad.exe" if name == "notepad.exe" else None,
    )
    monkeypatch.setattr(
        "jarvis3.adapters.agent_desktop.adapter._process_name_running",
        lambda _exe: True,
    )

    def fake_popen(args, **kwargs):
        assert kwargs.get("shell") is False
        launches.append(list(args))

        class _Proc:
            pid = 4242

        return _Proc()

    monkeypatch.setattr(
        "jarvis3.adapters.agent_desktop.adapter.subprocess.Popen",
        fake_popen,
    )

    adapter = AgentDesktopAdapter(cli_runner=lambda *_a, **_k: {"ok": True})
    _, _, res, _ = await _run_adapter(
        adapter,
        "open_app",
        {"app": "bloco de notas"},
    )
    assert res.state == JobState.DONE
    assert res.outcome.status == "done"
    assert "Abri" in res.outcome.voice_summary
    assert launches == [[r"C:\Windows\System32\notepad.exe"]]


@pytest.mark.asyncio
async def test_start_recovers_snapshot_from_instruction_when_command_missing() -> None:
    calls: list[list[str]] = []

    async def runner(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append(list(args))
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "notepad.exe",
                    "snapshot_id": "snap_1",
                    "window": {"id": "w-1", "title": "Untitled"},
                    "tree": {
                        "ref_id": "@s1:e1",
                        "role": "Edit",
                        "name": "Editor",
                        "available_actions": ["SetValue"],
                        "children": [],
                    },
                },
            }
        return {"ok": True, "windows": []}

    adapter = AgentDesktopAdapter(cli_runner=runner)
    # Live-style call: intent=run + free-text instruction, no command field.
    events: list[tuple[str, dict[str, Any]]] = []
    spec = JobSpec(
        team="agent_desktop",
        intent="run",
        prompt="consegue ver minha tela?",
        metadata={"instruction": "consegue ver minha tela?"},
    )
    handle = await adapter.start(spec, lambda et, pl: events.append((et, pl)))
    result = await adapter.result(handle)
    assert result.state == JobState.DONE
    assert result.metrics.get("command") == "snapshot"
    assert calls and calls[0][0] == "snapshot"
    # No window_id/app → foreground snapshot (empty scope).
    assert "--window-id" not in calls[0]
    assert "--app" not in calls[0]


def test_last_target_thread_safety_and_exported_commands() -> None:
    assert AGENT_DESKTOP_COMMANDS == frozenset(
        {
            "list_windows",
            "snapshot",
            "find",
            "clipboard_get",
            "read_selection",
            "open_app",
            "click",
            "set_value",
            "press",
            "check",
            "uncheck",
            "select",
        }
    )

    adapter = AgentDesktopAdapter(cli_runner=lambda args, timeout, headed: {"ok": True})

    def worker(idx: int) -> None:
        wid = f"w-{1000 + idx}"
        app = f"app_{idx}.exe"
        for _ in range(50):
            adapter.remember_target(wid, app)
            snap = adapter.get_last_target()
            assert snap["window_id"].startswith("w-")
            assert snap["app"].endswith(".exe")

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker, i) for i in range(8)]
        for fut in futures:
            fut.result()


def test_ensure_agent_desktop_home_creates_process_owned_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENT_DESKTOP_HOME", raising=False)
    target = tmp_path / "data" / "agent_desktop_home"
    resolved = ensure_agent_desktop_home(target)
    assert resolved == target.resolve()
    assert resolved.is_dir()
    assert Path(os.environ["AGENT_DESKTOP_HOME"]).resolve() == resolved

    # Relative env values must be ignored; explicit state_home wins.
    monkeypatch.setenv("AGENT_DESKTOP_HOME", "relative/not/allowed")
    assert resolve_agent_desktop_home() is None
    adapter_home = tmp_path / "adapter_home"
    adapter = AgentDesktopAdapter(
        cli_runner=lambda args, timeout, headed: {"ok": True},
        state_home=adapter_home,
    )
    assert adapter.state_home == adapter_home.resolve()
    assert adapter_home.is_dir()
    assert Path(os.environ["AGENT_DESKTOP_HOME"]).resolve() == adapter_home.resolve()


@pytest.mark.asyncio
async def test_default_cli_runner_injects_agent_desktop_home_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os as _os

    captured: dict[str, object] = {}

    class _FakeProc:
        def __init__(self) -> None:
            self.returncode = 0

        async def communicate(self):
            return (
                b'{"ok": true, "data": []}',
                b"",
            )

        def kill(self) -> None:
            return None

    async def fake_exec(*command, **kwargs):
        captured["command"] = list(command)
        captured["env"] = dict(kwargs.get("env") or {})
        return _FakeProc()

    monkeypatch.setattr(
        "jarvis3.adapters.agent_desktop.adapter._discover_binary",
        lambda _binary=None: str(tmp_path / "agent-desktop.exe"),
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    home = tmp_path / "owned_home"
    adapter = AgentDesktopAdapter(state_home=home)
    payload = await adapter._default_cli_runner(["list-windows"], timeout=5.0)
    assert payload.get("ok") is True
    env = captured["env"]
    assert isinstance(env, dict)
    assert Path(str(env["AGENT_DESKTOP_HOME"])).resolve() == home.resolve()
    # Process env also updated for child inheritance consistency.
    assert Path(_os.environ["AGENT_DESKTOP_HOME"]).resolve() == home.resolve()


@pytest.mark.asyncio
async def test_snapshot_job_runtime_publishes_content_ready_and_has_artifact(
    tmp_path: Path,
) -> None:
    """Snapshot success must open HUD Content Panel via content_ready + has_artifact."""
    from jarvis3.events import BaseEvent, EventBus
    from jarvis3.jobs.registry import AdapterRegistry
    from jarvis3.jobs.runtime import JobRuntime
    from jarvis3.ledger.store import SessionLedger
    from jarvis3.orchestrator.narrator import Narrator
    from jarvis3.orchestrator.outcome import unwrap_untrusted

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        assert args[0] == "snapshot"
        return {
            "ok": True,
            "data": {
                "app": "Cursor.exe",
                "snapshot_id": "snap_live",
                "ref_count": 2,
                "window": {"id": "w-888", "title": "Jarvis 3.0 - Cursor"},
                "tree": {
                    "ref_id": "@cur:e1",
                    "role": "Pane",
                    "name": "Editor",
                    "available_actions": [],
                    "children": [
                        {
                            "ref_id": "@cur:e2",
                            "role": "Text",
                            "name": "agent_desktop snapshot",
                            "available_actions": [],
                        }
                    ],
                },
            },
        }

    bus = EventBus()
    events: list[BaseEvent] = []
    bus.subscribe(None, lambda ev: events.append(ev))
    ledger = SessionLedger(tmp_path / "session.jsonl")
    registry = AdapterRegistry()
    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    registry.register_instance("agent_desktop", adapter)
    registry.register_team("agent_desktop", primary="agent_desktop")
    runtime = JobRuntime(registry, event_bus=bus, ledger=ledger)
    narrator = Narrator(event_bus=bus, job_runtime=runtime, ledger=ledger)

    handle = await runtime.start(
        JobSpec(
            team="agent_desktop",
            intent="snapshot",
            prompt="vê o que eu tô fazendo",
            metadata={"command": "snapshot"},
        )
    )
    res = await runtime.wait(handle.job_id, timeout=5.0)
    assert res is not None
    assert res.state == JobState.DONE
    assert res.artifacts and res.artifacts[0].kind == "desktop_snapshot"
    assert "agent_desktop snapshot" in (res.outcome.untrusted_payload or "")

    done_events = [e for e in events if e.event_type == "job_done"]
    assert done_events and done_events[0].payload["has_artifact"] is True

    content_events = [e for e in events if e.event_type == "content_ready"]
    assert len(content_events) == 1
    body = content_events[0].payload["markdown_body"]
    assert "app=Cursor.exe" in body
    assert "agent_desktop snapshot" in body
    assert "<<<UNTRUSTED" not in body

    sent: list[str] = []

    async def send_fn(msg: str) -> None:
        sent.append(msg)

    count = await narrator.flush_if_safe(
        send_fn, inflight_tool_calls=0, voice_state="LISTENING"
    )
    assert count == 1
    assert sent and "Snapshot da janela Cursor.exe concluído" in sent[0]
    assert "<<<UNTRUSTED source=desktop>>>" in sent[0]
    assert "agent_desktop snapshot" in sent[0]
    assert "não leia a árvore inteira" in sent[0]
    assert "nunca invente o texto selecionado" in sent[0]
    assert unwrap_untrusted(res.outcome.untrusted_payload)
    narrator.close()


@pytest.mark.asyncio
async def test_clipboard_get_reads_text_and_empty() -> None:
    mode = {"empty": False}

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        assert args[0] == "clipboard-get"
        if mode["empty"]:
            return {"ok": True, "data": {"text": ""}}
        return {"ok": True, "data": {"text": "palavra_selecionada"}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    _, _, res, _ = await _run_adapter(adapter, "clipboard_get")
    assert res.state == JobState.DONE
    assert res.outcome.meta["selected_text_available"] is True
    assert "palavra_selecionada" in (res.outcome.untrusted_payload or "")

    mode["empty"] = True
    _, _, empty, _ = await _run_adapter(adapter, "clipboard_get")
    assert empty.outcome.meta["selected_text_available"] is False
    assert "clipboard=(empty)" in (empty.outcome.untrusted_payload or "")
    assert "não invente" in empty.outcome.voice_summary.casefold()


@pytest.mark.asyncio
async def test_snapshot_selection_ask_appends_clipboard_or_unavailable() -> None:
    calls: list[list[str]] = []

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append(list(args))
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "Cursor.exe",
                    "snapshot_id": "snap_sel",
                    "ref_count": 1,
                    "window": {"id": "w-9", "title": "Jarvis"},
                    "tree": {
                        "ref_id": "@s9:e1",
                        "role": "Document",
                        "name": "Editor",
                        "available_actions": [],
                        "children": [],
                    },
                },
            }
        if args[0] == "clipboard-get":
            return {"ok": True, "data": {"text": "GOLDEN_WORD"}}
        return {"ok": False, "error": {"code": "UNKNOWN", "message": "nope"}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli)
    _, _, res, _ = await _run_adapter(
        adapter,
        "snapshot",
        {"instruction": "me fala a palavra que eu selecionei"},
        prompt="me fala a palavra selecionada",
    )
    assert res.state == JobState.DONE
    assert res.outcome.meta.get("selection_asked") is True
    assert res.outcome.meta.get("selected_text_available") is True
    assert "selected_or_clipboard='GOLDEN_WORD'" in (res.outcome.untrusted_payload or "")
    assert any(c[0] == "clipboard-get" for c in calls)

    # Empty clipboard → explicit unavailable (do not hallucinate).
    def empty_clip(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        if args[0] == "snapshot":
            return {
                "ok": True,
                "data": {
                    "app": "Cursor.exe",
                    "window": {"id": "w-9", "title": "Jarvis"},
                    "tree": {
                        "ref_id": "@s9:e1",
                        "role": "Document",
                        "name": "Editor",
                        "children": [],
                    },
                },
            }
        if args[0] == "clipboard-get":
            return {"ok": True, "data": {"text": ""}}
        return {"ok": False, "error": {"code": "UNKNOWN", "message": "nope"}}

    adapter2 = AgentDesktopAdapter(cli_runner=empty_clip)
    _, _, res2, _ = await _run_adapter(
        adapter2,
        "snapshot",
        {"instruction": "qual a palavra selecionada?"},
        prompt="qual a palavra selecionada?",
    )
    assert res2.outcome.meta.get("selected_text_available") is False
    assert "selected_text=(unavailable" in (res2.outcome.untrusted_payload or "")
    assert "não invente" in res2.outcome.voice_summary.casefold()


@pytest.mark.asyncio
async def test_read_selection_uses_existing_clipboard_without_copy() -> None:
    calls: list[list[str]] = []
    clipboard = InMemoryClipboard(initial="SELECAO_JA_COPIADA")

    def fake_cli(args: list[str], timeout: float, headed: bool) -> dict[str, Any]:
        calls.append(list(args))
        if args[0] == "clipboard-get":
            return {"ok": True, "data": {"text": clipboard.get_text() or ""}}
        if args[0] == "press":
            return {"ok": True, "data": {}}
        return {"ok": False, "error": {"code": "UNKNOWN", "message": "nope"}}

    adapter = AgentDesktopAdapter(cli_runner=fake_cli, clipboard=clipboard)
    _, _, res, _ = await _run_adapter(adapter, "read_selection")
    assert res.state == JobState.DONE
    assert res.outcome.meta.get("copied") is False
    assert "SELECAO_JA_COPIADA" in (res.outcome.untrusted_payload or "")
    assert not any(c[0] == "press" for c in calls)
