"""Embedding persistence and diagnostics for Obsidian Context recall."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import (
    Select,
    String,
    and_,
    case,
    cast as sql_cast,
    column,
    func,
    or_,
    select,
    update,
    values,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.memory.domain.contracts.context_contracts import ContextChunkEmbeddingUpdate
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextEmbeddingSourceStatus,
)
from app.memory.domain.event_enum.context_enums import (
    RagHealthState,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    chunk_record_from_obsidian_row,
    raw_obsidian_chunk_id,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _default_recall_visibility_conditions,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.shared.serialization.orjson_codec import loads_json
from app.shared.types.extra_types import JSONObject

_JSON_OBJECT_ADAPTER = TypeAdapter(JSONObject)
_EMBEDDING_UPDATE_BATCH_SIZE = 200


def _current_embedding_condition(
    fingerprint_key: str,
) -> ColumnElement[bool]:
    """Return the single current-embedding predicate for indexed Obsidian chunks.

    Args:
        fingerprint_key: Current embedding generation fingerprint key.

    Returns:
        SQL predicate matching chunks embedded with the active fingerprint.
    """
    return and_(
        ObsidianChunkORM.embedding.is_not(None),
        ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
    )


def _stale_embedding_condition(
    fingerprint_key: str,
) -> ColumnElement[bool]:
    """Return the single stale-embedding predicate for indexed Obsidian chunks.

    Args:
        fingerprint_key: Current embedding generation fingerprint key.

    Returns:
        SQL predicate matching chunks missing or mismatched with the active fingerprint.
    """
    return or_(
        ObsidianChunkORM.embedding.is_(None),
        ObsidianChunkORM.embedding_fingerprint_key.is_(None),
        ObsidianChunkORM.embedding_fingerprint_key != fingerprint_key,
    )


def _fingerprint_branch(
    condition: ColumnElement[bool],
) -> Select[tuple[str]]:
    """Build one B-tree indexable embedding-fingerprint existence branch.

    Args:
        condition: Indexable SQL predicate on ``embedding_fingerprint_key``.

    Returns:
        Bounded ``LIMIT 1`` chunk id query filtered by default recall visibility.
    """
    return (
        select(ObsidianChunkORM.id)
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .where(*_default_recall_visibility_conditions())
        .where(condition)
        .where(func.length(func.trim(ObsidianChunkORM.text)) > 0)
        .limit(1)
    )


class ObsidianContextEmbeddingStore:
    """Manage embeddings for indexed Obsidian Context chunks."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize the shared async database session.

        Args:
            session: Active async database session.
        """
        self._session = session

    async def chunks_missing_embeddings(
        self,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
        limit: int,
        force: bool = False,
        note_ids: Sequence[str] | None = None,
    ) -> list[ContextChunkRecord]:
        """Return indexed Obsidian chunks missing current embedding metadata.

        Args:
            model_name: Current embedding model name.
            dimensions: Current embedding dimensions.
            fingerprint_key: Current embedding generation fingerprint key.
            limit: Maximum chunks to scan.
            force: Whether to rebuild existing embeddings even if metadata matches.
            note_ids: Optional compile-driven note restriction.

        Returns:
            Obsidian chunks mapped into Context RAG chunk read models.
        """
        del model_name, dimensions
        statement = (
            select(ObsidianChunkORM, ObsidianFileORM.title)
            .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
            .where(*_default_recall_visibility_conditions())
            .where(func.length(func.trim(ObsidianChunkORM.text)) > 0)
        )
        if note_ids is not None:
            statement = statement.where(ObsidianChunkORM.note_id.in_(note_ids))
        statement = statement.limit(limit)
        if not force:
            statement = statement.where(_stale_embedding_condition(fingerprint_key))
        statement = statement.order_by(
            case(
                (_current_embedding_condition(fingerprint_key), 1),
                else_=0,
            ).asc(),
            ObsidianChunkORM.embedding_indexed_at.asc().nulls_first(),
            ObsidianChunkORM.created_at.asc(),
        )
        rows = await self._session.execute(statement)
        return [
            chunk_record_from_obsidian_row(chunk, title=title)
            for chunk, title in rows.all()
        ]

    async def embedding_index_status(
        self,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
    ) -> RagHealthState:
        """Return whether indexed Obsidian chunks allow active vector recall.

        Vector recall requires ``REINDEX_REQUIRED`` when any visible non-empty chunk
        carries an incompatible non-null fingerprint, or when visible chunks exist
        with zero chunks matching ``fingerprint_key``. Newly written pending chunks
        (``embedding_fingerprint_key IS NULL``) alongside existing matching chunks
        keep the active vector index ``HEALTHY`` while background embedding runs.

        Args:
            model_name: Current embedding model name.
            dimensions: Current embedding dimensions.
            fingerprint_key: Current embedding generation fingerprint key.

        Returns:
            ``HEALTHY`` when active vector recall is safe, otherwise ``REINDEX_REQUIRED``.
        """
        del model_name, dimensions
        has_incompatible = or_(
            _fingerprint_branch(
                ObsidianChunkORM.embedding_fingerprint_key < fingerprint_key
            ).exists(),
            _fingerprint_branch(
                ObsidianChunkORM.embedding_fingerprint_key > fingerprint_key
            ).exists(),
        )
        has_current = _fingerprint_branch(
            ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key
        ).exists()
        has_missing = _fingerprint_branch(
            ObsidianChunkORM.embedding_fingerprint_key.is_(None)
        ).exists()
        status_value = await self._session.scalar(
            select(
                case(
                    (has_incompatible, RagHealthState.REINDEX_REQUIRED.value),
                    (has_current, RagHealthState.HEALTHY.value),
                    (has_missing, RagHealthState.REINDEX_REQUIRED.value),
                    else_=RagHealthState.HEALTHY.value,
                )
            )
        )
        if status_value == RagHealthState.REINDEX_REQUIRED.value:
            return RagHealthState.REINDEX_REQUIRED
        return RagHealthState.HEALTHY

    async def embedding_source_status(
        self,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
        current_fingerprint: JSONObject,
    ) -> ContextEmbeddingSourceStatus:
        """Return single-pass source-level Obsidian embedding fingerprint diagnostics.

        Args:
            model_name: Current embedding model name.
            dimensions: Current embedding dimensions.
            fingerprint_key: Current embedding generation fingerprint key.
            current_fingerprint: Current timestamp-free fingerprint payload.

        Returns:
            Obsidian source embedding diagnostics without vector column detoasting.
        """
        del model_name, dimensions
        row = (
            await self._session.execute(
                select(
                    func.count(ObsidianChunkORM.id),
                    func.count(ObsidianChunkORM.id).filter(
                        ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key
                    ),
                    func.count(ObsidianChunkORM.id).filter(
                        ObsidianChunkORM.embedding_fingerprint_key.is_(None)
                    ),
                    func.count(ObsidianChunkORM.id).filter(
                        and_(
                            ObsidianChunkORM.embedding_fingerprint_key.is_not(None),
                            ObsidianChunkORM.embedding_fingerprint_key
                            != fingerprint_key,
                        )
                    ),
                    func.array_agg(
                        func.distinct(ObsidianChunkORM.embedding_fingerprint_key)
                    ).filter(ObsidianChunkORM.embedding_fingerprint_key.is_not(None)),
                )
                .join(
                    ObsidianFileORM,
                    ObsidianFileORM.note_id == ObsidianChunkORM.note_id,
                )
                .where(
                    *_default_recall_visibility_conditions(),
                    func.length(func.trim(ObsidianChunkORM.text)) > 0,
                )
            )
        ).one()
        total = int(row[0] or 0)
        current = int(row[1] or 0)
        missing = int(row[2] or 0)
        incompatible = int(row[3] or 0)
        raw_keys: Sequence[str | None] = row[4] or ()
        stored_fingerprints = tuple(
            _decode_fingerprint_key(raw_key) or {"fingerprint_key": raw_key}
            for raw_key in raw_keys
            if raw_key is not None
        )
        stale = max(total - current, 0)
        requires_reindex = incompatible > 0 or (total > 0 and current == 0)
        return ContextEmbeddingSourceStatus(
            source_name="obsidian_vault",
            status=(
                RagHealthState.REINDEX_REQUIRED
                if requires_reindex
                else RagHealthState.HEALTHY
            ),
            total_rows=total,
            current_rows=current,
            stale_rows=stale,
            missing_rows=missing,
            current_fingerprint=current_fingerprint,
            stored_fingerprints=stored_fingerprints,
        )

    async def update_chunk_embeddings(
        self,
        updates: list[ContextChunkEmbeddingUpdate],
    ) -> int:
        """Persist embedding updates for indexed Obsidian chunks via batched SQL.

        Args:
            updates: Embedding updates keyed by prefixed Obsidian chunk id.

        Returns:
            Number of Obsidian chunks updated.
        """
        if not updates:
            return 0
        deduped_updates: dict[str, ContextChunkEmbeddingUpdate] = {}
        for item in updates:
            deduped_updates[raw_obsidian_chunk_id(item.chunk_id)] = item
        ordered_items = tuple(deduped_updates.items())
        updated = 0
        identity_map = self._session.sync_session.identity_map
        for offset in range(0, len(ordered_items), _EMBEDDING_UPDATE_BATCH_SIZE):
            batch = ordered_items[offset : offset + _EMBEDDING_UPDATE_BATCH_SIZE]
            batch_rows = [
                (
                    raw_id,
                    item.embedding,
                    item.embedding_fingerprint_key,
                    item.embedding_indexed_at,
                )
                for raw_id, item in batch
            ]
            payload_values = values(
                column("chunk_id", String(255)),
                column("embedding", ObsidianChunkORM.embedding.type),
                column("embedding_fingerprint_key", String(1024)),
                column(
                    "embedding_indexed_at",
                    ObsidianChunkORM.embedding_indexed_at.type,
                ),
                name="embedding_updates",
            ).data(batch_rows)
            statement = (
                update(ObsidianChunkORM)
                .where(ObsidianChunkORM.id == payload_values.c.chunk_id)
                .values(
                    embedding=sql_cast(
                        payload_values.c.embedding, ObsidianChunkORM.embedding.type
                    ),
                    embedding_fingerprint_key=payload_values.c.embedding_fingerprint_key,
                    embedding_indexed_at=sql_cast(
                        payload_values.c.embedding_indexed_at,
                        ObsidianChunkORM.embedding_indexed_at.type,
                    ),
                )
                .returning(ObsidianChunkORM.id)
                .execution_options(synchronize_session=False)
            )
            updated_ids = (await self._session.scalars(statement)).all()
            updated += len(updated_ids)
            for chunk_id in updated_ids:
                loaded = identity_map.get((ObsidianChunkORM, (chunk_id,), None))
                if loaded is not None:
                    self._session.expire(loaded)
        return updated


def _decode_fingerprint_key(raw_key: str) -> JSONObject | None:
    """Decode a canonical JSON embedding fingerprint key into its 7-key JSONObject.

    Args:
        raw_key: Non-null ``embedding_fingerprint_key`` text stored on an Obsidian chunk.

    Returns:
        Decoded ``JSONObject`` preserving ``document_input_format``, or ``None`` when
        the stored key is non-JSON or not a JSON object.
    """
    try:
        decoded = loads_json(raw_key)
        return _JSON_OBJECT_ADAPTER.validate_python(decoded)
    except ValidationError, ValueError:
        return None
