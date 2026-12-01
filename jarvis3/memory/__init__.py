"""Memory package for Jarvis 3.0 (project context registry and conversation memory store)."""

from __future__ import annotations

from jarvis3.memory.conversation import (
    IDLE_FLUSH_S,
    MAX_DAILY_SESSION_FILE_CHARS,
    MAX_DIGEST_INPUT_CHARS,
    MAX_DIGEST_TURNS,
    MAX_FACT_VALUE_CHARS,
    MAX_SESSION_SECTION_CHARS,
    PROFILE_CATEGORIES,
    PROMPT_CORE_CHARS,
    PROMPT_INDEX_CHARS,
    PROMPT_MAX_DIGEST_CHARS,
    PROMPT_MAX_DIGESTS,
    PROMPT_MAX_PER_CATEGORY,
    ConversationMemoryStore,
    backfill_prior_ledgers,
    build_deterministic_digest,
    build_memory_prompt_block,
    compose_live_system_instruction,
    build_live_clock_block,
    load_ledger_turns,
)
from jarvis3.memory.projects import ProjectContextManager, ResolveResult

__all__ = [
    "ProjectContextManager",
    "ResolveResult",
    "PROFILE_CATEGORIES",
    "IDLE_FLUSH_S",
    "MAX_FACT_VALUE_CHARS",
    "PROMPT_CORE_CHARS",
    "PROMPT_INDEX_CHARS",
    "PROMPT_MAX_PER_CATEGORY",
    "PROMPT_MAX_DIGESTS",
    "PROMPT_MAX_DIGEST_CHARS",
    "MAX_DIGEST_TURNS",
    "MAX_DIGEST_INPUT_CHARS",
    "MAX_SESSION_SECTION_CHARS",
    "MAX_DAILY_SESSION_FILE_CHARS",
    "ConversationMemoryStore",
    "load_ledger_turns",
    "backfill_prior_ledgers",
    "build_deterministic_digest",
    "build_memory_prompt_block",
    "compose_live_system_instruction",
    "build_live_clock_block",
]
