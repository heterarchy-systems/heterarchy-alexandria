"""Own vault location, status, and index-lifecycle admission."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from app.obsidian.application.service.obsidian_service_ports import ObsidianRecoveryPort
from app.obsidian.application.vault.vault_lifecycle_contracts import (
    ObsidianMarkSupersededHook,
)
from app.obsidian.application.vault.vault_reindex import (
    EmbeddingFingerprintPolicy,
    VaultReindexExecutor,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianReindexResult,
    ObsidianVaultLocation,
    ObsidianVaultStatus,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.markdown.paths import resolve_note_path
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfig,
    ObsidianVaultConfigStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


class ObsidianVaultLifecycleService(ObsidianRecoveryPort):
    """Own vault location, status, and serialized index-rebuild admission."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_config_store: ObsidianVaultConfigStore,
        note_id_from_existing_file: Callable[[Path], str | None],
        mark_context_superseded: ObsidianMarkSupersededHook,
        context_reindex_hook: Callable[[], Awaitable[None]] | None,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        embedding_fingerprint_policy: EmbeddingFingerprintPolicy,
    ) -> None:
        """Create the vault lifecycle service without starting I/O.

        Args:
            embedding_fingerprint_policy: Explicit active embedding fingerprint or disabled mode.
        """
        self._repository = repository
        self._vault_config_store = vault_config_store
        self._index_maintenance_coordinator = index_maintenance_coordinator
        self._reindex_executor = VaultReindexExecutor(
            repository=repository,
            vault_config_store=vault_config_store,
            note_id_from_existing_file=note_id_from_existing_file,
            mark_context_superseded=mark_context_superseded,
            context_reindex_hook=context_reindex_hook,
            embedding_fingerprint_policy=embedding_fingerprint_policy,
            root_path=_root_path,
        )

    def vault_location(self) -> ObsidianVaultLocation:
        """Return the canonical Vault path without reading the PostgreSQL index."""
        config = self._vault_config_store.current()
        return ObsidianVaultLocation(
            vault_path=str(config.vault_path),
            alexandria_root=config.alexandria_root,
        )

    async def status(self) -> ObsidianVaultStatus:
        """Return local Obsidian vault and index status."""
        config = self._vault_config_store.current()
        indexed, stale, errors = await self._repository.state.count_by_status()
        index_errors = await self._repository.errors.list_index_errors()
        root = _root_path(config)
        return ObsidianVaultStatus(
            vault_path=str(config.vault_path),
            alexandria_root=config.alexandria_root,
            vault_exists=config.vault_path.exists(),
            alexandria_root_exists=root.exists(),
            indexed_notes=indexed,
            stale_notes=stale,
            error_notes=errors,
            index_errors=tuple(index_errors),
        )

    async def reindex(self) -> ObsidianReindexResult:
        """Scan managed Markdown notes and rebuild changed index rows."""
        async with self._index_maintenance_coordinator.operation("vault_reindex"):
            return await self._reindex_executor.run()


def _root_path(config: ObsidianVaultConfig) -> Path:
    """Resolve the configured managed root inside its vault."""
    return resolve_note_path(
        vault_path=config.vault_path, relative_path=config.alexandria_root
    )
