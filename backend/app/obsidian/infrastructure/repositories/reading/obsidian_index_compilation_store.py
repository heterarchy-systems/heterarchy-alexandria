"""Read bounded previous-state inputs for native compilation."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianCompiledDocumentState,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_compilation_repository import (
    IObsidianIndexCompilationRepository,
    ObsidianIncrementalDocumentState,
    ObsidianStoredEdgeMetadata,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.shared.types.types_convert_utils import aware_utc_datetime


class ObsidianIndexCompilationStore(IObsidianIndexCompilationRepository):
    """Read bounded previous-state inputs for native compilation."""

    def __init__(self, session: AsyncSession) -> None:
        """Create the query store.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def list_indexed_note_identifiers(self) -> tuple[tuple[str, str], ...]:
        """Return every indexed note identity in the rebuildable projection.

        Returns:
            (note_id, relative_path) pairs for all indexed notes.
        """
        rows = await self._session.execute(
            select(ObsidianFileORM.note_id, ObsidianFileORM.relative_path)
        )
        return tuple((note_id, path) for note_id, path in rows.all())

    async def list_compiled_document_states(
        self,
    ) -> tuple[ObsidianCompiledDocumentState, ...]:
        """Return one batch-built previous compilation snapshot.

        Projects from ``list_incremental_document_states`` so compilation state
        queries have a single SQL authority.

        Returns:
            Deterministic previous compilation states for indexed notes.
        """
        states = await self.list_incremental_document_states()
        return tuple(
            ObsidianCompiledDocumentState(
                note_id=state.note_id,
                relative_path=state.relative_path,
                source_hash=state.source_hash,
                chunk_hashes=state.chunk_hashes,
                edge_ids=state.edge_ids,
            )
            for state in states
        )

    async def list_incremental_document_states(
        self,
    ) -> tuple[ObsidianIncrementalDocumentState, ...]:
        """Return compact persisted metadata for incremental unchanged-file skipping.

        Avoids loading note bodies, chunk texts, and embedding vectors while
        supplying all file stat, graph resolution, manifest identity, chunk hash,
        and stored edge metadata in three bounded queries.

        Returns:
            Incremental document states ordered by vault-relative path.
        """
        file_rows = (
            await self._session.execute(
                select(
                    ObsidianFileORM.note_id,
                    ObsidianFileORM.relative_path,
                    ObsidianFileORM.alexandria_type,
                    ObsidianFileORM.title,
                    ObsidianFileORM.status,
                    ObsidianFileORM.source_hash,
                    ObsidianFileORM.size_bytes,
                    ObsidianFileORM.modified_at,
                    ObsidianFileORM.indexed_at,
                    ObsidianFileORM.frontmatter_json,
                )
                .where(
                    ObsidianFileORM.index_status == ObsidianIndexStatus.INDEXED.value,
                    ObsidianFileORM.source_hash.is_not(None),
                )
                .order_by(ObsidianFileORM.relative_path)
            )
        ).all()
        chunk_rows = (
            await self._session.execute(
                select(
                    ObsidianChunkORM.note_id,
                    ObsidianChunkORM.content_hash,
                ).order_by(ObsidianChunkORM.note_id, ObsidianChunkORM.chunk_index)
            )
        ).all()
        edge_rows = (
            await self._session.execute(
                select(
                    ObsidianEdgeORM.source_note_id,
                    ObsidianEdgeORM.edge_id,
                    ObsidianEdgeORM.target_note_id,
                    ObsidianEdgeORM.target_path,
                    ObsidianEdgeORM.relation,
                    ObsidianEdgeORM.confidence,
                    ObsidianEdgeORM.source_kind,
                ).order_by(ObsidianEdgeORM.source_note_id, ObsidianEdgeORM.edge_id)
            )
        ).all()
        chunk_hashes_by_note: dict[str, list[str]] = {}
        for note_id, content_hash in chunk_rows:
            chunk_hashes_by_note.setdefault(note_id, []).append(content_hash)
        edge_ids_by_note: dict[str, list[str]] = {}
        edges_by_note: dict[str, list[ObsidianStoredEdgeMetadata]] = {}
        for (
            source_note_id,
            edge_id,
            target_note_id,
            target_path,
            relation,
            confidence,
            source_kind,
        ) in edge_rows:
            edge_ids_by_note.setdefault(source_note_id, []).append(edge_id)
            edges_by_note.setdefault(source_note_id, []).append(
                ObsidianStoredEdgeMetadata(
                    edge_id=edge_id,
                    source_note_id=source_note_id,
                    target_note_id=target_note_id,
                    target_path=target_path,
                    relation=relation,
                    confidence=confidence,
                    source_kind=source_kind,
                )
            )
        return tuple(
            ObsidianIncrementalDocumentState(
                note_id=note_id,
                relative_path=relative_path,
                alexandria_type=alexandria_type,
                title=title,
                status=status,
                source_hash=source_hash,
                size_bytes=size_bytes,
                modified_at=aware_utc_datetime(modified_at),
                indexed_at=aware_utc_datetime(indexed_at),
                frontmatter=dict(frontmatter_json),
                chunk_hashes=tuple(chunk_hashes_by_note.get(note_id, ())),
                edge_ids=tuple(edge_ids_by_note.get(note_id, ())),
                edges=tuple(edges_by_note.get(note_id, ())),
            )
            for (
                note_id,
                relative_path,
                alexandria_type,
                title,
                status,
                source_hash,
                size_bytes,
                modified_at,
                indexed_at,
                frontmatter_json,
            ) in file_rows
            if source_hash is not None
        )

    async def read_compiled_embedding_fingerprint_key(self) -> str | None:
        """Return the single persisted embedding generation across stored vectors.

        Missing vectors have a NULL fingerprint and are recovered independently
        by the bounded embedding-recovery path.  Only mixed non-NULL generations
        indicate a global embedding-policy mismatch for CompilePlan.

        Returns:
            Single embedding fingerprint key when uniform, otherwise None.
        """
        keys = tuple(
            (
                await self._session.execute(
                    select(ObsidianChunkORM.embedding_fingerprint_key)
                    .where(ObsidianChunkORM.embedding_fingerprint_key.is_not(None))
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        if len(keys) != 1:
            return None
        return keys[0]
