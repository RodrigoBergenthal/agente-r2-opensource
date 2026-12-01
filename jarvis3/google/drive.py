"""Google Drive helper scoped to drive.file (Jarvis-created files/folders only)."""

from __future__ import annotations

import io
import mimetypes
from dataclasses import dataclass
from typing import Any, Callable

from jarvis3.google.config import load_google_config
from jarvis3.google.sanitize import SanitizeResult, sanitize_text_for_drive

BuildService = Callable[[Any], Any]
_LEGACY_ROOT_FOLDER_NAMES: tuple[str, ...] = ("Jarvis 3.0",)


def _escape_drive_query_literal(value: str) -> str:
    """Escape backslashes and single quotes for Drive v3 ``q`` string literals."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


@dataclass
class DriveUploadResult:
    file_id: str
    name: str
    web_view_link: str = ""
    folder_id: str = ""


class DriveClient:
    """Thin Drive v3 wrapper. Inject ``service`` for offline tests."""

    def __init__(
        self,
        *,
        credentials: Any | None = None,
        service: Any | None = None,
        cfg: dict[str, Any] | None = None,
        build_service: BuildService | None = None,
    ) -> None:
        self._cfg = cfg or load_google_config()
        self._drive_cfg = self._cfg.get("drive") or {}
        self._credentials = credentials
        self._service = service
        self._build_service = build_service
        self._root_id: str | None = None
        self._subfolder_ids: dict[str, str] = {}
        self._child_folder_ids: dict[tuple[str, str], str] = {}
        self._tree_ensured: bool = False

    def _api(self) -> Any:
        if self._service is not None:
            return self._service
        if self._credentials is None:
            raise RuntimeError("DriveClient sem credentials/service.")
        if self._build_service is not None:
            self._service = self._build_service(self._credentials)
            return self._service
        from googleapiclient.discovery import build

        self._service = build(
            "drive", "v3", credentials=self._credentials, cache_discovery=False
        )
        return self._service

    @property
    def root_folder_name(self) -> str:
        return str(self._drive_cfg.get("root_folder_name") or "R2")

    def configured_subfolders(self) -> dict[str, str]:
        raw = self._drive_cfg.get("subfolders")
        if isinstance(raw, dict) and raw:
            return {str(k): str(v) for k, v in raw.items()}
        return {
            "memory": "memory",
            "research": "research",
            "plans": "plans",
            "artifacts": "artifacts",
        }

    def resolve_subfolder_key(self, key: str | None) -> str:
        """Clamp subfolder selection strictly to the configured Jarvis 3.0 tree."""
        subfolders = self.configured_subfolders()
        cleaned = str(key or "").strip().lower()
        if cleaned in subfolders:
            return cleaned
        return "artifacts" if "artifacts" in subfolders else next(iter(subfolders))

    def _deny_basenames(self) -> list[str]:
        return [str(x) for x in (self._drive_cfg.get("deny_basenames") or [])]

    def _deny_substrings(self) -> list[str]:
        return [str(x) for x in (self._drive_cfg.get("deny_substrings") or [])]

    def check_upload(self, filename: str, text: str) -> SanitizeResult:
        return sanitize_text_for_drive(
            text,
            filename=filename,
            deny_basenames=self._deny_basenames() or None,
            deny_substrings=self._deny_substrings() or None,
        )

    def ensure_root_folder(self) -> str:
        if self._root_id:
            return self._root_id
        api = self._api()
        files_api = api.files()
        name = self.root_folder_name
        escaped_name = _escape_drive_query_literal(name)
        query = (
            f"name = '{escaped_name}' and 'root' in parents "
            "and mimeType = 'application/vnd.google-apps.folder' "
            "and trashed = false"
        )
        resp = (
            files_api
            .list(q=query, spaces="drive", fields="files(id, name)", pageSize=5)
            .execute()
        )
        files = resp.get("files") or []
        if files:
            self._root_id = str(files[0]["id"])
            return self._root_id

        if name == "R2":
            for legacy_name in _LEGACY_ROOT_FOLDER_NAMES:
                escaped_legacy = _escape_drive_query_literal(legacy_name)
                legacy_query = (
                    f"name = '{escaped_legacy}' and 'root' in parents "
                    "and mimeType = 'application/vnd.google-apps.folder' "
                    "and trashed = false"
                )
                legacy_resp = (
                    files_api
                    .list(
                        q=legacy_query,
                        spaces="drive",
                        fields="files(id, name)",
                        pageSize=5,
                    )
                    .execute()
                )
                legacy_files = legacy_resp.get("files") or []
                if legacy_files:
                    legacy_id = str(legacy_files[0]["id"])
                    update_fn = getattr(files_api, "update", None)
                    if callable(update_fn):
                        try:
                            update_fn(
                                fileId=legacy_id,
                                body={"name": name},
                                fields="id, name",
                            ).execute()
                        except (AttributeError, TypeError):
                            pass
                    self._root_id = legacy_id
                    return self._root_id

        meta = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
        }
        created = (
            files_api
            .create(body=meta, fields="id, name, webViewLink")
            .execute()
        )
        self._root_id = str(created["id"])
        return self._root_id

    def ensure_subfolder(self, key: str) -> str:
        subfolders = self.configured_subfolders()
        resolved_key = self.resolve_subfolder_key(key)
        cached = self._subfolder_ids.get(resolved_key)
        if cached:
            return cached
        folder_name = subfolders[resolved_key]
        root_id = self.ensure_root_folder()
        api = self._api()
        escaped_folder = _escape_drive_query_literal(folder_name)
        escaped_root = _escape_drive_query_literal(root_id)
        query = (
            f"name = '{escaped_folder}' and '{escaped_root}' in parents "
            "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )
        resp = (
            api.files()
            .list(q=query, spaces="drive", fields="files(id, name)", pageSize=5)
            .execute()
        )
        files = resp.get("files") or []
        if files:
            fid = str(files[0]["id"])
            self._subfolder_ids[resolved_key] = fid
            return fid
        meta = {
            "name": folder_name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [root_id],
        }
        created = api.files().create(body=meta, fields="id").execute()
        fid = str(created["id"])
        self._subfolder_ids[resolved_key] = fid
        return fid

    def ensure_child_folder(self, subfolder_key: str, child_name: str) -> str:
        """Ensure a child folder exists directly under a configured subfolder."""
        cleaned_child = str(child_name or "").strip()
        if (
            not cleaned_child
            or "/" in cleaned_child
            or "\\" in cleaned_child
            or cleaned_child in {".", ".."}
        ):
            raise ValueError(f"Nome de subpasta filha inválido: {child_name!r}")

        resolved_key = self.resolve_subfolder_key(subfolder_key)
        cache_key = (resolved_key, cleaned_child)
        cached = self._child_folder_ids.get(cache_key)
        if cached:
            return cached

        parent_id = self.ensure_subfolder(resolved_key)
        api = self._api()
        escaped_child = _escape_drive_query_literal(cleaned_child)
        escaped_parent = _escape_drive_query_literal(parent_id)
        query = (
            f"name = '{escaped_child}' and '{escaped_parent}' in parents "
            "and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )
        resp = (
            api.files()
            .list(q=query, spaces="drive", fields="files(id, name)", pageSize=5)
            .execute()
        )
        files = resp.get("files") or []
        if files:
            fid = str(files[0]["id"])
            self._child_folder_ids[cache_key] = fid
            return fid

        meta = {
            "name": cleaned_child,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id],
        }
        created = api.files().create(body=meta, fields="id").execute()
        fid = str(created["id"])
        self._child_folder_ids[cache_key] = fid
        return fid

    def ensure_folder_tree(self) -> dict[str, Any]:
        """Ensure dedicated root folder and all configured subfolders exist under My Drive."""
        root_id = self.ensure_root_folder()
        subfolders = self.configured_subfolders()
        ensured: dict[str, dict[str, str]] = {}
        for key, folder_name in subfolders.items():
            fid = self.ensure_subfolder(key)
            ensured[key] = {"name": folder_name, "id": fid}
        self._tree_ensured = True
        return {
            "root_name": self.root_folder_name,
            "root_id": root_id,
            "subfolders": ensured,
        }

    def upload_text(
        self,
        *,
        filename: str,
        text: str,
        subfolder: str = "artifacts",
    ) -> DriveUploadResult:
        check = self.check_upload(filename, text)
        if not check.ok:
            raise PermissionError(f"Upload bloqueado: {check.reason}")

        if not self._tree_ensured:
            self.ensure_folder_tree()
        resolved_key = self.resolve_subfolder_key(subfolder)
        folder_id = self.ensure_subfolder(resolved_key)
        api = self._api()
        mime, _ = mimetypes.guess_type(filename)
        mime = mime or "text/plain"
        media = None
        try:
            from googleapiclient.http import MediaIoBaseUpload

            media = MediaIoBaseUpload(
                io.BytesIO(text.encode("utf-8")),
                mimetype=mime,
                resumable=False,
            )
        except ImportError:
            media = None

        body = {"name": filename, "parents": [folder_id]}
        if media is not None:
            created = (
                api.files()
                .create(body=body, media_body=media, fields="id, name, webViewLink")
                .execute()
            )
        else:
            # Injected mock services may accept body-only create.
            created = api.files().create(body={**body, "content": text}, fields="id, name, webViewLink").execute()

        return DriveUploadResult(
            file_id=str(created.get("id") or ""),
            name=str(created.get("name") or filename),
            web_view_link=str(created.get("webViewLink") or ""),
            folder_id=folder_id,
        )

    def upsert_text(
        self,
        *,
        filename: str,
        text: str,
        subfolder: str = "memory",
        child_folder: str | None = None,
    ) -> DriveUploadResult:
        """Create or update a text file in a Jarvis subfolder (or child folder)."""
        check = self.check_upload(filename, text)
        if not check.ok:
            raise PermissionError(f"Upload bloqueado: {check.reason}")

        if not self._tree_ensured:
            self.ensure_folder_tree()
        resolved_key = self.resolve_subfolder_key(subfolder)
        if child_folder is not None and str(child_folder).strip():
            folder_id = self.ensure_child_folder(resolved_key, str(child_folder).strip())
        else:
            folder_id = self.ensure_subfolder(resolved_key)

        api = self._api()
        files_api = api.files()
        mime, _ = mimetypes.guess_type(filename)
        mime = mime or "text/plain"
        media = None
        try:
            from googleapiclient.http import MediaIoBaseUpload

            media = MediaIoBaseUpload(
                io.BytesIO(text.encode("utf-8")),
                mimetype=mime,
                resumable=False,
            )
        except ImportError:
            media = None

        escaped_name = _escape_drive_query_literal(filename)
        escaped_folder = _escape_drive_query_literal(folder_id)
        query = (
            f"name = '{escaped_name}' and '{escaped_folder}' in parents "
            "and mimeType != 'application/vnd.google-apps.folder' and trashed = false"
        )
        resp = (
            files_api.list(
                q=query,
                spaces="drive",
                fields="files(id, name, webViewLink)",
                pageSize=5,
            ).execute()
        )
        existing_files = resp.get("files") or []
        update_fn = getattr(files_api, "update", None)
        if existing_files and callable(update_fn):
            existing = existing_files[0]
            existing_id = str(existing["id"])
            if media is not None:
                updated = update_fn(
                    fileId=existing_id,
                    media_body=media,
                    fields="id, name, webViewLink",
                ).execute()
            else:
                updated = update_fn(
                    fileId=existing_id,
                    body={"name": filename, "content": text},
                    fields="id, name, webViewLink",
                ).execute()
            return DriveUploadResult(
                file_id=str(updated.get("id") or existing_id),
                name=str(updated.get("name") or existing.get("name") or filename),
                web_view_link=str(
                    updated.get("webViewLink") or existing.get("webViewLink") or ""
                ),
                folder_id=folder_id,
            )

        body = {"name": filename, "parents": [folder_id]}
        if media is not None:
            created = files_api.create(
                body=body, media_body=media, fields="id, name, webViewLink"
            ).execute()
        else:
            # Injected mock services may accept body-only create.
            created = files_api.create(
                body={**body, "content": text}, fields="id, name, webViewLink"
            ).execute()

        return DriveUploadResult(
            file_id=str(created.get("id") or ""),
            name=str(created.get("name") or filename),
            web_view_link=str(created.get("webViewLink") or ""),
            folder_id=folder_id,
        )
