"""UTF-8 text and JSON payload readers for CLI file/stdin ergonomics."""

from __future__ import annotations

import sys
from pathlib import Path

import orjson

from app.shared.serialization.orjson_codec import loads_json
from app.shared.types.extra_types import JSONObject, JSONValue


def _read_source_text(path_or_stdin: str) -> str:
    """Read UTF-8 text from stdin when given ``-`` or from a filesystem path.

    Args:
        path_or_stdin: Filesystem path or ``-`` to read standard input.

    Returns:
        Decoded UTF-8 text payload.
    """
    if path_or_stdin == "-":
        return sys.stdin.read()
    return Path(path_or_stdin).read_text(encoding="utf-8")


def _load_json_value(
    inline: str | None,
    file_path: str | None,
    *,
    field_name: str,
    required: bool,
) -> tuple[bool, JSONValue]:
    """Resolve optional JSON from an inline string, ``@path``, or explicit file path.

    Args:
        inline: Optional inline JSON text or ``@path`` / ``@-`` reference.
        file_path: Optional explicit filesystem path or ``-`` for stdin.
        field_name: CLI field label used in validation errors.
        required: Whether omitting both sources is an error.

    Returns:
        Pair of ``(provided, decoded_value)``.

    Raises:
        ValueError: When conflicting inputs, missing required inputs, or invalid JSON are supplied.
    """
    if inline is not None and file_path is not None:
        raise ValueError(
            f"Specify at most one of --{field_name} or --{field_name}-file"
        )
    raw_text: str | None = None
    if file_path is not None:
        raw_text = _read_source_text(file_path)
    elif inline is not None:
        raw_text = _read_source_text(inline[1:]) if inline.startswith("@") else inline
    if raw_text is None:
        if required:
            raise ValueError(
                f"One of --{field_name} or --{field_name}-file is required"
            )
        return False, None
    try:
        return True, loads_json(raw_text)
    except orjson.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON for {field_name}: {exc}") from exc


class InputPayloadReader:
    """Resolve UTF-8 text and structured JSON inputs from CLI flags, files, or stdin."""

    @staticmethod
    def read_text(
        inline: str | None,
        file_path: str | None,
        *,
        field_name: str,
        required: bool = False,
    ) -> str | None:
        """Resolve UTF-8 text from an inline flag or file/stdin path.

        Args:
            inline: Optional inline text value.
            file_path: Optional file path or ``-`` for standard input.
            field_name: CLI field label used in validation errors.
            required: Whether at least one source must be provided.

        Returns:
            Resolved text string, or None when optional and omitted.

        Raises:
            ValueError: When both sources are supplied or a required source is missing.
        """
        if inline is not None and file_path is not None:
            raise ValueError(
                f"Specify at most one of --{field_name} or --{field_name}-file"
            )
        if file_path is not None:
            return _read_source_text(file_path)
        if inline is not None:
            return inline
        if required:
            raise ValueError(
                f"One of --{field_name} or --{field_name}-file is required"
            )
        return None

    @staticmethod
    def read_json_object(
        inline: str | None,
        file_path: str | None,
        *,
        field_name: str,
        required: bool = False,
    ) -> JSONObject | None:
        """Resolve a JSON object from inline JSON, ``@path``, or a file/stdin path.

        Args:
            inline: Optional inline JSON object text or ``@path`` reference.
            file_path: Optional file path or ``-`` for standard input.
            field_name: CLI field label used in validation errors.
            required: Whether at least one source must be provided.

        Returns:
            Decoded JSON object, or None when optional and omitted.

        Raises:
            ValueError: When input is missing, conflicting, invalid JSON, or not an object.
        """
        provided, decoded = _load_json_value(
            inline,
            file_path,
            field_name=field_name,
            required=required,
        )
        if not provided:
            return None
        if not isinstance(decoded, dict):
            raise ValueError(f"{field_name} must decode to a JSON object")
        return decoded

    @staticmethod
    def read_json_object_list(
        inline: str | None,
        file_path: str | None,
        *,
        field_name: str,
        required: bool = False,
    ) -> list[JSONObject] | None:
        """Resolve a JSON array of objects from inline JSON, ``@path``, or file/stdin.

        Args:
            inline: Optional inline JSON array text or ``@path`` reference.
            file_path: Optional file path or ``-`` for standard input.
            field_name: CLI field label used in validation errors.
            required: Whether at least one source must be provided.

        Returns:
            List of decoded JSON objects, or None when optional and omitted.

        Raises:
            ValueError: When input is invalid JSON or not a list of JSON objects.
        """
        provided, decoded = _load_json_value(
            inline,
            file_path,
            field_name=field_name,
            required=required,
        )
        if not provided:
            return None
        if not isinstance(decoded, list) or not all(
            isinstance(item, dict) for item in decoded
        ):
            raise ValueError(f"{field_name} must decode to a JSON array of objects")
        return [item for item in decoded if isinstance(item, dict)]

    @staticmethod
    def read_string_map_list(
        inline: str | None,
        file_path: str | None,
        *,
        field_name: str,
        required: bool = False,
    ) -> list[dict[str, str]] | None:
        """Resolve a JSON array of string-to-string objects from inline JSON or file/stdin.

        Args:
            inline: Optional inline JSON array text or ``@path`` reference.
            file_path: Optional file path or ``-`` for standard input.
            field_name: CLI field label used in validation errors.
            required: Whether at least one source must be provided.

        Returns:
            List of string-keyed string mappings, or None when optional and omitted.

        Raises:
            ValueError: When any array item contains non-string values.
        """
        objects = InputPayloadReader.read_json_object_list(
            inline,
            file_path,
            field_name=field_name,
            required=required,
        )
        if objects is None:
            return None
        rows: list[dict[str, str]] = []
        for item in objects:
            row: dict[str, str] = {}
            for key, value in item.items():
                if not isinstance(value, str):
                    raise ValueError(
                        f"{field_name} entries must contain only string values"
                    )
                row[key] = value
            rows.append(row)
        return rows

    @staticmethod
    def read_semantic_template(
        inline: str | None,
        file_path: str | None,
    ) -> dict[str, str] | str | None:
        """Resolve a compact semantic template as either a string map or plain text.

        Args:
            inline: Optional inline template text or JSON object string.
            file_path: Optional template file path or ``-`` for standard input.

        Returns:
            Mapping of section names to strings, raw template text, or None.

        Raises:
            ValueError: When JSON-object syntax is malformed or maps to non-string values.
        """
        raw_text = InputPayloadReader.read_text(
            inline,
            file_path,
            field_name="semantic-template",
            required=False,
        )
        if raw_text is None:
            return None
        stripped = raw_text.lstrip()
        if not stripped.startswith("{"):
            return raw_text
        try:
            decoded = loads_json(raw_text)
        except orjson.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON for semantic-template: {exc}") from exc
        if not isinstance(decoded, dict) or not all(
            isinstance(value, str) for value in decoded.values()
        ):
            raise ValueError(
                "semantic-template JSON object must map section names to strings"
            )
        return {key: value for key, value in decoded.items() if isinstance(value, str)}
