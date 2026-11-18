"""Read index state without mutating projection rows."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_state_repository import (
    IObsidianIndexStateRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    note_from_model,
)


class ObsidianIndexStateStore(IObsidianIndexStateRepository):
    """Read index state without mutating projection rows."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the query store.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def count_by_status(self) -> tuple[int, int, int]:
        """Return indexed, stale, and error note counts.

        Returns:
            Tuple of indexed, stale, and error note counts.
        """
        rows = await self._session.execute(
            select(ObsidianFileORM.index_status, func.count()).group_by(
                ObsidianFileORM.index_status
            )
        )
        counts = {str(status): int(count) for status, count in rows.all()}
        return (
            counts.get(ObsidianIndexStatus.INDEXED.value, 0),
            counts.get(ObsidianIndexStatus.STALE.value, 0),
            counts.get(ObsidianIndexStatus.ERROR.value, 0),
        )

    async def list_indexed_notes(self) -> tuple[ObsidianNote, ...]:
        """Return all indexed managed notes in deterministic path and id order.

        Returns:
            Immutable indexed-note sequence suitable for one integrity scan.
        """
        rows = await self._session.execute(
            select(ObsidianFileORM)
            .where(ObsidianFileORM.index_status == ObsidianIndexStatus.INDEXED.value)
            .order_by(ObsidianFileORM.relative_path, ObsidianFileORM.note_id)
        )
        return tuple(note_from_model(model) for model in rows.scalars().all())

    async def projection_source_revision(self) -> str:
        """Return a cheap revision token for the current indexed-note source set.

        Returns:
            Deterministic revision token derived without hydrating note bodies.
        """
        row = (
            await self._session.execute(
                select(
                    func.count(ObsidianFileORM.note_id),
                    func.max(ObsidianFileORM.indexed_at),
                ).where(
                    ObsidianFileORM.index_status == ObsidianIndexStatus.INDEXED.value
                )
            )
        ).one()
        count, latest_indexed_at = row
        timestamp = (
            "none" if latest_indexed_at is None else latest_indexed_at.isoformat()
        )
        return f"obsidian-index:{int(count)}:{timestamp}"
