"""Obsidian index write-through and graph reconciliation store."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianNoteIndex,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index.obsidian_index_write_repository import (
    IObsidianIndexWriteRepository,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    note_from_model,
)
from app.obsidian.infrastructure.repositories.obsidian_index_row_cleanup import (
    discard_obsidian_note_index,
    get_obsidian_file_by_path,
)
from app.shared.exceptions.obsidian_exceptions import ObsidianIndexWriteError
from app.shared.infrastructure.identifiers import new_uuid
from app.shared.types.types_convert_utils import aware_utc_datetime


class ObsidianIndexWriteStore(IObsidianIndexWriteRepository):
    """Write note metadata, chunks, FTS rows, and graph edges atomically."""

    def __init__(
        self,
        session: AsyncSession,
    ) -> None:
        """Create the write store.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def upsert_note(self, payload: ObsidianNoteIndex) -> ObsidianNote:
        """Create or update one indexed note and its chunks.

        Args:
            payload: Indexed note payload.

        Returns:
            Persisted note entity.
        """
        try:
            async with self._session.begin_nested():
                return await self._upsert_note(payload)
        except SQLAlchemyError as exc:
            raise ObsidianIndexWriteError(
                f"failed to index Obsidian note: {payload.relative_path}"
            ) from exc

    async def _upsert_note(self, payload: ObsidianNoteIndex) -> ObsidianNote:
        """Execute upsert note.

        Args:
            payload: Validated payload for this operation.
        """
        now = datetime.now(UTC)
        path_model = await get_obsidian_file_by_path(
            session=self._session, relative_path=payload.relative_path
        )
        model = await self._session.get(entity=ObsidianFileORM, ident=payload.note_id)
        if path_model is not None and path_model.note_id != payload.note_id:
            await discard_obsidian_note_index(
                session=self._session, note_id=path_model.note_id
            )
            await self._session.delete(path_model)
            await self._session.flush()
        is_new_note = model is None
        if model is None:
            model = ObsidianFileORM(note_id=payload.note_id)
            self._session.add(model)
        model.relative_path = payload.relative_path
        model.alexandria_type = payload.alexandria_type.value
        model.title = payload.title
        model.status = payload.status
        model.tags = list(payload.tags)
        model.project = payload.project
        model.source = payload.source
        model.content_hash = payload.content_hash
        model.source_hash = payload.source_hash or payload.content_hash
        model.frontmatter_json = payload.frontmatter
        model.body = payload.body
        model.index_status = ObsidianIndexStatus.INDEXED.value
        model.error_message = None
        model.size_bytes = payload.size_bytes
        model.modified_at = aware_utc_datetime(payload.modified_at)
        model.indexed_at = now
        if is_new_note:
            await self._session.flush()
        await self._replace_chunks(payload=payload, now=now, is_new_note=is_new_note)
        await self._replace_edges(payload=payload, now=now)
        await self._session.flush()
        return note_from_model(model)

    async def mark_documents_stale(self, relative_paths: tuple[str, ...]) -> int:
        """Discard indexed notes removed from the canonical scan.

        Args:
            relative_paths: Paths removed per the compile plan.

        Returns:
            Number of note indexes discarded.
        """
        if not relative_paths:
            return 0
        rows = await self._session.execute(
            select(ObsidianFileORM).where(
                ObsidianFileORM.relative_path.in_(relative_paths)
            )
        )
        discarded = 0
        for model in rows.scalars().all():
            await discard_obsidian_note_index(
                session=self._session, note_id=model.note_id
            )
            await self._session.delete(model)
            discarded += 1
        await self._session.flush()
        return discarded

    async def _replace_chunks(
        self,
        payload: ObsidianNoteIndex,
        now: datetime,
        *,
        is_new_note: bool,
    ) -> None:
        """Diff and persist chunks while keeping unchanged chunk rows intact.

        Args:
            payload: Validated indexed note payload containing chunks.
            now: Shared UTC index timestamp for newly created chunks.
            is_new_note: Whether the parent file row has no prior indexed chunks.
        """
        existing_by_index: dict[int, tuple[str, str, str | None, int]] = {}
        stale_chunk_ids: list[str] = []
        if not is_new_note:
            with self._session.no_autoflush:
                existing_rows = (
                    await self._session.execute(
                        select(
                            ObsidianChunkORM.id,
                            ObsidianChunkORM.chunk_index,
                            ObsidianChunkORM.content_hash,
                            ObsidianChunkORM.heading_path,
                            ObsidianChunkORM.token_count,
                        ).where(ObsidianChunkORM.note_id == payload.note_id)
                    )
                ).all()
            for (
                chunk_id,
                chunk_index,
                content_hash,
                heading_path,
                token_count,
            ) in existing_rows:
                if chunk_index in existing_by_index:
                    stale_chunk_ids.append(chunk_id)
                else:
                    existing_by_index[chunk_index] = (
                        chunk_id,
                        content_hash,
                        heading_path,
                        token_count,
                    )

        handled_indexes: set[int] = set()
        new_chunk_models: list[ObsidianChunkORM] = []
        metadata_updates: list[tuple[str, str | None, int]] = []
        for chunk in payload.chunks:
            existing = existing_by_index.get(chunk.chunk_index)
            if existing is not None:
                handled_indexes.add(chunk.chunk_index)
                if existing[1] == chunk.content_hash:
                    if (
                        existing[2] != chunk.heading_path
                        or existing[3] != chunk.token_count
                    ):
                        metadata_updates.append(
                            (existing[0], chunk.heading_path, chunk.token_count)
                        )
                    continue
                stale_chunk_ids.append(existing[0])
            new_chunk_models.append(
                ObsidianChunkORM(
                    id=new_uuid(),
                    note_id=payload.note_id,
                    chunk_index=chunk.chunk_index,
                    heading_path=chunk.heading_path,
                    text=chunk.text,
                    token_count=chunk.token_count,
                    content_hash=chunk.content_hash,
                    created_at=now,
                )
            )
        for chunk_index, existing in existing_by_index.items():
            if chunk_index not in handled_indexes:
                stale_chunk_ids.append(existing[0])

        if stale_chunk_ids:
            await self._session.execute(
                delete(ObsidianChunkORM).where(ObsidianChunkORM.id.in_(stale_chunk_ids))
            )
        for chunk_id, heading_path, token_count in metadata_updates:
            await self._session.execute(
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == chunk_id)
                .values(heading_path=heading_path, token_count=token_count)
            )
        if new_chunk_models:
            self._session.add_all(new_chunk_models)

    async def _replace_edges(
        self,
        payload: ObsidianNoteIndex,
        now: datetime,
    ) -> None:
        """Replace outbound graph edges for one indexed note using batched target lookup.

        Args:
            payload: Validated indexed note payload containing outbound edges.
            now: Shared UTC index timestamp for the write transaction.
        """
        await self._session.execute(
            delete(ObsidianEdgeORM).where(
                ObsidianEdgeORM.source_note_id == payload.note_id
            )
        )
        unresolved_paths = tuple(
            dict.fromkeys(
                edge.target_path
                for edge in payload.edges
                if edge.target_note_id is None and edge.target_path
            )
        )
        resolved_note_ids_by_path: dict[str, str] = {}
        if unresolved_paths:
            rows = await self._session.execute(
                select(ObsidianFileORM.relative_path, ObsidianFileORM.note_id).where(
                    ObsidianFileORM.relative_path.in_(unresolved_paths)
                )
            )
            resolved_note_ids_by_path = dict(rows.tuples().all())
        edge_models: list[ObsidianEdgeORM] = []
        for edge in payload.edges:
            target_note_id = (
                edge.target_note_id
                if edge.target_note_id is not None
                else resolved_note_ids_by_path.get(edge.target_path)
            )
            edge_models.append(
                ObsidianEdgeORM(
                    edge_id=edge.edge_id,
                    source_note_id=edge.source_note_id,
                    target_note_id=target_note_id,
                    target_path=edge.target_path,
                    relation=edge.relation.value,
                    confidence=edge.confidence,
                    source_kind=edge.source_kind.value,
                    indexed_at=now,
                )
            )
        self._session.add_all(edge_models)
