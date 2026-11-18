"""Pydantic pre-validation filters for partial JSON payload lists."""

from __future__ import annotations

from pydantic import BeforeValidator

from app.shared.types.extra_types import JSONValue


def filter_string_list_items(value: JSONValue) -> JSONValue:
    """Keep strings from JSON lists and pass other values to tuple validation."""
    if isinstance(value, list):
        return tuple(item for item in value if isinstance(item, str))
    return value


def filter_object_list_items(value: JSONValue) -> JSONValue:
    """Keep objects from JSON lists and pass other values to tuple validation."""
    if isinstance(value, list):
        return tuple(item for item in value if isinstance(item, dict))
    return value


STRING_LIST_ITEMS = BeforeValidator(filter_string_list_items)
OBJECT_LIST_ITEMS = BeforeValidator(filter_object_list_items)
