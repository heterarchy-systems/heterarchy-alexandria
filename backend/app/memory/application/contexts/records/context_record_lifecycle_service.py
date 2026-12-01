"""Canonical Context lifecycle mutations."""

from __future__ import annotations

from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.repositories.contexts.canonical_context_repository import (
    ICanonicalContextRepository,
)
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError


class ContextRecordLifecycleService:
    """Archive and supersede canonical Markdown Contexts."""

    def __init__(self, canonical_repository: ICanonicalContextRepository) -> None:
        """Create the Context record lifecycle service.

        Args:
            canonical_repository: Canonical Markdown Context repository.
        """
        self._canonical_repository = canonical_repository

    async def archive(self, context_id: str) -> ContextRecord:
        """Archive one canonical Context.

        Args:
            context_id: Source-qualified Context identifier.

        Returns:
            Archived Context read model.
        """
        return await self._canonical_repository.archive(context_id)

    async def supersede(
        self,
        context_id: str,
        replacement_context_id: str,
    ) -> tuple[ContextRecord, ContextRecord]:
        """Link one canonical Context to an existing canonical replacement.

        Args:
            context_id: Source-qualified Context identifier to supersede.
            replacement_context_id: Source-qualified replacement Context identifier.

        Returns:
            Superseded and replacement canonical Context read models.
        """
        if not self._canonical_repository.owns(
            context_id
        ) or not self._canonical_repository.owns(replacement_context_id):
            raise MemoryContextValidationError(
                "Supersede requires source-qualified canonical Context identifiers"
            )
        if context_id == replacement_context_id:
            raise MemoryContextValidationError(
                "INVALID_SUPERSEDE: Context cannot supersede itself"
            )
        return await self._canonical_repository.supersede(
            context_id,
            replacement_context_id,
        )
