"""Shared normalization for type-sensitive frontmatter metadata."""

from __future__ import annotations

from app.shared.serialization.orjson_codec import loads_json
from app.shared.type_validation.frontmatter_metadata_enums import (
    BooleanField,
    StringCollectionField,
)
from app.shared.types.extra_types import JSONValue

__all__ = (
    "BooleanField",
    "StringCollectionField",
    "normalize_boolean_metadata",
    "normalize_known_frontmatter_metadata",
    "normalize_string_collection",
)


def normalize_string_collection(value: JSONValue) -> list[str]:
    """Return a canonical ordered collection of unique non-empty strings.

    Args:
        value: Raw JSON-compatible metadata value.

    Returns:
        Trimmed, de-duplicated strings in their original order.

    Raises:
        ValueError: If the input is not a supported flat string collection.
    """
    collection = _string_collection_input(value)
    normalized: list[str] = []
    seen: set[str] = set()
    for item in collection:
        if not isinstance(item, str):
            raise ValueError("string collection items must be strings")
        text = item.strip()
        if text and text not in seen:
            normalized.append(text)
            seen.add(text)
    return normalized


def decode_frontmatter_objects(value: JSONValue | None) -> list[JSONValue]:
    """Return the objects of a frontmatter list whose items may be JSON object text.

    Frontmatter stores nested mappings as JSON object text, and the native
    parser returns YAML mapping items in that same form.

    Args:
        value: Parsed frontmatter list value.

    Returns:
        Decoded items; non-list values yield an empty list and undecodable text
        items are kept as text for the caller's schema validation to reject.
    """
    if not isinstance(value, list):
        return []
    decoded: list[JSONValue] = []
    for item in value:
        if isinstance(item, str) and item.lstrip().startswith("{"):
            try:
                decoded.append(loads_json(item))
                continue
            except ValueError:
                pass
        decoded.append(item)
    return decoded


def normalize_boolean_metadata(value: JSONValue) -> bool:
    """Validate that metadata is an explicit boolean value.

    Args:
        value: Raw JSON-compatible metadata value.

    Returns:
        The boolean value.

    Raises:
        ValueError: If the value is not a boolean.
    """
    if isinstance(value, bool):
        return value
    raise ValueError("boolean metadata must be true or false")


def normalize_known_frontmatter_metadata(frontmatter: dict[str, JSONValue]) -> None:
    """Normalize known collection and boolean fields in place.

    Args:
        frontmatter: Mutable save-boundary metadata.
    """
    for field in StringCollectionField:
        field_name = field.value
        if field_name in frontmatter:
            frontmatter[field_name] = normalize_string_collection(
                frontmatter[field_name]
            )
    for field in BooleanField:
        field_name = field.value
        if field_name in frontmatter:
            frontmatter[field_name] = normalize_boolean_metadata(
                frontmatter[field_name]
            )


def _string_collection_input(
    value: JSONValue,
) -> list[JSONValue] | tuple[JSONValue, ...]:
    """Coerce a raw frontmatter value into a flat sequence for string validation.

    Args:
        value: Raw JSON-compatible metadata value.

    Returns:
        Sequence of candidate items to normalize.

    Raises:
        ValueError: If `value` is not a string/sequence/null or is a serialized collection literal.
    """
    if value is None:
        return []
    if isinstance(value, list | tuple):
        if any(
            isinstance(item, str)
            and _looks_like_collection_representation(item.strip())
            for item in value
        ):
            raise ValueError(
                "string collection must not be a serialized collection literal"
            )
        return value
    if not isinstance(value, str):
        raise ValueError("string collection must be a string, list, tuple, or null")
    stripped = value.strip()
    if not stripped:
        return []
    if _looks_like_collection_representation(stripped):
        raise ValueError(
            "string collection must not be a serialized collection literal"
        )
    return [stripped]


def _looks_like_collection_representation(value: str) -> bool:
    """Return whether a string looks like a serialized Python collection literal.

    Args:
        value: Trimmed string candidate to inspect.

    Returns:
        True when the string is bracketed like a tuple, list, set, or dict repr.
    """
    if value.startswith("(") and value.endswith(")"):
        return True
    if value.startswith("[") and value.endswith("]"):
        return True
    if value.startswith("{") and value.endswith("}"):
        return True
    return value.startswith(("set(", "frozenset(")) and value.endswith(")")
