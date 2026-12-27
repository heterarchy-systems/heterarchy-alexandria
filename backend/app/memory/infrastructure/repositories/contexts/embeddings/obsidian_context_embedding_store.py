"""Embedding persistence and diagnostics for Obsidian Context recall."""

from __future__ import annotations

from itertools import batched

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import (
    ARRAY,
    REAL,
    Select,
    String,
    and_,
    case,
    cast as sql_cast,
    column,
    func,
    literal,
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
    obsidian_chunk_metadata_load_only,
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
from app.shared.types.embedding_types import (
    EMBEDDING_VECTOR_DIMENSIONS,
    normalize_embedding_vector,
)
from app.shared.types.extra_types import JSONObject

_JSON_OBJECT_ADAPTER = TypeAdapter(JSONObject)
_EMBEDDING_UPDATE_BATCH_SIZE = 200


def _current_embedding_condition(fingerprint_key: str) -> ColumnElement[bool]:
    return and_(
        ObsidianChunkORM.embedding.is_not(None),
        ObsidianChunkORM.embedding_fingerprint_key == fingerprint_key,
    )


def _missing_embedding_condition() -> ColumnElement[bool]:
    return or_(
        ObsidianChunkORM.embedding.is_(None),
        ObsidianChunkORM.embedding_fingerprint_key.is_(None),
    )


def _stale_embedding_condition(
    fingerprint_key: str,
) -> ColumnElement[bool]:
    """Return the single stale-embedding predicate for indexed Obsidian chunks.

    Returns:
        SQL predicate matching chunks missing or mismatched with the active fingerprint.
    """
    return or_(
        _missing_embedding_condition(),
        # Range comparisons can use the active fingerprint B-tree on either side.
        ObsidianChunkORM.embedding_fingerprint_key < fingerprint_key,
        ObsidianChunkORM.embedding_fingerprint_key > fingerprint_key,
    )


def _fingerprint_branch(
    condition: ColumnElement[bool],
) -> Select[str]:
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
        .where(ObsidianChunkORM.token_count > 0)
        .limit(1)
    )


class ObsidianContextEmbeddingStore:
    """Manage embeddings for indexed Obsidian Context chunks."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize the shared async database session."""
        self._session = session

    async def chunks_missing_embeddings(
        self,
        fingerprint_key: str,
        limit: int,
        force: bool = False,
    ) -> list[ContextChunkRecord]:
        """Return indexed Obsidian chunks missing current embedding metadata."""

        chunk = ObsidianChunkORM
        file = ObsidianFileORM
        # Rank narrow rows before fetching the text of the selected batch.
        priority = (
            case((_current_embedding_condition(fingerprint_key), 1), else_=0)
            if force
            else literal(0)
        )
        candidates = (
            select(
                chunk.id,
                file.title,
                chunk.embedding_indexed_at,
                chunk.created_at,
                priority.label("priority"),
            )
            .join(file, file.note_id == chunk.note_id)
            .where(*_default_recall_visibility_conditions(), chunk.token_count > 0)
        )
        if not force:
            candidates = candidates.where(_stale_embedding_condition(fingerprint_key))
        ranked = (
            candidates.order_by(
                "priority",
                chunk.embedding_indexed_at.asc().nulls_first(),
                chunk.created_at,
            )
            .limit(limit)
            .subquery()
        )
        statement = (
            select(chunk, ranked.c.title)
            .join(ranked, ranked.c.id == chunk.id)
            .options(obsidian_chunk_metadata_load_only())
            .order_by(
                ranked.c.priority,
                ranked.c.embedding_indexed_at.asc().nulls_first(),
                ranked.c.created_at,
            )
        )
        rows = await self._session.execute(statement)
        return [
            chunk_record_from_obsidian_row(chunk, title=title) for chunk, title in rows
        ]

    async def embedding_index_status(
        self,
        fingerprint_key: str,
    ) -> RagHealthState:
        """Return whether indexed Obsidian chunks allow active vector recall.

        Vector recall requires ``REINDEX_REQUIRED`` when any visible non-empty chunk
        carries an incompatible non-null fingerprint, or when visible chunks exist
        with zero chunks matching ``fingerprint_key``. Newly written pending chunks
        (missing vectors or fingerprints) alongside existing matching chunks
        keep the active vector index ``HEALTHY`` while background embedding runs.
        """

        has_incompatible = or_(
            _fingerprint_branch(
                ObsidianChunkORM.embedding_fingerprint_key < fingerprint_key
            ).exists(),
            _fingerprint_branch(
                ObsidianChunkORM.embedding_fingerprint_key > fingerprint_key
            ).exists(),
        )
        has_current = _fingerprint_branch(
            _current_embedding_condition(fingerprint_key)
        ).exists()
        has_missing = _fingerprint_branch(_missing_embedding_condition()).exists()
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
        fingerprint_key: str,
        current_fingerprint: JSONObject,
    ) -> ContextEmbeddingSourceStatus:
        """Return single-pass source-level Obsidian embedding fingerprint diagnostics."""

        grouped_rows = (
            await self._session.execute(
                select(
                    ObsidianChunkORM.embedding_fingerprint_key,
                    func.count(),
                    func.count().filter(ObsidianChunkORM.embedding.is_not(None)),
                )
                .join(
                    ObsidianFileORM,
                    ObsidianFileORM.note_id == ObsidianChunkORM.note_id,
                )
                .where(
                    *_default_recall_visibility_conditions(),
                    ObsidianChunkORM.token_count > 0,
                )
                .group_by(ObsidianChunkORM.embedding_fingerprint_key)
            )
        ).all()
        total = 0
        current = 0
        missing = 0
        incompatible = 0
        raw_keys: list[str] = []
        for raw_key, count, populated in grouped_rows:
            total += count
            if raw_key is None:
                missing += count
                continue
            missing += count - populated
            raw_keys.append(raw_key)
            if raw_key == fingerprint_key:
                current += populated
            else:
                incompatible += count
        raw_keys.sort()
        stored_fingerprints = tuple(
            _decode_fingerprint_key(raw_key) or {"fingerprint_key": raw_key}
            for raw_key in raw_keys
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
        """
        if not updates:
            return 0
        deduped = {raw_obsidian_chunk_id(item.chunk_id): item for item in updates}
        updated = 0
        identity_map = self._session.sync_session.identity_map
        for batch in batched(
            deduped.items(), _EMBEDDING_UPDATE_BATCH_SIZE, strict=False
        ):
            batch_rows = [
                (
                    raw_id,
                    normalize_embedding_vector(
                        item.embedding, EMBEDDING_VECTOR_DIMENSIONS
                    ),
                    item.embedding_fingerprint_key,
                    item.embedding_indexed_at,
                )
                for raw_id, item in batch
            ]
            payload_values = values(
                column("chunk_id", String(255)),
                # asyncpg sends real[] in binary, avoiding 384 text conversions per row.
                column("embedding", ARRAY(REAL, dimensions=1)),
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
            if not identity_map:
                continue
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
