"""Stdlib-only asynchronous HTTP REST client for external Jarvis 3.0 teams (P1.3).

Uses ``urllib.request`` offloaded via ``asyncio.to_thread`` with zero third-party
HTTP dependencies, and accepts an injectable ``transport`` callable for 100%
offline deterministic testing.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Awaitable, Callable

DEFAULT_BASE_URL = "http://127.0.0.1:8780"

DEFAULT_ROUTES: dict[str, str] = {
    "start": "POST /v1/jobs",
    "status": "GET /v1/jobs/{external_ref}",
    "cancel": "POST /v1/jobs/{external_ref}/cancel",
    "result": "GET /v1/jobs/{external_ref}/result",
    "health": "GET /health",
}

_ENV_TEMPLATE_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*))?\}$")

HttpTransport = Callable[
    [str, str, dict[str, Any] | None, dict[str, str], float],
    tuple[int, dict[str, Any]] | Awaitable[tuple[int, dict[str, Any]]],
]


class HttpTeamClientError(RuntimeError):
    """Raised when an external HTTP team returns an HTTP or protocol error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload: dict[str, Any] = dict(payload) if isinstance(payload, dict) else {}


class HttpTeamUnavailableError(HttpTeamClientError):
    """Raised when an external HTTP team endpoint is unreachable or times out."""


def resolve_env_template(raw_value: str | None, *, default: str = "") -> str:
    """Resolve ``${ENV_VAR:-fallback}`` strings using ``os.environ``."""
    text = str(raw_value or "").strip()
    if not text:
        return default
    match = _ENV_TEMPLATE_RE.match(text)
    if not match:
        return text
    env_name = match.group(1)
    fallback = match.group(2) if match.group(2) is not None else ""
    env_val = str(os.environ.get(env_name) or "").strip()
    if env_val:
        return env_val
    return fallback.strip() or default


def _parse_route(route_spec: str, default_method: str) -> tuple[str, str]:
    """Parse a route spec such as ``'POST /v1/jobs'`` into ``(method, path)``."""
    cleaned = (route_spec or "").strip()
    if not cleaned:
        raise ValueError("Route specification cannot be empty")
    parts = cleaned.split(None, 1)
    if len(parts) == 2 and parts[0].isalpha():
        method = parts[0].upper()
        path = parts[1].strip()
    else:
        method = default_method.upper()
        path = cleaned
    if not path.startswith("/"):
        path = f"/{path}"
    return method, path


def _parse_json_bytes(raw: bytes) -> dict[str, Any]:
    if not raw:
        return {}
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}
    if isinstance(parsed, dict):
        return parsed
    return {"data": parsed}


