"""Pydantic model serialization helper module."""

from __future__ import annotations

from pydantic import BaseModel

from app.shared.serialization.orjson_codec import dumps_json
from app.shared.types.extra_types import JSONObject


def schema_payload(
    schema: BaseModel,
    exclude_none: bool = False,
) -> JSONObject:
    """Serialize a schema to a JSON object, optionally omitting ``None`` fields."""
    return schema.model_dump(
        mode="json",
        exclude_none=exclude_none,
    )


def dumps_model(model: BaseModel) -> bytes:
    """Serialize a Pydantic model to orjson bytes."""
    return dumps_json(model.model_dump())
