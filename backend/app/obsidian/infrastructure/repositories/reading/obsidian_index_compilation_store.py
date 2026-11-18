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
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianEdgeORM,
    ObsidianFileORM,
)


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

        Files, chunk hashes, and edge ids are loaded in three bounded queries so
        vault reindex can supply Rust with real previous state without an N+1
        read per note.
        """
        file_rows = (
            await self._session.execute(
                select(
                    ObsidianFileORM.note_id,
                    ObsidianFileORM.relative_path,
                    ObsidianFileORM.source_hash,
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
                ).order_by(ObsidianEdgeORM.source_note_id, ObsidianEdgeORM.edge_id)
            )
        ).all()
        chunk_hashes_by_note: dict[str, list[str]] = {}
        for note_id, content_hash in chunk_rows:
            chunk_hashes_by_note.setdefault(note_id, []).append(content_hash)
        edge_ids_by_note: dict[str, list[str]] = {}
        for note_id, edge_id in edge_rows:
            edge_ids_by_note.setdefault(note_id, []).append(edge_id)
        return tuple(
            ObsidianCompiledDocumentState(
                note_id=note_id,
                relative_path=relative_path,
                source_hash=source_hash,
                chunk_hashes=tuple(chunk_hashes_by_note.get(note_id, ())),
                edge_ids=tuple(edge_ids_by_note.get(note_id, ())),
            )
            for note_id, relative_path, source_hash in file_rows
        )

    async def read_compiled_embedding_fingerprint_key(self) -> str | None:
        """Return the single persisted embedding generation across stored vectors.

        Missing vectors have a NULL fingerprint and are recovered independently
        by the bounded embedding-recovery path.  Only mixed non-NULL generations
        indicate a global embedding-policy mismatch for CompilePlan.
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
