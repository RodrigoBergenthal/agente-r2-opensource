"""Stdlib-only asynchronous HTTP/RPC client for the isolated browser container (P1.2).

Zero host-side Playwright or third-party HTTP dependencies: uses ``urllib.request``
offloaded to ``asyncio.to_thread`` and supports an injectable ``transport``
callable for 100% offline deterministic tests.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Awaitable, Callable

DEFAULT_BROWSER_RPC_URL = "http://127.0.0.1:8765"

RpcTransport = Callable[
    [str, str, dict[str, Any] | None, float],
    tuple[int, dict[str, Any]] | Awaitable[tuple[int, dict[str, Any]]],
]


class BrowserRpcError(RuntimeError):
    """Raised when the browser container RPC returns an HTTP or protocol error."""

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


class BrowserContainerUnavailableError(BrowserRpcError):
    """Raised when the local browser container cannot be reached or times out."""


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


class BrowserRpcClient:
    """Async RPC client talking to the local Dockerized Playwright browser worker."""

    def __init__(
        self,
        base_url: str = DEFAULT_BROWSER_RPC_URL,
        *,
        timeout_s: float = 10.0,
        health_timeout_s: float = 1.5,
        transport: RpcTransport | None = None,
    ) -> None:
        cleaned = (base_url or DEFAULT_BROWSER_RPC_URL).strip().rstrip("/")
        self.base_url: str = cleaned or DEFAULT_BROWSER_RPC_URL
        self.timeout_s: float = max(0.1, float(timeout_s))
        self.health_timeout_s: float = max(0.1, float(health_timeout_s))
        self._transport: RpcTransport = transport or self._urllib_transport

    def _urllib_transport(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        timeout_s: float,
    ) -> tuple[int, dict[str, Any]]:
        url = f"{self.base_url}{path}"
        headers = {"Accept": "application/json"}
        body_bytes: bytes | None = None
        if payload is not None:
            body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers=headers,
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
            raise BrowserContainerUnavailableError(
                f"Browser container unreachable at {url}: {exc}"
            ) from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        eff_timeout = self.timeout_s if timeout_s is None else max(0.1, float(timeout_s))
        norm_path = path if path.startswith("/") else f"/{path}"
        try:
            if inspect.iscoroutinefunction(self._transport):
                result = await self._transport(method, norm_path, payload, eff_timeout)
            else:
                result = await asyncio.to_thread(
                    self._transport, method, norm_path, payload, eff_timeout
                )
                if inspect.isawaitable(result):
                    result = await result
        except BrowserContainerUnavailableError:
            raise
        except BrowserRpcError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            raise BrowserContainerUnavailableError(
                f"Browser container unreachable at {self.base_url}{norm_path}: {exc}"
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
            raise BrowserRpcError(
                f"Browser RPC {method} {norm_path} failed ({status_code}): {detail}",
                status_code=int(status_code),
                payload=body,
            )
        return body

    async def health(self) -> dict[str, Any]:
        """GET /health -> {"status": "healthy", ...}."""
        return await self._request(
            "GET",
            "/health",
            timeout_s=self.health_timeout_s,
        )

    async def start_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /jobs/start -> {"job_id": str, "state": str}."""
        return await self._request(
            "POST",
            "/jobs/start",
            payload=dict(payload),
        )

    async def get_status(self, job_id: str) -> dict[str, Any]:
        """GET /jobs/{job_id}/status -> {"job_id", "state", "phase", "message", "progress_pct"}."""
        safe_id = urllib.parse.quote(str(job_id), safe="")
        return await self._request("GET", f"/jobs/{safe_id}/status")

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        """POST /jobs/{job_id}/cancel -> {"job_id", "accepted", "message"}."""
        safe_id = urllib.parse.quote(str(job_id), safe="")
        return await self._request("POST", f"/jobs/{safe_id}/cancel", payload={})

    async def cancel_all_jobs(self) -> dict[str, Any]:
        """POST /jobs/cancel_all -> best-effort cancellation of all remote browser jobs."""
        try:
            return await self._request("POST", "/jobs/cancel_all", payload={})
        except Exception as exc:
            return {"accepted": False, "error": str(exc)}

    async def get_result(self, job_id: str) -> dict[str, Any]:
        """GET /jobs/{job_id}/result -> {"job_id", "state", "summary", "url", "title", "text", "screenshot_b64", "error_code"}."""
        safe_id = urllib.parse.quote(str(job_id), safe="")
        return await self._request("GET", f"/jobs/{safe_id}/result")
