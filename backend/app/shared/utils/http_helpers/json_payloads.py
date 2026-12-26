"""JSON request/response payload helpers for HTTP transport boundaries."""

from __future__ import annotations

from app.shared.serialization.orjson_codec import loads_json
from app.shared.types.extra_types import JSONValue


def decode_json_body(body: bytes) -> JSONValue:
    """Decode backend JSON response bytes.

    Returns:
        Decoded JSON-compatible value, or None for an empty body.
    """
    if not body:
        return None
    return loads_json(body)


def extract_json_error_message(body: bytes) -> str:
    """Extract a stable error message from HTTP response bytes."""
    try:
        payload = decode_json_body(body)
    except ValueError:
        decoded_body = body.decode("utf-8", errors="replace")
        return "request failed" if decoded_body == "" else decoded_body
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if detail is None:
            detail = payload.get("message")
        if isinstance(detail, str):
            return detail
    return "request failed"
