"""UTF-8 text and JSON payload readers for CLI flags, files, and stdin."""

from __future__ import annotations

import sys
from pathlib import Path

import orjson

from app.shared.serialization.orjson_codec import loads_json
from app.shared.types.extra_types import JSONObject, JSONValue


def _read_source_text(path_or_stdin: str) -> str:
    """Read UTF-8 text from stdin when given ``-``, else from a filesystem path."""
    if path_or_stdin == "-":
        return sys.stdin.read()
    return Path(path_or_stdin).read_text(encoding="utf-8")


def _decode_json(text: str, field_name: str) -> JSONValue:
    try:
        return loads_json(text)
    except orjson.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON for {field_name}: {exc}") from exc


class InputPayloadReader:
    """Resolve optional text and structured JSON inputs, returning None when omitted."""

    @staticmethod
    def read_text(
        inline: str | None, file_path: str | None, *, field_name: str
    ) -> str | None:
        """Resolve UTF-8 text from an inline flag or file/stdin path."""
        if inline is not None and file_path is not None:
            raise ValueError(
                f"Specify at most one of --{field_name} or --{field_name}-file"
            )
        return inline if file_path is None else _read_source_text(file_path)

    @staticmethod
    def read_json_object(
        inline: str | None, file_path: str | None, *, field_name: str
    ) -> JSONObject | None:
        """Resolve a JSON object from inline JSON, ``@path``, or a file/stdin path."""
        text = InputPayloadReader._read_json_text(
            inline, file_path, field_name=field_name
        )
        if text is None:
            return None
        decoded = _decode_json(text, field_name)
        if not isinstance(decoded, dict):
            raise ValueError(f"{field_name} must decode to a JSON object")
        return decoded

    @staticmethod
    def read_json_object_list(
        inline: str | None, file_path: str | None, *, field_name: str
    ) -> list[JSONObject] | None:
        """Resolve a JSON array of objects from inline JSON, ``@path``, or file/stdin."""
        text = InputPayloadReader._read_json_text(
            inline, file_path, field_name=field_name
        )
        if text is None:
            return None
        decoded = _decode_json(text, field_name)
        if not isinstance(decoded, list):
            raise ValueError(f"{field_name} must decode to a JSON array of objects")
        rows = [item for item in decoded if isinstance(item, dict)]
        if len(rows) != len(decoded):
            raise ValueError(f"{field_name} must decode to a JSON array of objects")
        return rows

    @staticmethod
    def read_string_map_list(
        inline: str | None, file_path: str | None, *, field_name: str
    ) -> list[dict[str, str]] | None:
        """Resolve a JSON array of string-to-string objects."""
        objects = InputPayloadReader.read_json_object_list(
            inline, file_path, field_name=field_name
        )
        if objects is None:
            return None
        rows = [
            {key: value for key, value in item.items() if isinstance(value, str)}
            for item in objects
        ]
        if any(len(row) != len(item) for row, item in zip(rows, objects, strict=True)):
            raise ValueError(f"{field_name} entries must contain only string values")
        return rows

    @staticmethod
    def read_semantic_template(
        inline: str | None, file_path: str | None
    ) -> dict[str, str] | str | None:
        """Resolve a compact semantic template as a section map or plain text."""
        field_name = "semantic-template"
        text = InputPayloadReader.read_text(inline, file_path, field_name=field_name)
        if text is None or not text.lstrip().startswith("{"):
            return text
        decoded = _decode_json(text, field_name)
        sections = (
            {key: value for key, value in decoded.items() if isinstance(value, str)}
            if isinstance(decoded, dict)
            else {}
        )
        if not isinstance(decoded, dict) or len(sections) != len(decoded):
            raise ValueError(
                "semantic-template JSON object must map section names to strings"
            )
        return sections

    @staticmethod
    def _read_json_text(
        inline: str | None, file_path: str | None, *, field_name: str
    ) -> str | None:
        """Resolve JSON text, where an inline ``@path`` or ``@-`` names a source."""
        text = InputPayloadReader.read_text(inline, file_path, field_name=field_name)
        if file_path is None and text is not None and text.startswith("@"):
            return _read_source_text(text[1:])
        return text
