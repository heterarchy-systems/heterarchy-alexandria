"""Previous compilation inputs for incremental vault rebuilds."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianCompiledDocumentState,
)
from app.shared.types.extra_types import JSONObject


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianStoredEdgeMetadata:
    """Persisted outbound edge metadata reused for unchanged notes."""

    edge_id: str
    source_note_id: str
    target_note_id: str | None
    target_path: str
    relation: str
    confidence: float
    source_kind: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianIncrementalDocumentState:
    """Persisted document metadata enabling incremental unchanged-file skipping."""

    note_id: str
    relative_path: str
    alexandria_type: str
    title: str
    status: str
    source_hash: str
    size_bytes: int
    modified_at: datetime
    indexed_at: datetime
    frontmatter: JSONObject
    chunk_hashes: tuple[str, ...]
    edge_ids: tuple[str, ...]
    edges: tuple[ObsidianStoredEdgeMetadata, ...]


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

    async def list_incremental_document_states(
        self,
    ) -> tuple[ObsidianIncrementalDocumentState, ...]:
        """Return persisted metadata for incremental unchanged-file skipping.

        Returns:
            Incremental document states for indexed notes.
        """
        return ()

    @abstractmethod
    async def read_compiled_embedding_fingerprint_key(self) -> str | None:
        """Return one complete persisted embedding generation, if one exists."""
