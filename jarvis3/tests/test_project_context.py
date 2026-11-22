"""Unit and integration tests for jarvis3.memory.projects (P0.4 LEVE)."""

from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from jarvis3.events import EventBus
from jarvis3.hud.bridge import HudRuntimeWiring, NullUiBridge
from jarvis3.hud.events import ProjectChanged
from jarvis3.ledger.store import SessionLedger
from jarvis3.memory import ProjectContextManager, ResolveResult
from jarvis3.orchestrator.outcome import UNTRUSTED_END_MARKER, unwrap_untrusted


def test_show_without_active_project_returns_no_active_error(tmp_path: Path) -> None:
    mgr = ProjectContextManager(
        tmp_path / "projects.json",
        search_roots=[tmp_path],
        allowed_roots=[tmp_path],
    )

    out = mgr.show()
    assert out.status == "failed"
    assert out.error_code == "NO_ACTIVE_PROJECT"
    assert mgr.get_active() is None

    res = mgr.resolve("")
    assert isinstance(res, ResolveResult)
    assert res.path is None
    assert res.error


def test_set_show_list_persistence_and_reload(tmp_path: Path) -> None:
    roots = tmp_path / "workspace"
    proj_a = roots / "alpha_app"
    proj_b = roots / "beta_service"
    proj_a.mkdir(parents=True)
    proj_b.mkdir(parents=True)
    store_path = tmp_path / "state" / "projects.json"

    mgr = ProjectContextManager(
        store_path,
        search_roots=[roots],
        allowed_roots=[tmp_path],
    )

    set_out = mgr.set_project(str(proj_a), alias="meu_alpha")
    assert set_out.status == "done"
    assert set_out.meta["active"] == str(proj_a.resolve())
    assert set_out.meta["name"] == "meu_alpha"

    show_out = mgr.show()
    assert show_out.status == "done"
    assert show_out.meta["active"] == str(proj_a.resolve())

    list_out = mgr.list_projects()
    assert list_out.status == "done"
    assert list_out.untrusted_payload.startswith("<<<UNTRUSTED source=projects>>>\n")
    assert list_out.untrusted_payload.endswith(UNTRUSTED_END_MARKER)
    inner = unwrap_untrusted(list_out.untrusted_payload)
    assert str(proj_a.resolve()) in inner
    assert str(proj_b.resolve()) in inner

    # Reload in a brand new manager instance and verify persisted active + alias.
    reloaded = ProjectContextManager(
        store_path,
        search_roots=[roots],
        allowed_roots=[tmp_path],
    )
    assert reloaded.get_active() == proj_a.resolve()

    by_alias = reloaded.resolve("meu alpha")
    assert by_alias.path == proj_a.resolve()
    assert by_alias.source == "alias"

    for phrase in ("", "este projeto", "projeto atual", "this project", "current project"):
        cur = reloaded.resolve(phrase)
        assert cur.path == proj_a.resolve()
        assert cur.source == "active"


def test_no_silent_active_fallback_for_unknown_project(tmp_path: Path) -> None:
    roots = tmp_path / "projects"
    proj_a = roots / "projeto_a"
    proj_a.mkdir(parents=True)
    store_path = tmp_path / "projects.json"

    mgr = ProjectContextManager(
        store_path,
        search_roots=[roots],
        allowed_roots=[tmp_path],
    )

    ok = mgr.set_project("projeto_a")
    assert ok.status == "done"
    assert mgr.get_active() == proj_a.resolve()

    # Must NEVER silently fall back to projeto_a for an explicit unknown name.
    res = mgr.resolve("projeto_inexistente")
    assert res.path is None
    assert res.candidates == ()
    assert res.error

    set_missing = mgr.set_project("projeto_inexistente")
    assert set_missing.status == "failed"
    assert set_missing.error_code == "PROJECT_NOT_FOUND"

    # Active project remains A untouched.
    assert mgr.get_active() == proj_a.resolve()


