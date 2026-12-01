"""Focused capability ports for Context application owners."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from app.memory.application.contexts.diagnostics.context_search_trace import (
    ContextSearchExplainResult,
)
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
        """Return retrieval health including persisted index status.

        Returns:
            Current Context retrieval dependency health.
        """


class ContextRetrievalCanaryPort(ABC):
    """Expose one bounded real search call for operational readiness canaries."""

    @abstractmethod
    async def readiness_canary(
        self,
        query: str,
        strategy: RagStrategy,
        limit: int,
    ) -> ContextPack:
        """Execute one real retrieval path through Context Pack construction.

        Args:
            query: Bounded readiness query text.
            strategy: Retrieval lane that must execute without fallback.
            limit: Maximum matches requested by the canary.

        Returns:
            Context pack produced by the normal search path.
        """


class ContextSearchDiagnosticsPort(ABC):
    """Expose explain-only Context retrieval diagnostics to operational tooling."""

    @abstractmethod
    async def explain_search(
        self,
        query: str,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None = None,
        kind: ContextKind | None = None,
        include_scopes: list[ContextScope] | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
        prefer_memory_functions: list[MemoryFunction] | None = None,
    ) -> ContextSearchExplainResult:
        """Run normal Context recall with bounded execution diagnostics.

        Args:
            query: Search query text.
            strategy: Requested retrieval strategy.
            limit: Maximum matches.
            project: Optional project filter.
            kind: Optional Context kind filter.
            include_scopes: Optional recall scope filters.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            include_lifecycle_statuses: Optional administrative lifecycle filter.
            prefer_memory_functions: Optional soft functional-memory preference.

        Returns:
            Normal Context pack paired with bounded retrieval execution diagnostics.
        """


class ContextEmbeddingReindexPort(ABC):
    """Expose bounded Context embedding reindex capability."""

    @abstractmethod
    async def reindex_embeddings(
        self,
        limit: int = 100,
        force: bool = False,
        note_ids: Sequence[str] | None = None,
    ) -> ContextReindexResult:
        """Reindex one bounded batch of Context embeddings.

        Args:
            limit: Maximum chunks scanned in one batch.
            force: Whether current embeddings should also be rebuilt.
            note_ids: Optional compile-driven note restriction for sources
                that support it.

        Returns:
            Bounded Context embedding reindex result.
        """


class ContextRecoveryPort(ContextReadinessPort, ContextEmbeddingReindexPort, ABC):
    """Expose the Context capabilities required by operational recovery."""


class ContextTemporalSearchPort(ABC):
    """Expose ranked Context search to temporal reconciliation."""

    @abstractmethod
    async def search(
        self,
        query: str,
        strategy: RagStrategy = RagStrategy.HYBRID,
        limit: int = 5,
        project: str | None = None,
        kind: ContextKind | None = None,
        include_scopes: list[ContextScope] | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
    ) -> ContextPack:
        """Return ranked Context matches for one query.

        Args:
            query: Search query text.
            strategy: Requested retrieval strategy.
            limit: Maximum matches.
            project: Optional project filter.
            kind: Optional Context kind filter.
            include_scopes: Optional recall scope filters.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            include_lifecycle_statuses: Optional administrative lifecycle filter.

        Returns:
            Ranked Context pack with retrieval warnings and evidence.
        """
