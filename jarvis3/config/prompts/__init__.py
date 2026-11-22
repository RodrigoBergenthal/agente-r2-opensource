"""Versioned pt-BR prompts and Gemini Live tool declarations."""

from jarvis3.config.prompts.loader import (
    PROMPT_FILES,
    build_tool_declarations,
    load_system_prompt,
)

__all__ = [
    "PROMPT_FILES",
    "build_tool_declarations",
    "load_system_prompt",
]
