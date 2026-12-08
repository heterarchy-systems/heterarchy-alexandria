"""Shared bounds and path encoding for MCP backend gateways."""

from __future__ import annotations

from urllib.parse import quote

from app.memory.domain.event_enum.context_enums import RagStrategy

DEFAULT_CONTEXT_SEARCH_LIMIT = 5
DEFAULT_CONTEXT_SEARCH_STRATEGY = RagStrategy.HYBRID


def bounded_search_limit(limit: int) -> int:
    """Clamp a search result limit to the supported MCP gateway range.

    Args:
        limit: Requested maximum number of search results.

    Returns:
        Search result limit clamped between 1 and 50.
    """
    bounded_limit = min(max(limit, 1), 50)
    return bounded_limit


def path_segment(value: str) -> str:
    """Return one URL-safe path segment.

    Args:
        value: Untrusted path parameter.

    Returns:
        Percent-encoded path segment safe for backend URL construction.
    """
    return quote(value, safe="")
