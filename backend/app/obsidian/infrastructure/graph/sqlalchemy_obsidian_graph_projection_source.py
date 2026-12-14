"""SQLAlchemy source adapter for the rebuildable Obsidian graph projection."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.entities.obsidian_note import ObsidianEdge, ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianEdgeSourceKind,
    ObsidianIndexStatus,
    ObsidianRelationType,
)
from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.shared.types.extra_types import JSONValue


class SqlAlchemyObsidianGraphProjectionSource(IObsidianGraphProjectionSourceRepository):
    """Read graph projection source rows without modifying PostgreSQL or Markdown."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the read-only projection source adapter.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def list_projection_notes(self) -> tuple[ObsidianNote, ...]:
        """Return lightweight projection source notes ordered by note identity.

        Returns:
            Typed note metadata rows carrying only fields used by projection compute.
        """
        rows = await self._session.execute(
            select(
                ObsidianFileORM.note_id,
                ObsidianFileORM.relative_path,
                ObsidianFileORM.alexandria_type,
                ObsidianFileORM.title,
                ObsidianFileORM.status,
                ObsidianFileORM.project,
                cast(ObsidianFileORM.frontmatter_json, JSONB)["aliases"],
                ObsidianFileORM.index_status,
                ObsidianFileORM.error_message,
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
                tags=(),
                project=project,
                source=None,
                content_hash="",
                frontmatter=_aliases_frontmatter(raw_aliases),
                body="",
                index_status=ObsidianIndexStatus(index_status),
                error_message=error_message,
                size_bytes=0,
                modified_at=modified_at,
                indexed_at=indexed_at,
            )
            for (
                note_id,
                relative_path,
                alexandria_type,
                title,
                status,
                project,
                raw_aliases,
                index_status,
                error_message,
                modified_at,
                indexed_at,
            ) in rows.all()
        )

    async def list_projection_edges(self) -> tuple[ObsidianEdge, ...]:
        """Return source edges ordered by stable edge identity without ORM hydration.

        Returns:
            Typed edge rows from the Obsidian graph cache.
        """
        rows = await self._session.execute(
            _edge_columns_select().order_by(ObsidianEdgeORM.edge_id)
        )
        return tuple(_edge_from_row(*row) for row in rows.all())

    async def list_projection_edges_for_source(
        self,
        source_note_id: str,
    ) -> tuple[ObsidianEdge, ...]:
        """Return outgoing source edges for one note identity using its index.

        Args:
            source_note_id: Stable source note identifier.

        Returns:
            Typed outgoing edge rows ordered by stable edge identity.
        """
        rows = await self._session.execute(
            _edge_columns_select()
            .where(ObsidianEdgeORM.source_note_id == source_note_id)
            .order_by(ObsidianEdgeORM.edge_id)
        )
        return tuple(_edge_from_row(*row) for row in rows.all())


def _aliases_frontmatter(raw_aliases: JSONValue) -> dict[str, JSONValue]:
    """Wrap extracted frontmatter aliases only when present.

    Args:
        raw_aliases: Decoded JSONB ``aliases`` field value, or None.

    Returns:
        Minimal frontmatter mapping containing aliases when non-null.
    """
    if raw_aliases is None:
        return {}
    return {"aliases": raw_aliases}


def _edge_columns_select():
    """Build the raw column select joining edge rows to source note paths.

    Returns:
        SQLAlchemy select expression over raw projection edge columns.
    """
    return select(
        ObsidianEdgeORM.edge_id,
        ObsidianEdgeORM.source_note_id,
        ObsidianFileORM.relative_path,
        ObsidianEdgeORM.target_note_id,
        ObsidianEdgeORM.target_path,
        ObsidianEdgeORM.relation,
        ObsidianEdgeORM.confidence,
        ObsidianEdgeORM.source_kind,
        ObsidianEdgeORM.indexed_at,
    ).join(
        ObsidianFileORM,
        ObsidianFileORM.note_id == ObsidianEdgeORM.source_note_id,
    )


def _edge_from_row(
    edge_id: str,
    source_note_id: str,
    source_path: str,
    target_note_id: str | None,
    target_path: str,
    relation: str,
    confidence: float,
    source_kind: str,
    indexed_at: datetime,
) -> ObsidianEdge:
    """Map one raw SQL edge row tuple to an immutable ObsidianEdge.

    Args:
        edge_id: Stable edge identifier.
        source_note_id: Source note identifier.
        source_path: Source note vault-relative path.
        target_note_id: Optional resolved target note identifier.
        target_path: Target path or unresolved link target.
        relation: Persisted relation enum value.
        confidence: Edge confidence score.
        source_kind: Persisted edge provenance enum value.
        indexed_at: Timestamp when the edge row was indexed.

    Returns:
        Typed immutable ObsidianEdge domain value.
    """
    return ObsidianEdge(
        edge_id=edge_id,
        source_note_id=source_note_id,
        source_path=source_path,
        target_note_id=target_note_id,
        target_path=target_path,
        relation=ObsidianRelationType(relation),
        confidence=confidence,
        source_kind=ObsidianEdgeSourceKind(source_kind),
        indexed_at=indexed_at,
    )
