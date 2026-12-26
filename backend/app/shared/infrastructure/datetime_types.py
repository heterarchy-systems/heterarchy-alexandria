"""SQLAlchemy datetime types with backend-wide UTC invariants."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator[datetime]):
    """Persist and restore datetimes as timezone-aware UTC values.

    The persistence layer keeps UTC timezone metadata. This type also keeps the invariant at the
    persistence boundary: application code must bind aware datetimes, and values
    read back from the database are restored as UTC-aware datetimes.
    """

    impl = DateTime
    cache_ok = True

    def __init__(self) -> None:
        super().__init__(timezone=True)

    def process_bind_param(
        self,
        value: datetime | None,
        dialect: Dialect,
    ) -> datetime | None:
        """Normalize outbound values and reject naive application datetimes.

        Returns:
            UTC-aware datetime for storage, or None for nullable columns.
        """
        del dialect
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("UTCDateTime requires a timezone-aware datetime")
        return value.astimezone(UTC)

    def process_result_value(
        self,
        value: datetime | None,
        dialect: Dialect,
    ) -> datetime | None:
        """Restore inbound database values as UTC-aware datetimes.

        Returns:
            UTC-aware datetime, or None for nullable columns.
        """
        del dialect
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
