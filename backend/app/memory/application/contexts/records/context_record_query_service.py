"""Context record queries: canonical Markdown reads and change-log deltas."""

from __future__ import annotations

from app.memory.domain.entities.context_change_log import ContextDeltaPage
from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.repositories.contexts.canonical_context_repository import (
    ICanonicalContextRepository,
)
from app.memory.domain.repositories.contexts.context_record_query_repository import (
    IContextRecordQueryRepository,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextNotFoundError


class ContextRecordQueryService:
    """Read canonical Markdown Context records and change-log deltas."""

    def __init__(
        self,
        repository: IContextRecordQueryRepository,
        canonical_repository: ICanonicalContextRepository,
    ) -> None:
        """Create the Context record query service.

        Args:
            repository: Context change-log delta reader.
            canonical_repository: Canonical Markdown Context repository.
        """
        self._repository = repository
        self._canonical_repository = canonical_repository

    async def get(self, context_id: str) -> ContextRecord:
        """Return one canonical Markdown Context.

        Args:
            context_id: Context identifier.

        Returns:
            Stored Context read model.
        """
        if not self._canonical_repository.owns(context_id):
            raise MemoryContextNotFoundError(f"Context not found: {context_id}")
        context = await self._canonical_repository.get(context_id)
        if context is None:
            raise MemoryContextNotFoundError(f"Context not found: {context_id}")
        return context

    async def context_delta(
        self,
        cursor_token: str | None = None,
        max_rows: int = 32,
    ) -> ContextDeltaPage:
        """Return one bounded SQL change-log delta page.

        Args:
            cursor_token: Opaque cursor from a previous page, or None for a
                fresh read.
            max_rows: Maximum entries for this page.

        Returns:
            Delta page with sequence-ordered entries and the next cursor.
        """
        return await self._repository.context_delta(
            cursor_token=cursor_token,
            max_rows=max_rows,
        )
