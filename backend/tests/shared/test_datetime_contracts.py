"""Shared datetime validation and PostgreSQL UTC persistence contracts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.shared.infrastructure.datetime_types import UTCDateTime
from app.shared.schemas.common_schemas import StrictSchemaModel
from app.shared.schemas.datetime_schemas import AwareTimestamp


class _TimestampBoundary(StrictSchemaModel):
    timestamp: AwareTimestamp


def test_aware_timestamp_enforces_timezone_aware_iso_strings() -> None:
    """Public datetime fields accept aware ISO-8601 and reject naive or numeric values."""
    parsed = _TimestampBoundary.model_validate_json(
        b'{"timestamp":"2026-05-20T10:30:00Z"}'
    )
    assert parsed.timestamp == datetime(2026, 5, 20, 10, 30, tzinfo=UTC)

    with pytest.raises(ValidationError, match="timezone"):
        _TimestampBoundary.model_validate_json(b'{"timestamp":"2026-05-20T10:30:00"}')
    with pytest.raises(ValidationError, match="ISO-8601"):
        _TimestampBoundary.model_validate_json(b'{"timestamp":123}')


def test_utc_datetime_normalizes_aware_values_and_rejects_naive_inputs() -> None:
    """PostgreSQL UTCDateTime normalizes offset-aware timestamps and rejects naive ones."""
    value = datetime(2026, 5, 20, 9, 30, tzinfo=timezone(timedelta(hours=9)))
    stored = UTCDateTime().process_bind_param(value, postgresql.dialect())
    restored = UTCDateTime().process_result_value(stored, postgresql.dialect())

    assert stored == datetime(2026, 5, 20, 0, 30, tzinfo=UTC)
    assert restored == datetime(2026, 5, 20, 0, 30, tzinfo=UTC)
    assert restored is not None and restored.tzinfo is UTC

    with pytest.raises(ValueError, match="timezone-aware"):
        UTCDateTime().process_bind_param(
            datetime(2026, 5, 20, 9, 30), postgresql.dialect()
        )
