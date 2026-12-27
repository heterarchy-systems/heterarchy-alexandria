"""Strict JSON-mode tool argument validation tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

import pytest
from pydantic import TypeAdapter, ValidationError

from app.shared.schemas.common_schemas import StrictSchemaModel
from app.shared.schemas.datetime_schemas import AwareTimestamp
from app.shared.type_validation.strict_json_arg import json_mode_arg


class SampleModel(StrictSchemaModel):
    """Sample strict schema used to verify json_mode_arg behavior."""

    count: int
    score: float
    timestamp: AwareTimestamp


_SAMPLE_ARG_ADAPTER = TypeAdapter(
    Annotated[SampleModel, json_mode_arg(SampleModel)],
)


@pytest.mark.parametrize(
    "invalid_payload",
    [
        {
            "count": 1,
            "score": 1.0,
            "timestamp": datetime(2026, 5, 20, 10, 30, tzinfo=UTC),
        },
        {
            "count": 1 << 64,
            "score": 1.0,
            "timestamp": "2026-05-20T10:30:00Z",
        },
        {
            "count": 1,
            "score": float("nan"),
            "timestamp": "2026-05-20T10:30:00Z",
        },
    ],
)
def test_json_mode_arg_converts_non_json_values_into_validation_error(
    invalid_payload: dict[str, object],
) -> None:
    """Non-JSON Python values raise ValidationError instead of uncaught TypeError."""
    with pytest.raises(
        ValidationError,
        match="argument must contain JSON-compatible values",
    ):
        _SAMPLE_ARG_ADAPTER.validate_python(invalid_payload)
