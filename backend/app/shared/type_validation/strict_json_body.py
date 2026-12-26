"""Strict JSON-mode validation for FastAPI request bodies."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BeforeValidator, TypeAdapter, ValidationError

from app.shared.schemas.common_schemas import StrictRootSchemaModel, StrictSchemaModel
from app.shared.serialization.orjson_codec import dumps_strict_json
from app.shared.types.extra_types import JSONValue

_JSON_VALUE_ADAPTER = TypeAdapter(JSONValue)


def type_adapter_json_body[SchemaT](
    adapter: TypeAdapter[SchemaT],
) -> Callable[[Request], Awaitable[SchemaT]]:
    """Build a FastAPI dependency validating union schemas in strict JSON mode."""

    async def dependency(request: Request) -> SchemaT:
        """Validate the raw FastAPI request body via the supplied TypeAdapter."""
        try:
            return adapter.validate_json(await request.body())
        except ValidationError as exc:
            errors = exc.errors()
            for error in errors:
                error["loc"] = ("body", *error["loc"])
            raise RequestValidationError(errors) from exc

    return dependency


def model_validate_json_body[SchemaT: StrictSchemaModel](
    schema_type: type[SchemaT],
) -> Callable[[Request], Awaitable[SchemaT]]:
    """Build a FastAPI dependency that preserves Pydantic JSON-mode semantics."""

    return type_adapter_json_body(TypeAdapter(schema_type))


def json_mode_body[SchemaT: StrictSchemaModel | StrictRootSchemaModel[object]](
    schema_type: type[SchemaT],
) -> BeforeValidator:
    """Validate a decoded FastAPI body with Pydantic JSON-mode semantics.

    FastAPI only publishes a request body schema when a route parameter is a
    model body.  This metadata keeps that public contract while round-tripping
    the framework-decoded value through the same JSON mode used by the existing
    raw-body dependency.  The recursive JSON adapter is the only intentionally
    opaque framework boundary; the value is narrowed before serialization and
    schema validation.
    """

    def validate(value: object) -> SchemaT:
        """Validate one framework-decoded request body.

        Raises:
            ValueError: If `value` is not JSON-serializable or fails schema validation.
        """
        if isinstance(value, schema_type):
            return value
        json_value = _JSON_VALUE_ADAPTER.validate_python(value)
        try:
            encoded = dumps_strict_json(json_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "request body must contain JSON-compatible values"
            ) from exc
        return schema_type.model_validate_json(encoded)

    return BeforeValidator(validate)
