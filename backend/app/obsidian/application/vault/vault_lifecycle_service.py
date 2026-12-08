"""Own vault location, status, and index-lifecycle admission."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Protocol

import anyio
import anyio.to_thread

from app.obsidian.application.service.obsidian_service_ports import ObsidianRecoveryPort
from app.obsidian.application.vault.vault_reindex import VaultReindexExecutor
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianReindexResult,
    ObsidianVaultLocation,
    ObsidianVaultStatus,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.markdown.paths import resolve_note_path
from app.obsidian.infrastructure.obsidian_checkpoint_run_store import (
    ObsidianCheckpointRunStore,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfig,
    ObsidianVaultConfigStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.types.extra_types import JSONObject


# protocol-contract: structural-seam
class ObsidianMarkSupersededHook(Protocol):
    """Reconcile a superseded Context during reindex."""

    async def __call__(
        self,
        superseded_context_id: str,
        replacement_context_id: str,
    ) -> None:
        """Mark one Context as superseded.

        Args:
            superseded_context_id: Context being replaced.
            replacement_context_id: Canonical replacement Context.
        """


class ObsidianVaultLifecycleService(ObsidianRecoveryPort):
    """Own vault location, status, and serialized index-rebuild admission."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_config_store: ObsidianVaultConfigStore,
        note_id_from_existing_file: Callable[[Path], str | None],
        mark_context_superseded: ObsidianMarkSupersededHook,
        context_reindex_hook: Callable[[Sequence[str] | None], Awaitable[None]] | None,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        embedding_fingerprint_key: str | None = None,
    ) -> None:
        """Create the vault lifecycle service without starting I/O.

        Args:
            repository: Caller-session Obsidian index capabilities.
            vault_config_store: Runtime vault location provider.
            note_id_from_existing_file: Safe frontmatter identifier reader.
            mark_context_superseded: Context lifecycle reconciliation callback.
            context_reindex_hook: Optional Context RAG reindex callback.
            index_maintenance_coordinator: Coordinator for the vault reindex lease.
            embedding_fingerprint_key: Active native compile embedding identity.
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
            embedding_fingerprint_key=embedding_fingerprint_key,
            root_path=_root_path,
        )

    def vault_location(self) -> ObsidianVaultLocation:
        """Return the canonical Vault path without reading the PostgreSQL index.

        Returns:
            Vault and managed-root location used by source-preserving backups.
        """
        config = self._vault_config_store.current()
        return ObsidianVaultLocation(
            vault_path=str(config.vault_path),
            alexandria_root=config.alexandria_root,
        )

    async def latest_compile_receipt(self) -> JSONObject | None:
        """Read canonical compiler evidence through the existing durable run store.

        Returns:
            Persisted receipt, or None when compilation has not been used.
        """
        store = ObsidianCheckpointRunStore(
            vault_path=self._vault_config_store.current().vault_path
        )
        return await anyio.to_thread.run_sync(
            store.load,
            "compile-receipt:latest",
            limiter=anyio.to_thread.current_default_thread_limiter(),
        )

    async def status(self) -> ObsidianVaultStatus:
        """Return local Obsidian vault and index status.

        Returns:
            Current vault and index status.
        """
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
        """Scan managed Markdown notes and rebuild changed index rows.

        Returns:
            Reindex summary with counts and warnings.
        """
        async with self._index_maintenance_coordinator.operation("vault_reindex"):
            return await self._reindex_executor.run()


def _root_path(config: ObsidianVaultConfig) -> Path:
    """Resolve the configured managed root inside its vault.

    Returns:
        Managed root path inside the configured vault.
    """
    return resolve_note_path(
        vault_path=config.vault_path, relative_path=config.alexandria_root
    )
