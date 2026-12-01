"""Single Google OAuth desktop flow (drive.file first — Decisão #4:A)."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from jarvis3.google.config import (
    load_google_config,
    scopes_for_enabled_connectors,
    secrets_paths,
)

CredentialsFactory = Callable[..., Any]


@dataclass
class OAuthStatus:
    configured: bool
    authorized: bool
    client_secrets_path: str
    token_path: str
    scopes: list[str]
    reason: str = ""


class GoogleOAuthStore:
    """Manage Installed-App OAuth credentials under LOCALAPPDATA (never in git)."""

    def __init__(
        self,
        *,
        cfg: dict[str, Any] | None = None,
        credentials_cls: Any | None = None,
        flow_runner: Callable[[Path, Sequence[str], Path], Any] | None = None,
    ) -> None:
        self._cfg = cfg if cfg is not None else load_google_config()
        self._secrets_dir, self._client_path, self._token_path = secrets_paths(self._cfg)
        self._scopes = scopes_for_enabled_connectors(self._cfg)
        self._credentials_cls = credentials_cls
        self._flow_runner = flow_runner
        self._lock = threading.RLock()

    @property
    def client_secrets_path(self) -> Path:
        return self._client_path

    @property
    def token_path(self) -> Path:
        return self._token_path

    @property
    def scopes(self) -> list[str]:
        return list(self._scopes)

    def _token_missing_required_scopes(self) -> bool:
        try:
            raw = json.loads(self._token_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(raw, dict):
            return False
        granted_raw = raw.get("scopes")
        if not isinstance(granted_raw, list):
            return False
        granted = {str(s) for s in granted_raw}
        return any(req not in granted for req in self._scopes)

    def status(self) -> OAuthStatus:
        configured = self._client_path.is_file()
        token_exists = self._token_path.is_file()
        missing_scopes = token_exists and self._token_missing_required_scopes()
        authorized = token_exists and not missing_scopes
        reason = "ready"
        if not configured:
            reason = "missing_oauth_client_json"
        elif not token_exists:
            reason = "missing_token"
        elif missing_scopes:
            reason = "missing_scopes"
        return OAuthStatus(
            configured=configured,
            authorized=authorized,
            client_secrets_path=str(self._client_path),
            token_path=str(self._token_path),
            scopes=self.scopes,
            reason=reason,
        )

    def ensure_secrets_dir(self) -> Path:
        self._secrets_dir.mkdir(parents=True, exist_ok=True)
        return self._secrets_dir

    def load_credentials(self) -> Any | None:
        """Load persisted token credentials, or None if absent/invalid."""
        with self._lock:
            if not self._token_path.is_file():
                return None
            try:
                raw = json.loads(self._token_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
            if self._credentials_cls is not None:
                return self._credentials_cls.from_authorized_user_info(raw, self._scopes)
            try:
                from google.oauth2.credentials import Credentials
            except ImportError:
                return None
            return Credentials.from_authorized_user_info(raw, self._scopes)

    def save_credentials(self, creds: Any) -> None:
        with self._lock:
            self.ensure_secrets_dir()
            payload = creds.to_json() if hasattr(creds, "to_json") else json.dumps(creds)
            if not isinstance(payload, str):
                payload = json.dumps(payload)
            self._token_path.write_text(payload, encoding="utf-8")

    def revoke_local(self) -> bool:
        """Delete local token (does not call Google revoke endpoint)."""
        with self._lock:
            if self._token_path.is_file():
                self._token_path.unlink()
                return True
            return False

    def authorize_interactive(self) -> Any:
        """Run InstalledAppFlow (browser) and persist token. Requires client secrets."""
        if not self._client_path.is_file():
            raise FileNotFoundError(
                f"Coloque o OAuth client desktop em: {self._client_path}"
            )
        with self._lock:
            if self._flow_runner is not None:
                creds = self._flow_runner(self._client_path, self._scopes, self._token_path)
            else:
                creds = self._run_installed_app_flow()
            self.save_credentials(creds)
            return creds

    def get_valid_credentials(self, *, interactive: bool = False) -> Any:
        """Return valid credentials; optionally open browser to authorize."""
        creds = self.load_credentials()
        if creds is not None and getattr(creds, "valid", False):
            return creds
        if creds is not None and getattr(creds, "expired", False) and getattr(
            creds, "refresh_token", None
        ):
            try:
                from google.auth.transport.requests import Request

                creds.refresh(Request())
                self.save_credentials(creds)
                return creds
            except Exception:
                pass
        if interactive:
            return self.authorize_interactive()
        raise RuntimeError(
            "Google OAuth não autorizado. Rode authorize_interactive() "
            f"após colocar oauth_client.json em {self._client_path}"
        )

    def _run_installed_app_flow(self) -> Any:
        import os

        from google_auth_oauthlib.flow import InstalledAppFlow

        # include_granted_scopes returns a superset (e.g. calendar > calendar.events).
        # oauthlib treats that as an error unless this is set before fetch_token.
        os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

        flow = InstalledAppFlow.from_client_secrets_file(
            str(self._client_path),
            self._scopes,
        )
        # include_granted_scopes for incremental auth later (Calendar/Gmail).
        kwargs: dict[str, Any] = {"port": 0}
        oauth_cfg = self._cfg.get("oauth") or {}
        if oauth_cfg.get("include_granted_scopes", True):
            # google-auth-oauthlib accepts this via authorization_url params;
            # run_local_server forwards open kwargs in recent versions.
            try:
                return flow.run_local_server(
                    port=0,
                    access_type="offline",
                    include_granted_scopes="true",
                    prompt="consent",
                )
            except TypeError:
                return flow.run_local_server(**kwargs)
        return flow.run_local_server(**kwargs)
