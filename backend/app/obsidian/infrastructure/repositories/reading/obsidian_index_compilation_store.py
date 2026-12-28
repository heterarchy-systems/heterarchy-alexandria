"""Read incremental vault metadata and load full baselines only for changed documents."""

from itertools import batched

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.event_enum.obsidian_enums import ObsidianIndexStatus
from app.obsidian.domain.repositories.index.obsidian_index_compilation_repository import (
    IObsidianIndexCompilationRepository,
    ObsidianCompilationDetails,
    ObsidianIncrementalDocumentState,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.shared.types.types_convert_utils import aware_utc_datetime


class ObsidianIndexCompilationStore(IObsidianIndexCompilationRepository):
    """Read the previous source state within the caller's index maintenance lease."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_incremental_document_states(
        self,
    ) -> tuple[ObsidianIncrementalDocumentState, ...]:
        """Read one row per indexed document without materializing chunks or edges."""
        note = ObsidianFileORM
        has_chunks = (
            select(ObsidianChunkORM.id)
            .where(ObsidianChunkORM.note_id == note.note_id)
            .exists()
        )
        rows = await self._session.execute(
            select(
                note.note_id,
                note.relative_path,
                note.alexandria_type,
                note.title,
                note.source_hash,
                note.size_bytes,
                note.modified_at,
                note.indexed_at,
                note.frontmatter_json,
                has_chunks,
            )
            .where(
                note.index_status == ObsidianIndexStatus.INDEXED.value,
                note.source_hash.is_not(None),
            )
            .order_by(note.relative_path)
        )
        return tuple(
            ObsidianIncrementalDocumentState(
                note_id=note_id,
                relative_path=path,
                alexandria_type=kind,
                title=title,
                source_hash=digest,
                size_bytes=size,
                modified_at=aware_utc_datetime(modified),
                indexed_at=aware_utc_datetime(indexed),
                frontmatter=frontmatter,
                has_chunks=populated,
            )
            for note_id, path, kind, title, digest, size, modified, indexed, frontmatter, populated in rows
            if digest is not None
        )

    async def compilation_details(
        self, note_ids: tuple[str, ...]
    ) -> dict[str, ObsidianCompilationDetails]:
        """Load exact ordered baselines for reparsed notes or a model change."""
        chunk, edge = ObsidianChunkORM, ObsidianEdgeORM
        details: dict[str, ObsidianCompilationDetails] = {}
        for ids in batched(note_ids, 1000, strict=False):
            hashes: dict[str, list[str]] = {}
            edges: dict[str, list[str]] = {}
            chunks = await self._session.execute(
                select(chunk.note_id, chunk.content_hash)
                .where(chunk.note_id.in_(ids))
                .order_by(chunk.note_id, chunk.chunk_index)
            )
            for note_id, digest in chunks:
                hashes.setdefault(note_id, []).append(digest)
            links = await self._session.execute(
                select(edge.source_note_id, edge.edge_id)
                .where(edge.source_note_id.in_(ids))
                .order_by(edge.source_note_id, edge.edge_id)
            )
            for source, edge_id in links:
                edges.setdefault(source, []).append(edge_id)
            for note_id in ids:
                details[note_id] = ObsidianCompilationDetails(
                    chunk_hashes=tuple(hashes.get(note_id, ())),
                    edge_ids=tuple(edges.get(note_id, ())),
                )
        return details

    async def read_compiled_embedding_fingerprint_key(self) -> str | None:
        """Use both ends of the active-key index to detect a missing or mixed model."""
        key = ObsidianChunkORM.embedding_fingerprint_key
        first, last = (
            await self._session.execute(
                select(func.min(key), func.max(key)).where(
                    ObsidianChunkORM.token_count > 0
                )
            )
        ).one()
        return first if first == last else None
