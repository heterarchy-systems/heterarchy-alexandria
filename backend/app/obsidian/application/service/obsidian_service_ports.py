"""Capabilities implemented by focused Obsidian source and lifecycle owners."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSearchQuery,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
    ObsidianReindexResult,
    ObsidianSearchHit,
    ObsidianVaultLocation,
    ObsidianVaultStatus,
)


class ObsidianReadinessPort(ABC):
    """Expose Obsidian vault and index readiness."""

    @abstractmethod
    def vault_location(self) -> ObsidianVaultLocation:
        """Return canonical source location without reading index metadata."""

    @abstractmethod
    async def status(self) -> ObsidianVaultStatus:
        """Return current vault and index status."""


class ObsidianSearchPort(ABC):
    """Expose indexed Obsidian search to other bounded contexts."""

    @abstractmethod
    async def search(
        self,
        query: ObsidianSearchQuery,
        refresh: bool = False,
    ) -> list[ObsidianSearchHit]:
        """Return indexed Obsidian search results.

        Args:
            refresh: Whether the vault should be refreshed before searching.
        """


class ObsidianReadPort(ABC):
    """Expose canonical Obsidian note reads."""

    @abstractmethod
    async def read_note(self, note_id: str) -> ObsidianNote:
        """Read one managed note by stable identifier."""

    @abstractmethod
    async def read_note_by_path(self, relative_path: str) -> ObsidianNote:
        """Read one managed note by vault-relative path."""

    async def list_identity_candidates(
        self, project: str, entity: str
    ) -> tuple[ObsidianNote, ...] | None:
        """Return indexed logical-identity candidates when the projection is complete.

        Returns:
            Indexed notes without body text, or None when source fallback is required.
        """
        del project, entity
        return None


class ObsidianRecoveryPort(ObsidianReadinessPort, ABC):
    """Expose vault readiness and index rebuild admission for recovery."""

    @abstractmethod
    async def reindex(self) -> ObsidianReindexResult:
        """Rebuild changed Obsidian index rows."""
