"""Helpers for parsing and sanitizing logging record fields."""

from __future__ import annotations

import logging
import re

from pydantic import TypeAdapter, ValidationError

from app.shared.types.extra_types import JSONObject, JSONValue

_JSON_OBJECT_ADAPTER = TypeAdapter(JSONObject)
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?P<prefix>[\"']?"
    r"(?:api[_-]?key|oauth[_-]?access[_-]?token|access[_-]?token|"
    r"oauth[_-]?refresh[_-]?token|refresh[_-]?token|"
    r"oauth[_-]?device[_-]?code|device[_-]?code|user[_-]?code|"
    r"password|secret)"
    r"[\"']?\s*[:=]\s*[\"']?)"
    r"(?P<value>[^\"'\s,;}&]+)",
    re.IGNORECASE,
)
_BEARER_TOKEN_RE = re.compile(
    r"(?P<prefix>\bBearer\s+)[A-Za-z0-9._~+/-]+=*",
    re.IGNORECASE,
)


def redact_sensitive_text(value: str | None) -> str | None:
    """Redact likely credential values from log-safe text."""
    if value is None:
        return None
    redacted = _SENSITIVE_ASSIGNMENT_RE.sub(
        lambda match: f"{match.group('prefix')}<redacted>",
        value,
    )
    return _BEARER_TOKEN_RE.sub(
        lambda match: f"{match.group('prefix')}<redacted>",
        redacted,
    )


def redact_sensitive_json_object(value: JSONObject) -> JSONObject:
    """Recursively redact credential-like strings in structured log attributes."""
    return {key: _redact_json_value(item) for key, item in value.items()}


def _redact_json_value(value: JSONValue) -> JSONValue:
    if isinstance(value, str):
        return redact_sensitive_text(value) or ""
    if isinstance(value, dict):
        return redact_sensitive_json_object(value)
    if isinstance(value, list | tuple):
        return [_redact_json_value(item) for item in value]
    return value


class LogRecordExtraReader:
    """Typed reader for the ``extra`` fields of one log record."""

    __slots__ = ("_record",)

    def __init__(self, record: logging.LogRecord) -> None:
        self._record = record

    def string(self, key: str) -> str | None:
        """Return a string field, or None when missing or of another type."""
        value = self._record.__dict__.get(key)
        return value if isinstance(value, str) else None

    def float_value(self, key: str) -> float | None:
        """Return a numeric field as ``float``, or None for any other type."""
        value = self._record.__dict__.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
        return None

    def int_value(self, key: str) -> int | None:
        """Return an integer field, or None for any other type."""
        value = self._record.__dict__.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        return None

    def json_object(self, key: str) -> JSONObject:
        """Return a JSON object field, or an empty object when invalid."""
        try:
            return _JSON_OBJECT_ADAPTER.validate_python(self._record.__dict__.get(key))
        except ValidationError:
            return {}
