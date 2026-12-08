"""Shared input validation and URL path-segment encoding helpers for CLI gateways."""

from __future__ import annotations

from urllib.parse import quote


def require_nonblank(value: str, field_name: str) -> str:
    """Validate and strip a required non-blank CLI string input.

    Args:
        value: Candidate text input.
        field_name: Field name used in validation errors.

    Returns:
        Stripped non-empty string.

    Raises:
        ValueError: When the value is empty or whitespace-only.
    """
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be blank")
    return normalized


def encode_path_segment(value: str) -> str:
    """Percent-encode an arbitrary identifier for safe interpolation in one URL path segment.

    Args:
        value: Raw identifier string.

    Returns:
        URL-encoded path segment with slashes escaped.
    """
    return quote(value, safe="")
