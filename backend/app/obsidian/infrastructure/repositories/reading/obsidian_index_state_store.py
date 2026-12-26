"""Read index state without mutating projection rows."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_state_repository import (
    IObsidianIndexStateRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)


class ObsidianIndexStateStore(IObsidianIndexStateRepository):
    """Read index state without mutating projection rows."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def count_by_status(self) -> tuple[int, int, int]:
        """Return indexed, stale, and error note counts."""
        rows = await self._session.execute(
            select(ObsidianFileORM.index_status, func.count()).group_by(
                ObsidianFileORM.index_status
            )
        )
        counts: dict[str, int] = dict(rows.all())
        return (
            counts.get(ObsidianIndexStatus.INDEXED.value, 0),
            counts.get(ObsidianIndexStatus.STALE.value, 0),
            counts.get(ObsidianIndexStatus.ERROR.value, 0),
        )
