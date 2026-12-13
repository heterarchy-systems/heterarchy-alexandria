"""Embedding persistence and diagnostics for Obsidian Context recall."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import (
    Boolean,
    Integer,
    Select,
    String,
    and_,
    case,
    cast as sql_cast,
    column,
    func,
    or_,
    select,
    union_all,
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
    model_name: str,
    dimensions: int,
    fingerprint_key: str,
) -> ColumnElement[bool]:
    """Return the single current-embedding predicate for indexed Obsidian chunks."""
    return and_(
        ObsidianChunkORM.embedding.is_not(None),
        ObsidianChunkORM.embedding_model == model_name,
        ObsidianChunkORM.embedding_dimensions == dimensions,
        ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
    )


def _stale_embedding_condition(
    model_name: str,
    dimensions: int,
    fingerprint_key: str,
) -> ColumnElement[bool]:
    """Return the single stale-embedding predicate for indexed Obsidian chunks."""
    return or_(
        ObsidianChunkORM.embedding.is_(None),
        ObsidianChunkORM.embedding_model != model_name,
        ObsidianChunkORM.embedding_dimensions != dimensions,
        ObsidianChunkORM.embedding_fingerprint_key.is_(None),
        ObsidianChunkORM.embedding_fingerprint_key != fingerprint_key,
    )


def _stale_embedding_branch(
    condition: ColumnElement[bool],
) -> Select[tuple[str]]:
    """Build one B-tree indexable stale-embedding existence branch."""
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
            statement = statement.where(
                _stale_embedding_condition(model_name, dimensions, fingerprint_key)
            )
        statement = statement.order_by(
            case(
                (
                    _current_embedding_condition(
                        model_name, dimensions, fingerprint_key
                    ),
                    1,
                ),
                else_=0,
            ).asc(),
            ObsidianChunkORM.embedding_indexed_at.asc().nulls_first(),
            ObsidianChunkORM.created_at.asc(),
        )
        rows = await self._session.execute(statement)
        chunks = [
            chunk_record_from_obsidian_row(chunk, title=title)
            for chunk, title in rows.all()
        ]
        return chunks

    async def embedding_index_status(
        self,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
    ) -> RagHealthState:
        """Return whether indexed Obsidian chunks match the current fingerprint.

        Args:
            model_name: Current embedding model name.
            dimensions: Current embedding dimensions.
            fingerprint_key: Current embedding generation fingerprint key.

        Returns:
            HEALTHY when chunks match, otherwise REINDEX_REQUIRED.
        """
        unioned = union_all(
            _stale_embedding_branch(
                ObsidianChunkORM.embedding_fingerprint_key.is_(None)
            ),
            _stale_embedding_branch(
                ObsidianChunkORM.embedding_fingerprint_key < fingerprint_key
            ),
            _stale_embedding_branch(
                ObsidianChunkORM.embedding_fingerprint_key > fingerprint_key
            ),
            _stale_embedding_branch(
                and_(
                    ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
                    ObsidianChunkORM.embedding_model.is_(None),
                )
            ),
            _stale_embedding_branch(
                and_(
                    ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
                    ObsidianChunkORM.embedding_model < model_name,
                )
            ),
            _stale_embedding_branch(
                and_(
                    ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
                    ObsidianChunkORM.embedding_model > model_name,
                )
            ),
            _stale_embedding_branch(
                and_(
                    ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
                    ObsidianChunkORM.embedding_model == model_name,
                    ObsidianChunkORM.embedding_dimensions.is_(None),
                )
            ),
            _stale_embedding_branch(
                and_(
                    ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
                    ObsidianChunkORM.embedding_model == model_name,
                    ObsidianChunkORM.embedding_dimensions < dimensions,
                )
            ),
            _stale_embedding_branch(
                and_(
                    ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
                    ObsidianChunkORM.embedding_model == model_name,
                    ObsidianChunkORM.embedding_dimensions > dimensions,
                )
            ),
        ).subquery()
        stale_chunk_id = await self._session.scalar(select(unioned.c.id).limit(1))
        if stale_chunk_id is None:
            return RagHealthState.HEALTHY
        return RagHealthState.REINDEX_REQUIRED

    async def embedding_source_status(
        self,
        model_name: str,
        dimensions: int,
        fingerprint_key: str,
        current_fingerprint: JSONObject,
    ) -> ContextEmbeddingSourceStatus:
        """Return source-level Obsidian embedding fingerprint diagnostics.

        Args:
            model_name: Current embedding model name.
            dimensions: Current embedding dimensions.
            fingerprint_key: Current embedding generation fingerprint key.
            current_fingerprint: Current timestamp-free fingerprint payload.

        Returns:
            Obsidian source embedding diagnostics.
        """
        total_rows = await self._session.scalar(
            select(func.count(ObsidianChunkORM.id))
            .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
            .where(*_default_recall_visibility_conditions())
            .where(func.length(func.trim(ObsidianChunkORM.text)) > 0)
        )
        current_rows = await self._session.scalar(
            select(func.count(ObsidianChunkORM.id))
            .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
            .where(
                *_default_recall_visibility_conditions(),
                func.length(func.trim(ObsidianChunkORM.text)) > 0,
                _current_embedding_condition(model_name, dimensions, fingerprint_key),
            )
        )
        missing_rows = await self._session.scalar(
            select(func.count(ObsidianChunkORM.id))
            .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
            .where(
                *_default_recall_visibility_conditions(),
                func.length(func.trim(ObsidianChunkORM.text)) > 0,
                or_(
                    ObsidianChunkORM.embedding.is_(None),
                    ObsidianChunkORM.embedding_fingerprint_key.is_(None),
                ),
            )
        )
        fingerprint_keys = (
            await self._session.scalars(
                select(ObsidianChunkORM.embedding_fingerprint_key)
                .join(
                    ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id
                )
                .where(
                    *_default_recall_visibility_conditions(),
                    func.length(func.trim(ObsidianChunkORM.text)) > 0,
                    ObsidianChunkORM.embedding_fingerprint_key.is_not(None),
                )
                .distinct()
            )
        ).all()
        stored_fingerprints: list[JSONObject] = []
        non_json_keys: list[str] = []
        for raw_key in fingerprint_keys:
            if raw_key is None:
                continue
            decoded_fingerprint = _decode_fingerprint_key(raw_key)
            if decoded_fingerprint is not None:
                stored_fingerprints.append(decoded_fingerprint)
            else:
                non_json_keys.append(raw_key)
        if non_json_keys:
            fallback_rows = await self._session.execute(
                select(
                    ObsidianChunkORM.embedding_provider,
                    ObsidianChunkORM.embedding_model,
                    ObsidianChunkORM.embedding_provider_version,
                    ObsidianChunkORM.embedding_pooling_mode,
                    ObsidianChunkORM.embedding_normalize,
                    ObsidianChunkORM.embedding_dimensions,
                )
                .join(
                    ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id
                )
                .where(
                    *_default_recall_visibility_conditions(),
                    func.length(func.trim(ObsidianChunkORM.text)) > 0,
                    ObsidianChunkORM.embedding_fingerprint_key.in_(non_json_keys),
                )
                .distinct()
            )
            stored_fingerprints.extend(
                _fingerprint_payload(
                    provider=provider,
                    model=model,
                    provider_version=provider_version,
                    pooling_mode=pooling_mode,
                    normalize=normalize,
                    dimensions=stored_dimensions,
                )
                for (
                    provider,
                    model,
                    provider_version,
                    pooling_mode,
                    normalize,
                    stored_dimensions,
                ) in fallback_rows.all()
            )
        total = total_rows or 0
        current = current_rows or 0
        stale = max(total - current, 0)
        missing = missing_rows or 0
        return ContextEmbeddingSourceStatus(
            source_name="obsidian_vault",
            status=RagHealthState.HEALTHY
            if stale == 0
            else RagHealthState.REINDEX_REQUIRED,
            total_rows=total,
            current_rows=current,
            stale_rows=stale,
            missing_rows=missing,
            current_fingerprint=current_fingerprint,
            stored_fingerprints=tuple(stored_fingerprints),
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
                    item.embedding_model,
                    item.embedding_dimensions,
                    item.embedding_provider,
                    item.embedding_provider_version,
                    item.embedding_pooling_mode,
                    item.embedding_normalize,
                    item.embedding_fingerprint_key,
                    item.embedding_indexed_at,
                )
                for raw_id, item in batch
            ]
            payload_values = values(
                column("chunk_id", String(255)),
                column("embedding", ObsidianChunkORM.embedding.type),
                column("embedding_model", String(255)),
                column("embedding_dimensions", Integer),
                column("embedding_provider", String(64)),
                column("embedding_provider_version", String(128)),
                column("embedding_pooling_mode", String(128)),
                column("embedding_normalize", Boolean),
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
                    embedding_model=payload_values.c.embedding_model,
                    embedding_dimensions=sql_cast(
                        payload_values.c.embedding_dimensions, Integer
                    ),
                    embedding_provider=payload_values.c.embedding_provider,
                    embedding_provider_version=payload_values.c.embedding_provider_version,
                    embedding_pooling_mode=payload_values.c.embedding_pooling_mode,
                    embedding_normalize=sql_cast(
                        payload_values.c.embedding_normalize, Boolean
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


def _fingerprint_payload(
    provider: str | None,
    model: str | None,
    provider_version: str | None,
    pooling_mode: str | None,
    normalize: bool | None,
    dimensions: int | None,
) -> JSONObject:
    """Build a fallback 6-key fingerprint payload from legacy column metadata.

    Args:
        provider: Stored embedding provider identifier.
        model: Stored embedding model identifier.
        provider_version: Stored provider implementation version.
        pooling_mode: Stored vector pooling mode identifier.
        normalize: Whether stored vectors were L2-normalized.
        dimensions: Stored embedding vector dimension count.

    Returns:
        JSON-compatible fallback fingerprint metadata object.
    """
    return {
        "provider": provider,
        "model": model,
        "provider_version": provider_version,
        "pooling_mode": pooling_mode,
        "normalize": normalize,
        "dimensions": dimensions,
    }
