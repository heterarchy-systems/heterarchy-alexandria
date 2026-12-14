"""SQLAlchemy source adapter for the rebuildable Obsidian graph projection."""

from __future__ import annotations

from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.repositories.obsidian_graph_projection_source_repository import (
    IObsidianGraphProjectionSourceRepository,
    ObsidianGraphProjectionSourceEdge,
    ObsidianGraphProjectionSourceNote,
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

    async def list_projection_notes(
        self,
    ) -> tuple[ObsidianGraphProjectionSourceNote, ...]:
        """Return wire-ready projection source notes ordered by note identity.

        Returns:
            Lightweight note metadata rows carrying only fields used by projection compute.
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
            ).order_by(ObsidianFileORM.note_id)
        )
        notes: tuple[ObsidianGraphProjectionSourceNote, ...] = tuple(
            {
                "note_id": note_id,
                "relative_path": relative_path,
                "alexandria_type": alexandria_type,
                "title": title,
                "status": status,
                "project": project,
                "aliases": []
                if raw_aliases is None
                else _normalize_aliases(raw_aliases),
                "index_status": index_status,
            }
            for (
                note_id,
                relative_path,
                alexandria_type,
                title,
                status,
                project,
                raw_aliases,
                index_status,
            ) in rows.all()
        )
        return notes

    async def list_projection_edges(
        self,
    ) -> tuple[ObsidianGraphProjectionSourceEdge, ...]:
        """Return wire-ready source edges ordered by stable edge identity.

        Returns:
            Lightweight edge rows from the Obsidian graph cache.
        """
        rows = await self._session.execute(
            select(
                ObsidianEdgeORM.edge_id,
                ObsidianEdgeORM.source_note_id,
                ObsidianFileORM.relative_path,
                ObsidianEdgeORM.target_note_id,
                ObsidianEdgeORM.target_path,
                ObsidianEdgeORM.relation,
                ObsidianEdgeORM.confidence,
                ObsidianEdgeORM.source_kind,
            )
            .join(
                ObsidianFileORM,
                ObsidianFileORM.note_id == ObsidianEdgeORM.source_note_id,
            )
            .order_by(ObsidianEdgeORM.edge_id)
        )
        edges: tuple[ObsidianGraphProjectionSourceEdge, ...] = tuple(
            {
                "edge_id": edge_id,
                "source_note_id": source_note_id,
                "source_path": source_path,
                "target_note_id": target_note_id,
                "target_path": target_path,
                "relation": relation,
                "confidence": confidence,
                "source_kind": source_kind,
            }
            for (
                edge_id,
                source_note_id,
                source_path,
                target_note_id,
                target_path,
                relation,
                confidence,
                source_kind,
            ) in rows.all()
        )
        return edges


def _normalize_aliases(raw_aliases: JSONValue) -> list[str]:
    """Normalize extracted frontmatter aliases into stripped non-empty strings.

    Args:
        raw_aliases: Decoded JSONB ``aliases`` field value.

    Returns:
        Stripped non-empty alias strings in declaration order.
    """
    if isinstance(raw_aliases, list):
        return [
            alias.strip()
            for alias in raw_aliases
            if isinstance(alias, str) and alias.strip()
        ]
    if isinstance(raw_aliases, str):
        normalized = raw_aliases.strip()
        return [normalized] if normalized else []
    return []
