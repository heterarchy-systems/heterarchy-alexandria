"""Focused capability ports for Context application owners."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from app.memory.domain.entities.context_read_models import (
    ContextPack,
    ContextReindexResult,
    RagDependencyHealth,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    MemoryFunction,
    RagStrategy,
)


class ContextReadinessPort(ABC):
    """Expose Context retrieval readiness to operational callers."""

    @abstractmethod
    async def rag_health_with_index_status(self) -> RagDependencyHealth:
        """Return retrieval health including persisted index status."""


class ContextEmbeddingReindexPort(ABC):
    """Expose bounded Context embedding reindex capability."""

    @abstractmethod
    async def reindex_embeddings(
        self,
        limit: int = 100,
        force: bool = False,
    ) -> ContextReindexResult:
        """Reindex one bounded batch of Context embeddings."""


class ContextRecoveryPort(ContextReadinessPort, ContextEmbeddingReindexPort, ABC):
    """Expose the Context capabilities required by operational recovery."""


class ContextTemporalSearchPort(ABC):
    """Expose ranked Context search to temporal and high-level recall callers."""

    @abstractmethod
    async def search(
        self,
        query: str,
        *,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None,
        kind: ContextKind | None,
        include_scopes: list[ContextScope] | None,
        workspace_id: str | None,
        agent_id: str | None,
        user_id: str | None,
        session_id: str | None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None,
        prefer_memory_functions: list[MemoryFunction] | None,
        created_after: datetime | None,
        created_before: datetime | None,
        report_period: str | None = None,
        include_vector_candidates: bool = False,
        known_at: datetime | None = None,
        entity: str | None = None,
    ) -> ContextPack:
        """Return ranked Context matches for one query."""