class HttpTeamClient:
    """Async REST client for external Jarvis 3.0 team services."""

    def __init__(
        self,
        base_url: str,
        *,
        routes: dict[str, str] | None = None,
        auth_cfg: dict[str, Any] | None = None,
        request_timeout_s: float = 15.0,
        health_timeout_s: float = 3.0,
        transport: HttpTransport | None = None,
    ) -> None:
        resolved_url = resolve_env_template(base_url, default=DEFAULT_BASE_URL).rstrip("/")
        self.base_url: str = resolved_url or DEFAULT_BASE_URL
        self.routes: dict[str, str] = dict(DEFAULT_ROUTES)
        if routes:
            for key, value in routes.items():
                if isinstance(value, str) and value.strip():
                    self.routes[str(key)] = value.strip()
        self.auth_cfg: dict[str, Any] = dict(auth_cfg) if isinstance(auth_cfg, dict) else {}
        self.request_timeout_s: float = max(0.1, float(request_timeout_s))
        self.health_timeout_s: float = max(0.1, float(health_timeout_s))
        self._transport: HttpTransport = transport or self._urllib_transport

    def _build_auth_headers(self) -> dict[str, str]:
        """Build authentication headers dynamically from ``os.environ`` (zero hardcoded secrets)."""
        auth_type = str(self.auth_cfg.get("type") or "none").strip().lower()
        if auth_type in {"", "none"}:
            return {}

        token_env = str(self.auth_cfg.get("token_env") or "").strip()
        token = str(os.environ.get(token_env) or "").strip() if token_env else ""
        if not token:
            return {}

        if auth_type == "bearer":
            return {"Authorization": f"Bearer {token}"}
        if auth_type == "api_key_header":
            header_name = str(self.auth_cfg.get("header_name") or "X-API-Key").strip()
            if header_name:
                return {header_name: token}
        return {}

    def _build_headers(self, *, has_payload: bool) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if has_payload:
            headers["Content-Type"] = "application/json; charset=utf-8"
        headers.update(self._build_auth_headers())
        return headers

    def _urllib_transport(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        headers: dict[str, str],
        timeout_s: float,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}{path}"
        req_headers = dict(headers)
        body_bytes: bytes | None = None
        if payload is not None:
            body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json; charset=utf-8")

        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers=req_headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read()
                return status, _parse_json_bytes(raw)
        except urllib.error.HTTPError as exc:
            try:
                err_raw = exc.read()
            except Exception:
                err_raw = b""
            return int(exc.code), _parse_json_bytes(err_raw)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise HttpTeamUnavailableError(
                f"HTTP team endpoint unreachable at {url}: {exc}"
            ) from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        eff_timeout = (
            self.request_timeout_s if timeout_s is None else max(0.1, float(timeout_s))
        )
        norm_path = path if path.startswith("/") else f"/{path}"
        headers = self._build_headers(has_payload=payload is not None)

        try:
            if inspect.iscoroutinefunction(self._transport):
                result = await self._transport(
                    method, norm_path, payload, headers, eff_timeout
                )
            else:
                result = await asyncio.to_thread(
                    self._transport, method, norm_path, payload, headers, eff_timeout
                )
                if inspect.isawaitable(result):
                    result = await result
        except HttpTeamClientError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise HttpTeamUnavailableError(
                f"HTTP team endpoint unreachable at {self.base_url}{norm_path}: {exc}"
            ) from exc

        status_code, data = result
        body = dict(data) if isinstance(data, dict) else {"data": data}
        if int(status_code) >= 400:
            detail = str(
                body.get("detail")
                or body.get("message")
                or body.get("error")
                or f"HTTP {status_code}"
            )
            raise HttpTeamClientError(
                f"HTTP team {method} {norm_path} failed ({status_code}): {detail}",
                status_code=int(status_code),
                payload=body,
            )
        return body

    def _resolve_route(
        self,
        route_key: str,
        default_method: str,
        *,
        external_ref: str | None = None,
    ) -> tuple[str, str]:
        spec = self.routes.get(route_key) or DEFAULT_ROUTES[route_key]
        method, path_template = _parse_route(spec, default_method)
        if external_ref is not None:
            safe_ref = urllib.parse.quote(str(external_ref), safe="")
            path = path_template.replace("{external_ref}", safe_ref)
        else:
            path = path_template
        return method, path

    async def health(self) -> dict[str, Any]:
        """GET /health -> {"status": "healthy", ...}."""
        method, path = self._resolve_route("health", "GET")
        return await self._request(
            method,
            path,
            timeout_s=self.health_timeout_s,
        )

    async def start_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /v1/jobs -> {"external_ref": str, "state": str}."""
        method, path = self._resolve_route("start", "POST")
        return await self._request(method, path, payload=dict(payload))

    async def get_status(self, external_ref: str) -> dict[str, Any]:
        """GET /v1/jobs/{external_ref} -> {"external_ref", "state", "phase", "message", "progress_pct"}."""
        method, path = self._resolve_route("status", "GET", external_ref=external_ref)
        return await self._request(method, path)

    async def cancel_job(self, external_ref: str) -> dict[str, Any]:
        """POST /v1/jobs/{external_ref}/cancel -> {"external_ref", "accepted", "message"}."""
        method, path = self._resolve_route("cancel", "POST", external_ref=external_ref)
        return await self._request(method, path, payload={})

    async def get_result(self, external_ref: str) -> dict[str, Any]:
        """GET /v1/jobs/{external_ref}/result -> {"external_ref", "state", "voice_summary", "payload", "artifacts", "error_code"}."""
        method, path = self._resolve_route("result", "GET", external_ref=external_ref)
        return await self._request(method, path)
