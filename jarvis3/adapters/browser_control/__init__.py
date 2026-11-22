"""BrowserControlAdapter package (host-side RPC client for Dockerized Playwright)."""

from jarvis3.adapters.browser_control.adapter import (
    BROWSER_COMMANDS,
    BROWSER_RESOURCE_LOCK,
    BrowserControlAdapter,
)
from jarvis3.adapters.browser_control.rpc_client import (
    DEFAULT_BROWSER_RPC_URL,
    BrowserContainerUnavailableError,
    BrowserRpcClient,
    BrowserRpcError,
)

__all__ = [
    "BROWSER_COMMANDS",
    "BROWSER_RESOURCE_LOCK",
    "BrowserControlAdapter",
    "BrowserRpcClient",
    "BrowserRpcError",
    "BrowserContainerUnavailableError",
    "DEFAULT_BROWSER_RPC_URL",
]
