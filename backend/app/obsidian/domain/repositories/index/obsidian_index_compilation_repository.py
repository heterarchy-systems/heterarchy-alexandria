"""Previous compilation inputs for incremental vault rebuilds."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianCompiledDocumentState,
)


class IObsidianIndexCompilationRepository(ABC):
    """Previous compilation inputs for incremental vault rebuilds."""

    @abstractmethod
    async def list_indexed_note_identifiers(self) -> tuple[tuple[str, str], ...]:
        """Return every indexed note identity in the rebuildable projection.

        Returns:
            (note_id, relative_path) pairs for all indexed notes.
        """

    @abstractmethod
    async def list_compiled_document_states(
        self,
    ) -> tuple[ObsidianCompiledDocumentState, ...]:
        """Return previous deterministic compile state for every indexed note."""

    @abstractmethod
    async def read_compiled_embedding_fingerprint_key(self) -> str | None:
        """Return one complete persisted embedding generation, if one exists."""
