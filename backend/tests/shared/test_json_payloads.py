"""Shared HTTP JSON payload helper contracts."""

from __future__ import annotations

import pytest

from app.shared.utils.http_helpers.json_payloads import (
    decode_json_body,
)


def test_decode_json_body_handles_empty_and_invalid_bytes() -> None:
    """Empty bodies return None (204-style); malformed non-empty bodies fail closed."""
    assert decode_json_body(b"") is None
    with pytest.raises(ValueError):
        decode_json_body(b"not-json")
