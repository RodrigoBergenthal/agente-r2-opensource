"""P1.1 — Google OAuth paths, Drive sanitize, DriveSyncAdapter (offline)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from jarvis3.adapters.drive_sync import DriveSyncAdapter
from jarvis3.google.config import load_google_config, secrets_paths
from jarvis3.google.drive import DriveClient
from jarvis3.google.oauth import GoogleOAuthStore
from jarvis3.google.sanitize import sanitize_text_for_drive
from jarvis3.jobs.contracts import JobSpec, JobState
from jarvis3.jobs.registry import AdapterRegistry
from jarvis3.jobs.runtime import JobRuntime


def test_google_yaml_loads_drive_file_scope_only() -> None:
    cfg = load_google_config()
    scopes = (cfg.get("oauth") or {}).get("scopes") or []
    assert scopes == ["https://www.googleapis.com/auth/drive.file"]
    assert (cfg.get("drive") or {}).get("root_folder_name") == "Jarvis 3.0"


def test_secrets_paths_default_outside_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData"))
    secrets_dir, client, token = secrets_paths({"oauth": {"secrets_dir": ""}})
    assert secrets_dir == (tmp_path / "AppData" / "Jarvis3" / "secrets").resolve()
    assert client.name == "oauth_client.json"
    assert token.name == "token.json"
    # Must not live under the workspace tree by default.
    assert "Desktop" not in str(secrets_dir) or "Jarvis3" in str(secrets_dir)


def test_sanitize_blocks_env_and_api_keys() -> None:
    assert sanitize_text_for_drive("ok", filename=".env").ok is False
    assert sanitize_text_for_drive("GEMINI_API_KEY=abc", filename="note.md").ok is False
    assert sanitize_text_for_drive("resumo limpo", filename="resumo.md").ok is True


class _FakeFiles:
    def __init__(self, store: dict[str, Any]) -> None:
        self._store = store

    def list(self, **kwargs: Any) -> Any:
        class _Exec:
            def __init__(self, store: dict[str, Any], kwargs: dict[str, Any]) -> None:
                self._store = store
                self._kwargs = kwargs

            def execute(self) -> dict[str, Any]:
                q = str(self._kwargs.get("q") or "")
                if "application/vnd.google-apps.folder" in q and "Jarvis 3.0" in q:
                    return {"files": [{"id": "root1", "name": "Jarvis 3.0"}]}
                if "artifacts" in q:
                    return {"files": [{"id": "folder_art", "name": "artifacts"}]}
                return {"files": []}

        return _Exec(self._store, kwargs)

    def create(self, **kwargs: Any) -> Any:
        class _Exec:
            def __init__(self, store: dict[str, Any], kwargs: dict[str, Any]) -> None:
                self._store = store
                self._kwargs = kwargs

            def execute(self) -> dict[str, Any]:
                body = self._kwargs.get("body") or {}
                fid = f"file_{len(self._store) + 1}"
                self._store[fid] = body
                return {
                    "id": fid,
                    "name": body.get("name") or "x.md",
                    "webViewLink": f"https://drive.google.com/file/d/{fid}",
                }

        return _Exec(self._store, kwargs)


class _FakeService:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}

    def files(self) -> _FakeFiles:
        return _FakeFiles(self.store)


@pytest.mark.asyncio
async def test_drive_sync_blocks_secret_upload() -> None:
    service = _FakeService()
    drive = DriveClient(service=service)
    adapter = DriveSyncAdapter(
        drive_factory=lambda: drive,
        cfg=load_google_config(),
    )

    handle = await adapter.start(
        JobSpec(
            team="drive_sync",
            intent="save_text",
            prompt="GEMINI_API_KEY=leak",
            metadata={"command": "save_text", "filename": "bad.md", "text": "GEMINI_API_KEY=leak"},
        ),
        emit=lambda *_a, **_k: None,
    )
    result = await adapter.result(handle)
    assert result.state == JobState.FAILED
    assert result.outcome.error_code == "DRIVE_SECRET_BLOCKED"
    assert service.store == {}


@pytest.mark.asyncio
async def test_drive_sync_uploads_clean_text_via_runtime() -> None:
    service = _FakeService()
    drive = DriveClient(service=service)
    adapter = DriveSyncAdapter(
        drive_factory=lambda: drive,
        cfg=load_google_config(),
    )
    registry = AdapterRegistry(
        {"core_adapters": {"drive_sync": {"enabled": True}}, "teams": {}}
    )
    registry.register_instance("drive_sync", adapter)
    runtime = JobRuntime(registry)

    handle = await runtime.start(
        JobSpec(
            team="drive_sync",
            intent="save_text",
            prompt="Resumo limpo da pesquisa Apple.",
            metadata={
                "command": "save_text",
                "filename": "apple.md",
                "text": "Resumo limpo da pesquisa Apple.",
                "subfolder": "research",
            },
        )
    )
    result = await runtime.wait(handle.job_id)
    assert result.state == JobState.DONE
    assert "Drive" in result.outcome.voice_summary
    assert "<<<UNTRUSTED" in (result.outcome.untrusted_payload or "")
    assert any(v.get("name") == "apple.md" for v in service.store.values())


def test_sanitize_blocks_all_secret_categories() -> None:
    assert sanitize_text_for_drive("ok", filename=".env.production").ok is False
    assert sanitize_text_for_drive("ok", filename="oauth_client.json").ok is False
    assert sanitize_text_for_drive("ok", filename="token.json").ok is False
    assert sanitize_text_for_drive("ok", filename="server.pem").ok is False
    fake_gkey = "AI" + "za" + "SyDummyExample1234567890"
    assert sanitize_text_for_drive(f"key={fake_gkey}", filename="a.md").ok is False
    fake_sk = "sk" + "-proj-abc123"
    assert sanitize_text_for_drive(f"token={fake_sk}", filename="a.md").ok is False
    assert sanitize_text_for_drive("-----begin private key-----", filename="a.md").ok is False
    assert sanitize_text_for_drive("Refresh_Token: xyz", filename="a.md").ok is False
    jwt_like = ".".join(["ey" + "J" + "a" * 16, "b" * 16, "c" * 16])
    assert sanitize_text_for_drive(jwt_like, filename="a.md").ok is False
    assert sanitize_text_for_drive("Nota normal de projeto em pt-BR.", filename="nota.md").ok is True


@pytest.mark.asyncio
async def test_drive_sync_healthcheck_and_status_without_oauth_client_json(
    tmp_path: Path,
) -> None:
    cfg = {
        "oauth": {"enabled": True, "secrets_dir": str(tmp_path / "empty_secrets")},
        "drive": {"enabled": True, "root_folder_name": "Jarvis3"},
    }
    store = GoogleOAuthStore(cfg=cfg)
    adapter = DriveSyncAdapter(oauth_store=store, cfg=cfg)

    health = await adapter.healthcheck()
    assert health.status == "degraded"
    assert health.is_available is True
    assert health.reason == "missing_oauth_client_json"

    registry = AdapterRegistry(
        {"core_adapters": {"drive_sync": {"enabled": True}}, "teams": {}}
    )
    registry.register_instance("drive_sync", adapter)
    runtime = JobRuntime(registry)

    # Status succeeds without oauth_client.json (no crash).
    h_status = await runtime.start(
        JobSpec(
            team="drive_sync",
            intent="status",
            prompt="",
            metadata={"command": "status"},
        )
    )
    r_status = await runtime.wait(h_status.job_id, timeout=3.0)
    assert r_status.state == JobState.DONE
    assert r_status.outcome.meta["configured"] is False
    assert r_status.outcome.meta["reason"] == "missing_oauth_client_json"

    # Secret upload is blocked BEFORE touching OAuth credentials.
    h_secret = await runtime.start(
        JobSpec(
            team="drive_sync",
            intent="save_text",
            prompt="secret",
            metadata={"command": "save_text", "filename": ".env", "text": "clean"},
        )
    )
    r_secret = await runtime.wait(h_secret.job_id, timeout=3.0)
    assert r_secret.state == JobState.FAILED
    assert r_secret.outcome.error_code == "DRIVE_SECRET_BLOCKED"


@pytest.mark.asyncio
async def test_drive_sync_cancel_via_job_runtime() -> None:
    import asyncio
    import time

    class _SlowDrive(DriveClient):
        def upload_text(self, *, filename: str, text: str, subfolder: str = "artifacts"):
            time.sleep(2.0)
            return super().upload_text(filename=filename, text=text, subfolder=subfolder)

    service = _FakeService()
    adapter = DriveSyncAdapter(
        drive_factory=lambda: _SlowDrive(service=service),
        cfg=load_google_config(),
    )
    registry = AdapterRegistry(
        {"core_adapters": {"drive_sync": {"enabled": True}}, "teams": {}}
    )
    registry.register_instance("drive_sync", adapter)
    runtime = JobRuntime(registry, default_cancel_grace_s=0.3)

    handle = await runtime.start(
        JobSpec(
            team="drive_sync",
            intent="save_text",
            prompt="Texto lento",
            metadata={"command": "save_text", "filename": "lento.md", "text": "Texto lento"},
        )
    )
    await asyncio.sleep(0.05)
    acks = await runtime.cancel(handle.job_id, reason="user_voice")
    res = await runtime.wait(handle.job_id, timeout=3.0)

    assert len(acks) == 1 and acks[0].accepted is True
    assert res.state == JobState.CANCELLED


@pytest.mark.asyncio
async def test_router_forwards_filename_and_subfolder_to_drive_sync() -> None:
    from jarvis3.events import EventBus
    from jarvis3.orchestrator.narrator import Narrator
    from jarvis3.orchestrator.router import OrchestratorRouter

    service = _FakeService()
    drive = DriveClient(service=service)
    adapter = DriveSyncAdapter(drive_factory=lambda: drive, cfg=load_google_config())

    registry = AdapterRegistry(
        {"core_adapters": {"drive_sync": {"enabled": True}}, "teams": {}}
    )
    registry.register_instance("drive_sync", adapter)
    bus = EventBus()
    runtime = JobRuntime(registry, event_bus=bus)
    narrator = Narrator(event_bus=bus, job_runtime=runtime)
    router = OrchestratorRouter(job_runtime=runtime, narrator=narrator)

    outcome = await router.dispatch_tool_call(
        "drive_sync",
        {
            "command": "save_text",
            "text": "Plano da semana limpo.",
            "filename": "plano_semana.md",
            "subfolder": "plans",
        },
    )
    assert outcome.status == "started"
    job_id = str(outcome.meta["job_id"])
    result = await runtime.wait(job_id, timeout=3.0)
    narrator.close()

    assert result.state == JobState.DONE
    assert result.outcome.meta["filename"] == "plano_semana.md"
    assert result.outcome.meta["subfolder"] == "plans"
    assert "Drive → Jarvis 3.0 / plans / plano_semana.md" in result.outcome.voice_summary
    assert any(v.get("name") == "plano_semana.md" for v in service.store.values())


class _EmptyDriveFiles:
    """In-memory Drive mock starting completely empty (creates root + subfolders)."""

    def __init__(self, store: dict[str, dict[str, Any]]) -> None:
        self._store = store

    def list(self, **kwargs: Any) -> Any:
        store = self._store
        q = str(kwargs.get("q") or "")

        class _Exec:
            def execute(self) -> dict[str, Any]:
                matches = []
                for fid, body in store.items():
                    name = str(body.get("name") or "")
                    is_folder = body.get("mimeType") == "application/vnd.google-apps.folder"
                    if is_folder and f"name = '{name}'" in q:
                        parents = body.get("parents") or []
                        if "'root' in parents" in q and parents:
                            continue
                        matches.append({"id": fid, "name": name})
                return {"files": matches}

        return _Exec()

    def create(self, **kwargs: Any) -> Any:
        store = self._store
        body = dict(kwargs.get("body") or {})

        class _Exec:
            def execute(self) -> dict[str, Any]:
                fid = f"id_{len(store) + 1}"
                store[fid] = body
                return {
                    "id": fid,
                    "name": body.get("name") or "unnamed",
                    "webViewLink": f"https://drive.google.com/file/d/{fid}",
                }

        return _Exec()


class _EmptyDriveService:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}

    def files(self) -> _EmptyDriveFiles:
        return _EmptyDriveFiles(self.store)


@pytest.mark.asyncio
async def test_drive_sync_ensure_folders_creates_full_dedicated_tree() -> None:
    service = _EmptyDriveService()
    drive = DriveClient(service=service, cfg=load_google_config())
    adapter = DriveSyncAdapter(drive_factory=lambda: drive, cfg=load_google_config())

    registry = AdapterRegistry(
        {"core_adapters": {"drive_sync": {"enabled": True}}, "teams": {}}
    )
    registry.register_instance("drive_sync", adapter)
    runtime = JobRuntime(registry)

    handle = await runtime.start(
        JobSpec(
            team="drive_sync",
            intent="ensure_folders",
            prompt="",
            metadata={"command": "ensure_folders"},
        )
    )
    res = await runtime.wait(handle.job_id, timeout=3.0)
    assert res.state == JobState.DONE
    assert "Jarvis 3.0" in res.outcome.voice_summary
    assert res.outcome.meta["root_name"] == "Jarvis 3.0"
    root_id = res.outcome.meta["root_id"]
    subs = res.outcome.meta["subfolders"]
    assert set(subs.keys()) == {"memory", "research", "plans", "artifacts"}

    # All 4 subfolders must be parented directly under Jarvis 3.0.
    for key, info in subs.items():
        created = service.store[info["id"]]
        assert created["name"] == key
        assert created["parents"] == [root_id]


@pytest.mark.asyncio
async def test_first_upload_creates_full_tree_and_clamps_unknown_subfolder() -> None:
    service = _EmptyDriveService()
    drive = DriveClient(service=service, cfg=load_google_config())
    adapter = DriveSyncAdapter(drive_factory=lambda: drive, cfg=load_google_config())

    registry = AdapterRegistry(
        {"core_adapters": {"drive_sync": {"enabled": True}}, "teams": {}}
    )
    registry.register_instance("drive_sync", adapter)
    runtime = JobRuntime(registry)

    handle = await runtime.start(
        JobSpec(
            team="drive_sync",
            intent="save_text",
            prompt="Resumo limpo do dia.",
            metadata={
                "command": "save_text",
                "filename": "resumo.md",
                "text": "Resumo limpo do dia.",
                "subfolder": "../fora_da_arvore",
            },
        )
    )
    res = await runtime.wait(handle.job_id, timeout=3.0)
    assert res.state == JobState.DONE
    assert res.outcome.meta["root_folder_name"] == "Jarvis 3.0"
    assert res.outcome.meta["subfolder"] == "artifacts"
    assert "Drive → Jarvis 3.0 / artifacts / resumo.md" in res.outcome.voice_summary

    # Tree created: 1 root + 4 subfolders + 1 uploaded file = 6 objects total.
    assert len(service.store) == 6
    folder_names = {
        v["name"]
        for v in service.store.values()
        if v.get("mimeType") == "application/vnd.google-apps.folder"
    }
    assert folder_names == {"Jarvis 3.0", "memory", "research", "plans", "artifacts"}

    # Uploaded file parent must be the artifacts folder id.
    artifacts_id = next(
        fid for fid, v in service.store.items() if v.get("name") == "artifacts"
    )
    uploaded = next(v for v in service.store.values() if v.get("name") == "resumo.md")
    assert uploaded["parents"] == [artifacts_id]
