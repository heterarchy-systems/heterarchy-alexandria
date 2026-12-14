"""SQLAlchemy source adapter for the rebuildable Obsidian graph projection."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.entities.obsidian_note import ObsidianEdge, ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    edge_from_model,
)


class SqlAlchemyObsidianGraphProjectionSource(IObsidianGraphProjectionSourceRepository):
    """Read graph projection source rows without modifying PostgreSQL or Markdown."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the read-only projection source adapter.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def list_projection_notes(self) -> tuple[ObsidianNote, ...]:
        """Return source notes ordered by stable note identity without body detoast.

        Returns:
            Typed note metadata rows from the Obsidian index with empty body text.
        """
        rows = await self._session.execute(
            select(
                ObsidianFileORM.note_id,
                ObsidianFileORM.relative_path,
                ObsidianFileORM.alexandria_type,
                ObsidianFileORM.title,
                ObsidianFileORM.status,
                ObsidianFileORM.tags,
                ObsidianFileORM.project,
                ObsidianFileORM.source,
                ObsidianFileORM.content_hash,
                ObsidianFileORM.source_hash,
                ObsidianFileORM.frontmatter_json,
                ObsidianFileORM.index_status,
                ObsidianFileORM.error_message,
                ObsidianFileORM.size_bytes,
                ObsidianFileORM.modified_at,
                ObsidianFileORM.indexed_at,
            ).order_by(ObsidianFileORM.note_id)
        )
        return tuple(
            ObsidianNote(
                note_id=note_id,
                relative_path=relative_path,
                alexandria_type=AlexandriaNoteType(alexandria_type),
                title=title,
                status=status,
                tags=tuple(tags),
                project=project,
                source=source,
                content_hash=content_hash,
                frontmatter=frontmatter_json,
                body="",
                index_status=ObsidianIndexStatus(index_status),
                error_message=error_message,
                size_bytes=size_bytes,
                modified_at=modified_at,
                indexed_at=indexed_at,
                source_hash=source_hash,
            )
            for (
                note_id,
                relative_path,
                alexandria_type,
                title,
                status,
                tags,
                project,
                source,
                content_hash,
                source_hash,
                frontmatter_json,
                index_status,
                error_message,
                size_bytes,
                modified_at,
                indexed_at,
            ) in rows.all()
        )

    async def list_projection_edges(self) -> tuple[ObsidianEdge, ...]:
        """Return source edges ordered by stable edge identity.

        Returns:
            Typed edge rows from the Obsidian graph cache.
        """
        rows = await self._session.execute(
            select(ObsidianEdgeORM, ObsidianFileORM.relative_path)
            .join(
                ObsidianFileORM,
                ObsidianFileORM.note_id == ObsidianEdgeORM.source_note_id,
            )
            .order_by(ObsidianEdgeORM.edge_id)
        )
        return tuple(
            edge_from_model(model, source_path=source_path)
            for model, source_path in rows.all()
        )
