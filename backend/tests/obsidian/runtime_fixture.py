"""Shared test factory for composing ObsidianRuntime with explicit defaults."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from tests.in_process_index_lock import create_test_index_maintenance_coordinator

from app.obsidian.application.vault.vault_reindex import (
    EmbeddingFingerprintPolicy,
    VectorEmbeddingDisabled,
)
from app.obsidian.domain.repositories.index import ObsidianIndexRepositories
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.platform.composition.obsidian import ObsidianRuntime, create_obsidian_runtime
from app.platform.composition.operations import noop_chunk_mutation_hook
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


def create_test_obsidian_runtime(
    repository: ObsidianIndexRepositories,
    *,
    vault_path: str | Path | None = None,
    alexandria_root: str = "Alexandria",
    vault_config_store: ObsidianVaultConfigStore | None = None,
    index_maintenance_coordinator: IndexMaintenanceCoordinator | None = None,
    embedding_fingerprint_policy: EmbeddingFingerprintPolicy | None = None,
    on_chunks_mutated: Callable[[], Awaitable[None]] = noop_chunk_mutation_hook,
    context_reindex_hook: Callable[[], Awaitable[None]] | None = None,
) -> ObsidianRuntime:
    """Compose a production ObsidianRuntime with explicit test defaults."""
    resolved_store = vault_config_store
    if resolved_store is None:
        if vault_path is None:
            raise ValueError("vault_path or vault_config_store is required")
        resolved_store = ObsidianVaultConfigStore(
            default_vault_path=str(vault_path),
            default_alexandria_root=alexandria_root,
            config_path=None,
        )
    return create_obsidian_runtime(
        repository=repository,
        index_maintenance_coordinator=(
            create_test_index_maintenance_coordinator()
            if index_maintenance_coordinator is None
            else index_maintenance_coordinator
        ),
        embedding_fingerprint_policy=(
            VectorEmbeddingDisabled()
            if embedding_fingerprint_policy is None
            else embedding_fingerprint_policy
        ),
        on_chunks_mutated=on_chunks_mutated,
        vault_config_store=resolved_store,
        context_reindex_hook=context_reindex_hook,
    )
