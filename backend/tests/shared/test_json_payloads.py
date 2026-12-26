"""Shared HTTP JSON payload helper contracts."""

from __future__ import annotations

import pytest

from app.shared.serialization.orjson_codec import dumps_json
from app.shared.utils.http_helpers.json_payloads import (
    decode_json_body,
    extract_json_error_message,
)


def test_decode_json_body_handles_empty_and_invalid_bytes() -> None:
    """Empty bodies return None (204-style); malformed non-empty bodies fail closed."""
    assert decode_json_body(b"") is None
    with pytest.raises(ValueError):
        decode_json_body(b"not-json")


def test_extract_json_error_message_fallback_order() -> None:
    """Error extraction prefers detail, then message, then plain-text body."""
    assert (
        extract_json_error_message(
            dumps_json({"detail": "missing item", "message": "fallback"})
        )
        == "missing item"
    )
    assert (
        extract_json_error_message(dumps_json({"message": "invalid request"}))
        == "invalid request"
    )
    assert extract_json_error_message(b"upstream unavailable") == "upstream unavailable"
