"""Previous compilation inputs for incremental vault rebuilds."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

from app.shared.types.extra_types import JSONObject


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianCompilationDetails:
    """Ordered prior identities for a full document diff."""

    chunk_hashes: tuple[str, ...]
    edge_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianIncrementalDocumentState:
    """Persisted document metadata enabling incremental unchanged-file skipping."""

    note_id: str
    relative_path: str
    alexandria_type: str
    title: str
    source_hash: str
    size_bytes: int
    modified_at: datetime
    indexed_at: datetime
    frontmatter: JSONObject
    has_chunks: bool


class IObsidianIndexCompilationRepository(ABC):
    """Previous compilation inputs for incremental vault rebuilds."""

    @abstractmethod
    async def list_incremental_document_states(
        self,
    ) -> tuple[ObsidianIncrementalDocumentState, ...]:
        """Return persisted metadata for incremental unchanged-file skipping."""

    @abstractmethod
    async def compilation_details(
        self, note_ids: tuple[str, ...]
    ) -> dict[str, ObsidianCompilationDetails]:
        """Return the complete baselines for the requested notes, including empty ones."""

    @abstractmethod
    async def read_compiled_embedding_fingerprint_key(self) -> str | None:
        """Return the unique model key among nonempty chunks, when one exists."""
