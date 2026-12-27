"""Embedding backfill and forced rebuild operations across Context sources."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import partial

from app.memory.application.contexts.embedding.context_embedding_health_service import (
    ContextEmbeddingHealthService,
)
from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingProvider,
)
from app.memory.application.retrieval.embeddings.embedding_document import (
    build_embedding_document_text,
)
from app.memory.domain.contracts.context_contracts import (
    ContextChunkEmbeddingUpdate,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextReindexResult,
)
from app.memory.domain.event_enum.context_enums import RagHealthState
from app.memory.domain.repositories.contexts.context_search_source import (
    IContextSearchSource,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.types.embedding_types import normalize_embedding_vector
from app.shared.types.types_convert_utils import now_utc


class ContextEmbeddingBatchTransaction(ABC):
    """Transaction boundary owned by one resumable embedding batch."""

    @abstractmethod
    async def release_read_transaction(self) -> None:
        """End the read transaction before CPU-intensive embedding inference."""

    @abstractmethod
    async def commit_embedding_updates(self) -> None:
        """Commit the current batch so later batches cannot roll it back."""


@dataclass(frozen=True, slots=True, kw_only=True)
class _EmbeddingSourceBatch:
    """Selected source chunks detached from their read transaction."""

    source: IContextSearchSource
    chunks: tuple[ContextChunkRecord, ...]


class ContextEmbeddingReindexService:
    """Backfill and rebuild embeddings across configured Context sources."""

    def __init__(
        self,
        provider: EmbeddingProvider | None,
        search_sources: list[IContextSearchSource],
        health_service: ContextEmbeddingHealthService,
        batch_transaction: ContextEmbeddingBatchTransaction,
    ) -> None:
        """Initialize reindex dependencies.

        Args:
            batch_transaction: Required transaction boundary per batch.
        """
        self._provider = provider
        self._search_sources = search_sources
        self._health_service = health_service
        self._batch_transaction = batch_transaction

    async def reindex(
        self,
        limit: int = 100,
        force: bool = False,
    ) -> ContextReindexResult:
        """Backfill or rebuild embeddings for stored context chunks."""
        if limit < 1:
            raise MemoryContextValidationError("limit must be at least 1")
        provider = self._provider
        health = self._health_service.health()
        warnings = list(health.warnings)
        if (
            provider is None
            or health.vector is not RagHealthState.HEALTHY
            or health.embedding is not RagHealthState.HEALTHY
        ):
            warnings.append("Vector dependencies are not healthy; reindex skipped.")
            return ContextReindexResult(
                scanned=0,
                updated=0,
                skipped=0,
                warnings=tuple(warnings),
            )
        fingerprint_key = provider.fingerprint().key()
        source_batches, scanned = await _select_embedding_source_batches(
            self._search_sources, fingerprint_key, limit, force
        )
        await self._batch_transaction.release_read_transaction()
        updated = 0
        try:
            for batch in source_batches:
                updates = await run_critical_sync(
                    partial(_embedding_updates, provider, batch.chunks, fingerprint_key)
                )
                updated += await batch.source.update_chunk_embeddings(updates)
                await self._batch_transaction.commit_embedding_updates()
        finally:
            # A later batch can fail after an earlier commit.
            self._health_service.invalidate_cache()
        return ContextReindexResult(
            scanned=scanned,
            updated=updated,
            skipped=scanned - updated,
            warnings=tuple(warnings),
        )


async def _select_embedding_source_batches(
    sources: list[IContextSearchSource],
    fingerprint_key: str,
    limit: int,
    force: bool,
) -> tuple[list[_EmbeddingSourceBatch], int]:
    """Select pending chunks across all sources before spending spare capacity on forced work."""
    batches: list[_EmbeddingSourceBatch] = []
    scanned = 0
    pending: dict[int, set[str]] = {}
    for forced in (False, True) if force else (False,):
        for index, source in enumerate(sources):
            remaining = limit - scanned
            if not remaining:
                return batches, scanned
            seen = pending.get(index, ())
            chunks = await source.chunks_missing_embeddings(
                fingerprint_key=fingerprint_key,
                limit=remaining + len(seen),
                force=forced,
            )
            selected = tuple(c for c in chunks if c.id not in seen)[:remaining]
            if not selected:
                continue
            if force and not forced:
                pending[index] = {chunk.id for chunk in selected}
            batches.append(_EmbeddingSourceBatch(source=source, chunks=selected))
            scanned += len(selected)
    return batches, scanned


def _embedding_updates(
    provider: EmbeddingProvider,
    chunks: tuple[ContextChunkRecord, ...],
    fingerprint_key: str,
) -> list[ContextChunkEmbeddingUpdate]:
    """Generate and normalize chunk embedding updates for one detached source batch.

    Returns:
        Validated ``ContextChunkEmbeddingUpdate`` payloads ready for persistence.

    Raises:
        MemoryContextValidationError: Vector count, dimensions, or norm failed validation.
    """
    document_texts = [
        build_embedding_document_text(
            content=chunk.content,
            title=_chunk_title(chunk),
            heading=chunk.heading,
        )
        for chunk in chunks
    ]
    embeddings = provider.embed_documents(document_texts)
    if len(embeddings) != len(chunks):
        raise MemoryContextValidationError(
            "Embedding provider returned an unexpected vector count"
        )
    updates: list[ContextChunkEmbeddingUpdate] = []
    indexed_at = now_utc()
    for chunk, embedding in zip(chunks, embeddings, strict=True):
        if len(embedding) != provider.dimensions:
            raise MemoryContextValidationError(
                "Embedding provider returned an unexpected dimension"
            )
        try:
            normalized = normalize_embedding_vector(
                embedding,
                expected_dimensions=provider.dimensions,
            )
        except ValueError as exc:
            raise MemoryContextValidationError(str(exc)) from exc
        updates.append(
            ContextChunkEmbeddingUpdate(
                chunk_id=chunk.id,
                embedding=normalized,
                embedding_fingerprint_key=fingerprint_key,
                embedding_indexed_at=indexed_at,
            )
        )
    return updates


def _chunk_title(chunk: ContextChunkRecord) -> str | None:
    """Extract the optional string document title from chunk metadata.

    Returns:
        Title string when present in ``chunk.chunk_metadata``, otherwise ``None``.
    """
    title = chunk.chunk_metadata.get("title")
    return title if isinstance(title, str) else None
