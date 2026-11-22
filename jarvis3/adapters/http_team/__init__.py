"""HTTP REST external team adapters and DocsBotAdapter for Jarvis 3.0 (P1.3)."""

from jarvis3.adapters.http_team.adapter import HttpTeamAdapter
from jarvis3.adapters.http_team.client import (
    DEFAULT_BASE_URL,
    DEFAULT_ROUTES,
    HttpTeamClient,
    HttpTeamClientError,
    HttpTeamUnavailableError,
)
from jarvis3.adapters.http_team.docs_bot import DocsBotAdapter

__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_ROUTES",
    "DocsBotAdapter",
    "HttpTeamAdapter",
    "HttpTeamClient",
    "HttpTeamClientError",
    "HttpTeamUnavailableError",
]