def test_disambiguation_returns_ask_when_multiple_folders_match(tmp_path: Path) -> None:
    roots = tmp_path / "code"
    p1 = roots / "api_gateway"
    p2 = roots / "api_billing"
    p1.mkdir(parents=True)
    p2.mkdir(parents=True)

    mgr = ProjectContextManager(
        tmp_path / "projects.json",
        search_roots=[roots],
        allowed_roots=[tmp_path],
    )

    res = mgr.resolve("api")
    assert res.path is None
    assert res.error == "multiple projects match"
    assert set(res.candidates) == {p1.resolve(), p2.resolve()}

    out = mgr.set_project("api")
    assert out.status == "ask"
    assert out.untrusted_payload.startswith("<<<UNTRUSTED source=projects>>>\n")
    assert set(out.meta["candidates"]) == {str(p1.resolve()), str(p2.resolve())}
    assert mgr.get_active() is None


def test_allowed_roots_rejects_paths_outside_boundary(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    forbidden = tmp_path / "forbidden"
    inside_proj = allowed / "safe_proj"
    outside_proj = forbidden / "secret_proj"
    inside_proj.mkdir(parents=True)
    outside_proj.mkdir(parents=True)

    mgr = ProjectContextManager(
        tmp_path / "projects.json",
        search_roots=[allowed],
        allowed_roots=[allowed],
    )

    bad_res = mgr.resolve(str(outside_proj))
    assert bad_res.path is None
    assert "outside allowed roots" in bad_res.error

    bad_out = mgr.set_project(str(outside_proj))
    assert bad_out.status == "failed"
    assert bad_out.error_code == "PROJECT_NOT_FOUND"
    assert mgr.get_active() is None

    good_out = mgr.set_project(str(inside_proj))
    assert good_out.status == "done"
    assert mgr.get_active() == inside_proj.resolve()


def test_concurrent_reads_and_writes_keep_store_valid_json(tmp_path: Path) -> None:
    roots = tmp_path / "concurrent"
    projects = []
    for idx in range(6):
        p = roots / f"proj_{idx}"
        p.mkdir(parents=True)
        projects.append(p)

    store_path = tmp_path / "projects.json"
    mgr = ProjectContextManager(
        store_path,
        search_roots=[roots],
        allowed_roots=[tmp_path],
    )

    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def writer(worker_id: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            for step in range(25):
                target = projects[(worker_id + step) % len(projects)]
                out = mgr.set_project(str(target), alias=f"w{worker_id}_{step % 3}")
                assert out.status == "done"
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    def reader() -> None:
        try:
            barrier.wait(timeout=5.0)
            for _ in range(40):
                active = mgr.get_active()
                if active is not None:
                    assert active in {p.resolve() for p in projects}
                _ = mgr.list_projects()
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [
        *[threading.Thread(target=writer, args=(i,)) for i in range(4)],
        *[threading.Thread(target=reader) for _ in range(4)],
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)
        assert not t.is_alive()

    assert not errors, f"Concurrency errors: {errors!r}"
    parsed = json.loads(store_path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    assert Path(parsed["active"]).resolve() in {p.resolve() for p in projects}
    assert isinstance(parsed["aliases"], dict)


def test_end_to_end_event_bus_hud_wiring_and_session_ledger(tmp_path: Path) -> None:
    roots = tmp_path / "repos"
    target = roots / "jarvis_next"
    target.mkdir(parents=True)

    bus = EventBus()
    bridge = NullUiBridge()
    ledger = SessionLedger(tmp_path / "session_ledger.jsonl")
    wiring = HudRuntimeWiring(bridge=bridge, event_bus=bus, ledger=ledger)

    try:
        mgr = ProjectContextManager(
            tmp_path / "projects.json",
            search_roots=[roots],
            allowed_roots=[tmp_path],
            event_bus=bus,
            ledger=ledger,
        )

        out = mgr.set_project("jarvis_next", alias="jarvis3")
        assert out.status == "done"

        project_events = [ev for ev in bridge.events if isinstance(ev, ProjectChanged)]
        assert len(project_events) == 1
        assert project_events[0] == ProjectChanged(
            name="jarvis3",
            path=str(target.resolve()),
            locked_by_job_id="",
        )

        projected = ledger.project_state()
        assert projected.active_project == str(target.resolve())
    finally:
        wiring.close()
