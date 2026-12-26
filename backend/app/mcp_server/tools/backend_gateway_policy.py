"""Shared bounds and path encoding for MCP backend gateways."""

from __future__ import annotations

from urllib.parse import quote

from app.memory.domain.event_enum.context_enums import RagStrategy

DEFAULT_CONTEXT_SEARCH_LIMIT = 5
DEFAULT_CONTEXT_SEARCH_STRATEGY = RagStrategy.HYBRID


def bounded_search_limit(limit: int) -> int:
    """Clamp a search result limit to the supported MCP gateway range.

    Returns:
        Search result limit clamped between 1 and 50.
    """
    return min(max(limit, 1), 50)


def path_segment(value: str) -> str:
    """Return one URL-safe path segment."""
    return quote(value, safe="")
