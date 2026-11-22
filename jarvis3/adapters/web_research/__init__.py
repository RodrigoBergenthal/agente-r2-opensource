"""Unified web_research adapter package for Jarvis 3.0."""

from jarvis3.adapters.web_research.adapter import (
    WEB_RESEARCH_MODES,
    WebResearchAdapter,
    clean_spoken_query,
)
from jarvis3.adapters.web_research.cache import WebResearchCache
from jarvis3.adapters.web_research.providers import GeminiQuotaBreaker
from jarvis3.adapters.web_research.security import (
    SSRFBlockedError,
    html_to_markdown,
    validate_public_url,
)

__all__ = [
    "WEB_RESEARCH_MODES",
    "WebResearchAdapter",
    "WebResearchCache",
    "GeminiQuotaBreaker",
    "SSRFBlockedError",
    "validate_public_url",
    "html_to_markdown",
    "clean_spoken_query",
]
