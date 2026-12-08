"""Canonical Obsidian Context supersede reconciliation orchestration."""

from __future__ import annotations

from app.obsidian.application.notes.lifecycle.obsidian_context_lifecycle import (
    ObsidianContextLifecycleCoordinator as ContextLifecycleEngine,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)


class ObsidianContextLifecycleService:
    """Own Context supersede backlink reconciliation over canonical Markdown."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_config_store: ObsidianVaultConfigStore,
    ) -> None:
        """Create the Context lifecycle service.

        Args:
            repository: Rebuildable PostgreSQL index repository.
            vault_config_store: Runtime vault location provider.
        """
        self._repository = repository
        self._vault_config_store = vault_config_store

    async def mark_superseded(
        self,
        superseded_context_id: str,
        replacement_context_id: str,
    ) -> None:
        """Update one Context backlink during save or reindex reconciliation.

        Args:
            superseded_context_id: Context being replaced.
            replacement_context_id: Canonical replacement Context.
        """
        await self._engine().mark_superseded(
            superseded_context_id,
            replacement_context_id,
        )

    def _engine(self) -> ContextLifecycleEngine:
        config = self._vault_config_store.current()
        return ContextLifecycleEngine(
            self._repository,
            config.vault_path,
            config.alexandria_root,
        )
