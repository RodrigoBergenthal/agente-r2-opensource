"""Acceptance tests for the R2 identity slice (voice, prompts, Drive rename, secrets, HUD titles)."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
import yaml

from jarvis3.config.prompts.loader import load_system_prompt
from jarvis3.google.config import load_google_config, secrets_paths
from jarvis3.google.drive import DriveClient
from jarvis3.voice.live_client import GoogleGenAiLiveSession, LiveClient


def test_r2_voice_charon_in_settings_and_live_client_defaults() -> None:
    settings_path = Path(__file__).resolve().parents[1] / "config" / "settings.yaml"
    data = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    assert data["live"]["voice_name"] == "Charon"

    live_sig = inspect.signature(LiveClient.__init__)
    assert live_sig.parameters["voice_name"].default == "Charon"

    session_sig = inspect.signature(GoogleGenAiLiveSession.__init__)
    assert session_sig.parameters["voice_name"].default == "Charon"

    session = GoogleGenAiLiveSession(api_key="dummy-key", model="dummy-model")
    assert session._voice_name == "Charon"


def test_r2_system_prompt_identity_mature_tone_and_invariants() -> None:
    prompt = load_system_prompt()

    assert "Você é o **R2**" in prompt
    assert "Você é o **Jarvis" not in prompt

    # Mature tone rule explicitly forbidding young slang
    lower = prompt.lower()
    assert "maduro" in lower
    for slang in ('"opa"', '"beleza"', '"massa"', '"show"'):
        assert slang in lower
    assert '**não** use "opa", "beleza", "massa", "show"' in lower

    # Preserved architecture & tool invariants
    assert "jarvis3/app.py" in prompt
    assert "jarvis2.0/" in prompt
    assert "web_research" in prompt
    assert "profile_memory" in prompt


class _RenameTrackingDriveFiles:
    """In-memory Drive files() mock supporting list, update, and create."""

    def __init__(self, service: "_RenameTrackingDriveService") -> None:
        self._service = service

    def list(self, **kwargs: Any) -> Any:
        service = self._service
        q = str(kwargs.get("q") or "")

        class _Exec:
            def execute(self) -> dict[str, Any]:
                matches = []
                for fid, body in service.store.items():
                    name = str(body.get("name") or "")
                    is_folder = body.get("mimeType") == "application/vnd.google-apps.folder"
                    if is_folder and f"name = '{name}'" in q:
                        parents = body.get("parents") or []
                        if "'root' in parents" in q and parents:
                            continue
                        matches.append({"id": fid, "name": name})
                return {"files": matches}

        return _Exec()

    def update(self, **kwargs: Any) -> Any:
        service = self._service
        file_id = str(kwargs.get("fileId") or "")
        body = dict(kwargs.get("body") or {})

        class _Exec:
            def execute(self) -> dict[str, Any]:
                service.update_calls.append({"fileId": file_id, "body": body})
                if file_id in service.store:
                    service.store[file_id].update(body)
                return {
                    "id": file_id,
                    "name": service.store.get(file_id, {}).get("name", ""),
                }

        return _Exec()

    def create(self, **kwargs: Any) -> Any:
        service = self._service
        body = dict(kwargs.get("body") or {})

        class _Exec:
            def execute(self) -> dict[str, Any]:
                service.create_calls.append(body)
                fid = f"created_{len(service.store) + 1}"
                service.store[fid] = body
                return {"id": fid, "name": body.get("name") or "unnamed"}

        return _Exec()


class _RenameTrackingDriveService:
    def __init__(self, initial_folders: dict[str, dict[str, Any]]) -> None:
        self.store: dict[str, dict[str, Any]] = {
            fid: dict(meta) for fid, meta in initial_folders.items()
        }
        self.update_calls: list[dict[str, Any]] = []
        self.create_calls: list[dict[str, Any]] = []

    def files(self) -> _RenameTrackingDriveFiles:
        return _RenameTrackingDriveFiles(self)


def test_drive_ensure_root_folder_renames_legacy_jarvis_30_in_place() -> None:
    service = _RenameTrackingDriveService(
        {
            "legacy_root_42": {
                "name": "Jarvis 3.0",
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [],
            }
        }
    )
    drive = DriveClient(service=service, cfg=load_google_config())

    root_id = drive.ensure_root_folder()

    assert root_id == "legacy_root_42"
    assert service.update_calls == [{"fileId": "legacy_root_42", "body": {"name": "R2"}}]
    assert service.create_calls == []
    assert len(service.store) == 1
    assert service.store["legacy_root_42"]["name"] == "R2"


def test_drive_ensure_root_folder_uses_existing_r2_directly() -> None:
    service = _RenameTrackingDriveService(
        {
            "r2_root_99": {
                "name": "R2",
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [],
            }
        }
    )
    drive = DriveClient(service=service, cfg=load_google_config())

    root_id = drive.ensure_root_folder()

    assert root_id == "r2_root_99"
    assert service.update_calls == []
    assert service.create_calls == []
    assert len(service.store) == 1
    assert service.store["r2_root_99"]["name"] == "R2"


def test_secrets_paths_preserves_localappdata_jarvis3_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    expected_dir = (tmp_path / "LocalAppData" / "Jarvis3" / "secrets").resolve()

    secrets_dir, client_path, token_path = secrets_paths(load_google_config())

    assert secrets_dir == expected_dir
    assert client_path == expected_dir / "oauth_client.json"
    assert token_path == expected_dir / "token.json"
