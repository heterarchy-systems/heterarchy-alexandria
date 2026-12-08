"""Durable archive store for maintenance DLQ retirement payloads."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.operations.infrastructure.maintenance_models import MaintenanceJobPayloadORM
from app.shared.types.extra_types import JSONValue


class MaintenanceJobPayloadStore:
    """Insert-if-absent and load durable maintenance DLQ archive payloads."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the store.

        Args:
            session: Request-scoped database session.
        """
        self._session = session

    async def load(self, payload_id: str) -> dict[str, JSONValue] | None:
        """Load one payload body by identifier.

        Args:
            payload_id: Stable payload identifier.

        Returns:
            The stored JSON body, or None when the payload is unknown.
        """
        row = await self._session.get(MaintenanceJobPayloadORM, payload_id)
        if row is None:
            return None
        return dict(row.body)

    async def save_if_absent(
        self, payload_id: str, kind: str, body: dict[str, JSONValue]
    ) -> bool:
        """Persist an immutable payload without replacing an existing winner.

        Args:
            payload_id: Stable archive identity.
            kind: Payload record kind.
            body: Validated JSON archive payload.

        Returns:
            True when inserted; False when a record with payload_id already exists.
        """
        inserted = await self._session.scalar(
            insert(MaintenanceJobPayloadORM)
            .values(
                payload_id=payload_id,
                kind=kind,
                body=body,
                created_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(
                index_elements=[MaintenanceJobPayloadORM.payload_id]
            )
            .returning(MaintenanceJobPayloadORM.payload_id)
        )
        await self._session.commit()
        return inserted is not None
